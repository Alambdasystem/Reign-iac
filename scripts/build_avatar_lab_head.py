"""Build the editable REIGN Lab head and export its skinned glTF asset.

Run from the repo root:
  blender -b -t 2 --python scripts/build_avatar_lab_head.py
Append -- /absolute/path/REIGN-head.blend to save the editable scene as well.
"""
import math
import sys
from pathlib import Path

import bpy
import numpy as np

ASSETS = Path("services/ax/team-avatar-assets").resolve()
HEAD_PIVOT = (0, -.315, 0)
JAW_PIVOT = (0, -.055, .105)
PROFILE = (
    (.008,.50,.54,.015), (.025,.39,.65,.08), (.065,.30,.73,.14),
    (.13,.249,.759,.19), (.22,.221,.785,.208), (.34,.190,.806,.216),
    (.49,.174,.815,.205), (.64,.174,.817,.192), (.76,.180,.817,.173),
    (.82,.191,.810,.138), (.87,.224,.789,.106), (.89,.286,.742,.075),
    (.906,.34,.66,.04), (.926,.405,.602,.01), (.939,.45,.55,.001),
)
MOUTH_Y = .615
MOUTH_LEFT, MOUTH_RIGHT = .427, .591


def blender_point(point):
    x, y, z = point
    return x, -z, y


def bump(x, y, cx, cy, rx, ry):
    return math.exp(-(((x-cx)/rx)**2 + ((y-cy)/ry)**2))


def ring(y):
    for a, b in zip(PROFILE, PROFILE[1:]):
        if y <= b[0] + 1e-8:
            t = (y-a[0])/(b[0]-a[0])
            return tuple(a[i] + t*(b[i]-a[i]) for i in (1,2,3))
    raise ValueError(y)


def lip_jaw_weight(u):
    along = min(1, max(0, (u-MOUTH_LEFT)/(MOUTH_RIGHT-MOUTH_LEFT)))
    return math.sin(math.pi*along)**.75


def jaw_weight(u, y, front):
    if y <= MOUTH_Y:
        return 0
    blend = min(1, (y-MOUTH_Y)/.054)
    blend = blend*blend*(3-2*blend)
    chin = min(1, 1.6*bump(u,y,.509,.665,.135,.12)*front)
    return lip_jaw_weight(u)*front*(1-blend) + chin*blend


class Geometry:
    def __init__(self):
        self.points, self.uvs, self.weights, self.polygons, self.materials = [], [], [], [], []
        self.rounded, self.blink, self.surface_uv = [], [], []

    def vertex(self, point, uv, head, jaw, rounding=(0,0,0), blink=(0,0,0), surface_u=.5):
        index = len(self.points)
        self.points.append(blender_point(point))
        self.uvs.append((uv[0], 1-uv[1]))
        self.surface_uv.append((surface_u,1-uv[1]))
        self.weights.append((1-head, head*(1-jaw), head*jaw))
        self.rounded.append(blender_point(rounding))
        self.blink.append(blender_point(blink))
        return index

    def face(self, ids, material=0):
        self.polygons.append(ids)
        self.materials.append(material)


def make_geometry():
    geo = Geometry()
    # Include the contact line explicitly. Only the lower lip is duplicated
    # along it. The two halves weld back into the skin at both corners.
    columns = 96
    rows = sorted({*[(PROFILE[0][0] + (PROFILE[-1][0]-PROFILE[0][0])*i/96)
                     for i in range(97)], MOUTH_Y})
    seam = rows.index(MOUTH_Y)
    lower_lip = {}
    for row, y in enumerate(rows):
        left, right, depth = ring(y)
        for col in range(columns):
            angle = 2*math.pi*col/columns
            front = max(0,math.cos(angle))
            u = (left+right)/2 + (right-left)/2*math.sin(angle)
            # Give the head enough front-to-back volume that a modest yaw
            # reveals the cheek and jaw silhouette instead of collapsing to
            # a thin photographic card. Keep facial landmarks UV-locked.
            cosine = math.cos(angle)
            # Round the rear vault above the neck and back the temples with volume.
            rear = .030 * max(0, -cosine)**1.4 * math.exp(-((y-.28)/.28)**2)
            nape = .046 * max(0, -cosine)**1.3 * math.exp(-((y-.80)/.14)**2)
            taper = .20 * (1-cosine)/2 * math.exp(-((y-.77)/.18)**2)
            side_x = (u-.5) * (1-taper)
            temple = .012 * (math.sin(angle)**2) * front * math.exp(-((y-.38)/.17)**2)
            z = 1.27 * (depth*cosine - rear + nape + temple + front*(
                .078*bump(u,y,.503,.48,.063,.114)
                + .038*(bump(u,y,.365,.523,.095,.085)+bump(u,y,.640,.523,.095,.085))
                + .026*bump(u,y,.506,.718,.103,.079)
                - .027*(bump(u,y,.403,.40,.058,.048)+bump(u,y,.604,.40,.058,.048))
                - .015*(bump(u,y,.355,.650,.061,.068)+bump(u,y,.658,.650,.061,.068))
            ))
            anchor = max(0,min(1,(y-.77)/.165))
            # Smoothly anchor the center of the neck over the original
            # collar while retaining head weights on the surrounding hair.
            moving = 1 - anchor*anchor*(3-2*anchor)*bump(u,y,.51,.925,.145,.16)
            lip = bump(u,y,.51,MOUTH_Y,.095,.048)*front
            eyelid = (bump(u,y,.400,.402,.053,.032)+bump(u,y,.604,.402,.053,.032))*front
            rounded = (-.23*(u-.51)*lip, 0, .024*lip)
            blink = (0, (y-.402)*.72*eyelid, 0)
            weight = 0 if row == seam else jaw_weight(u,y,front)
            geo.vertex((side_x,.5-y,z),(u,y),moving,weight,rounded,blink,(.5+col/columns)%1)
    for col in range(columns):
        index = seam*columns + col
        u = geo.uvs[index][0]
        if min(col, columns-col) < columns/8 and MOUTH_LEFT < u < MOUTH_RIGHT:
            x, neg_z, y = geo.points[index]
            rounded = geo.rounded[index]
            lip_weight = lip_jaw_weight(u)
            lower_lip[col] = geo.vertex((x,y-.00012*lip_weight,-neg_z),(u,MOUTH_Y),
                1, lip_weight, (rounded[0],rounded[2],-rounded[1]), surface_u=geo.surface_uv[index][0])
    for row in range(len(rows)-1):
        for col in range(columns):
            following = (col+1) % columns
            a, b = row*columns+col, row*columns+following
            if row == seam:
                a, b = lower_lip.get(col,a), lower_lip.get(following,b)
            geo.face((a,b,(row+1)*columns+following,(row+1)*columns+col))
    add_mouth_lining(geo, seam*columns, columns, lower_lip)
    add_nape_hair(geo)
    # Rounded crowns on a recessed dental arch. The central incisors are
    # wider, and the outer teeth sit deeper so the lips occlude them sooner.
    for side in (-1,1):
        for center, width, length in [(.0066,.0060,.0051),(.0180,.0049,.0042),(.0278,.0044,.0037)]:
            first = len(geo.points)
            for band in range(7):
                latitude = math.pi*band/6
                height = math.cos(latitude)
                for step in range(12):
                    angle = 2*math.pi*step/12
                    radius = math.sin(latitude)**.55
                    x = side*center + width*radius*math.sin(angle)
                    z = .162 - 6.3*x*x + .0040*radius*math.cos(angle)
                    y = -.119 + length*height + .055*abs(x)
                    geo.vertex((.009+x,y,z),(.5,.615),1,0)
                    if band < 6:
                        a = first+band*12+step
                        b = first+band*12+(step+1)%12
                        geo.face((a,b,b+12,a+12),2)
    # Give the mouth two readable depths. Both the tongue and lower lip
    # follow the jaw; the tongue sits in front of the recessed pocket.
    for row in range(7):
        v = row/6
        for col in range(15):
            u = col/7-1
            width = .045*(.70+.30*math.sin(math.pi*v))
            x = .009+u*width
            y = -.155 - .021*v + .008*(1-u*u)
            z = .160 - .013*u*u - .022*v
            index = geo.vertex((x,y,z),(col/14,.62+v*.08),1,.86)
            if row and col:
                geo.face((index-16,index-15,index,index-1),3)
    return geo


def add_mouth_lining(geo, seam_start, columns, lower_lip):
    ordered = sorted(lower_lip, key=lambda col: geo.uvs[seam_start+col][0])
    rim = [(ordered[0]-1)%columns, *ordered, (ordered[-1]+1)%columns]
    surfaces = []
    for lower in (False, True):
        rows = []
        for depth in (0., .43, 1.):
            row = []
            for col in rim:
                upper = seam_start+col
                edge = lower_lip.get(col, upper) if lower else upper
                x, negative_z, y = geo.points[edge]
                u, flipped_v = geo.uvs[edge]
                dx, negative_dz, dy = geo.rounded[edge]
                head, jaw = geo.weights[edge][1:]
                wall_y = -.170 if lower else -.089
                influence = jaw/(head+jaw)*(1-depth) + (.86*depth if lower else 0.)
                row.append(geo.vertex(
                    (x*(1-.22*depth), y+(wall_y-y)*depth, -negative_z*(1-depth)+.078*depth),
                    (u,1-flipped_v), head+jaw, influence,
                    (dx*(1-depth),dy*(1-depth),-negative_dz*(1-depth)), surface_u=depth,
                ))
            if rows:
                bridge_rows(geo, rows[-1], row, 1)
            rows.append(row)
        surfaces.append(rows)

    upper, lower = surfaces
    bridge_rows(geo, upper[-1], lower[-1], 1)
    for corner in (0, -1):
        bridge_rows(geo, [row[corner] for row in upper], [row[corner] for row in lower], 1)


def bridge_rows(geo, first, second, material):
    for index in range(len(first)-1):
        geo.face((first[index],first[index+1],second[index+1],second[index]), material)


def add_nape_hair(geo):
    # Two lower layers curve behind the neck. They overlap the existing
    # hair at the roots and taper around the neck before reaching the collar.
    for side in (-1, 1):
        previous = None
        for row in range(13):
            t = row/12
            current = []
            for col in range(15):
                across = col/14
                angle = side*(1.12 + 1.35*across + .20*t)
                x = .009 + (.284-.063*t-.067*t*t)*math.sin(angle)
                y = .5 - (.715 + (.142-.012*math.cos(math.pi*across))*t)
                z = (.217-.075*t-.054*t*t)*math.cos(angle) - .007*t
                # Use a darker part of the hair atlas, above the photographed collar.
                atlas_v = .715 + .068*t
                current.append(geo.vertex((x,y,z),(.5,atlas_v),1,0,
                    surface_u=(.5+angle/(2*math.pi))%1))
            if previous:
                bridge_rows(geo, previous, current, 4)
            previous = current


def bake_surface():
    """Project color once in rest space. Side images only supply peripheral hair."""
    size = 1024
    values = (np.arange(size, dtype=np.float32) + .5) / size
    angle = (values - .5) * (2 * np.pi)
    height = values[:, None]
    rows = np.array(PROFILE)
    left, right = [np.interp(values, rows[:,0], rows[:,i])[:,None] for i in (1,2)]
    x = (left+right)/2 + (right-left)/2*np.sin(angle)
    forward = np.cos(angle)

    def pixels(path):
        image = bpy.data.images.load(str(path))
        width, height = image.size
        raw = np.empty(width*height*4, dtype=np.float32)
        image.pixels.foreach_get(raw)
        return raw.reshape(height,width,4)[::-1]

    def sample(photo, u, v):
        py = np.clip(v,0,1)*(photo.shape[0]-1)
        px = np.clip(u,0,1)*(photo.shape[1]-1)
        iy, ix = py.astype(int), px.astype(int)
        fy, fx = (py-iy)[...,None], (px-ix)[...,None]
        iy2 = np.minimum(iy+1, photo.shape[0]-1)
        ix2 = np.minimum(ix+1, photo.shape[1]-1)
        upper = photo[iy,ix]*(1-fx) + photo[iy,ix2]*fx
        lower = photo[iy2,ix]*(1-fx) + photo[iy2,ix2]*fx
        return upper*(1-fy) + lower*fy

    def smooth(low, high, x):
        weight = np.clip((x-low)/(high-low),0,1)
        return weight*weight*(3-2*weight)

    front = pixels(ASSETS/"idle-portrait.png")
    side = pixels(ASSETS/"rig-side-references.webp")
    original = sample(front,x,height)
    direction = np.sign(np.sin(angle))
    # Register the visible hair band independently in each reference.
    # Coordinates run from the temple/ear edge to just inside the silhouette.
    levels = [.08,.20,.35,.50,.65,.78,.89]
    strip = .5 + .46*np.sin(2*angle + .4*np.sin(height*5))
    left_inner = np.interp(values, levels, [.51,.61,.74,.795,.785,.74,.70])[:,None]
    left_outer = np.interp(values, levels, [.65,.75,.82,.84,.84,.83,.78])[:,None]
    right_inner = np.interp(values, levels, [.50,.39,.26,.215,.225,.26,.28])[:,None]
    right_outer = np.interp(values, levels, [.35,.25,.18,.16,.16,.17,.22])[:,None]
    v = .08 + height*.87
    left_hair = sample(side, (left_outer+(left_inner-left_outer)*strip)/2, v)
    right_hair = sample(side, .5+(right_outer+(right_inner-right_outer)*strip)/2, v)
    mix_side = smooth(-.30,.30,np.sin(angle))
    hair = left_hair*(1-mix_side[...,None]) + right_hair*mix_side[...,None]
    # Fill exposed skin and light studio pixels with a safe strand sample.
    # The median region of the front hair supplies a continuous fallback.
    safe = sample(front, .217 + .018*np.sin(angle*2+height*3), .36+.46*height)
    glare = smooth(.12,.27,np.max(hair[:,:,:3],axis=-1))
    hair = hair*(1-glare[...,None]) + safe*glare[...,None]
    side_mask = 1-smooth(.06,.48,forward)
    # Preserve cheek landmarks including the eyes and nose in one texture.
    face = (1-smooth(.18,.26,np.abs(x-.5))) * smooth(.19,.29,height) * (1-smooth(.71,.85,height))
    weight = side_mask*(1-face*np.maximum(0.,forward))
    color = original*(1-weight[...,None]) + hair*weight[...,None]

    # Use one continuous photograph patch across the crown and the back of
    # the skull. It wraps periodically with the mesh UVs, and stays inside
    # the photographed hair instead of stretching the studio backdrop.
    crown_u = .508 + np.sin(angle)*(.097 + .019*(1-forward))
    crown_v = .070 + .39*np.clip(height,0,.18) + .021*(1-forward)
    wrap = sample(front,crown_u,crown_v)
    # Retain the real part and hairline where the frontal image has coverage.
    present = 1-smooth(.28,.55,np.max(original[:,:,:3],axis=-1))
    frontal_hair = smooth(.22,.78,forward) * present
    crown = wrap*(1-frontal_hair[...,None]) + original*frontal_hair[...,None]
    crown_weight = 1-smooth(.13,.26,height)
    color = color*(1-crown_weight[...,None]) + crown*crown_weight[...,None]

    # Behind both side cameras only the frontal hair strip has reliable color.
    # Blend into one periodic back sample before the projections fold over.
    rear_u = .221 + .015*np.sin(angle) + .004*np.sin(3*angle + height*5)
    rear_hair = sample(front,rear_u,.36+.47*height)
    rear_weight = 1-smooth(-.82,-.22,forward)
    color = color*(1-rear_weight[...,None]) + rear_hair*rear_weight[...,None]

    # Mark captured background outside the face in UV space so the hairline
    # rides with the mesh. This mask never depends on the live yaw.
    gray_front = np.linalg.norm(original[:,:,:3]-[.72,.69,.66],axis=-1)
    background = (1-smooth(.045,.16,gray_front)) * smooth(.45,.61,original[:,:,0])
    edge = np.maximum(1-smooth(.077,.15,height),smooth(.208,.29,np.abs(x-.5)))
    color[:,:,3] = 1 - background*edge*smooth(.48,.84,forward)
    image = bpy.data.images.new("REIGN baked albedo",size,size,alpha=True)
    image.pixels.foreach_set(np.ascontiguousarray(color[::-1],dtype=np.float32).ravel())
    image.pack()
    return image


def make_scene():
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    geo = make_geometry()
    mesh = bpy.data.meshes.new("REIGN head surface")
    mesh.from_pydata(geo.points, [], geo.polygons)
    mesh.update()
    head = bpy.data.objects.new("REIGN head",mesh)
    bpy.context.collection.objects.link(head)

    portrait = bpy.data.materials.new("Portrait")
    portrait.use_nodes = True
    texture = portrait.node_tree.nodes.new("ShaderNodeTexImage")
    texture.image = bake_surface()
    portrait.node_tree.links.new(texture.outputs["Color"],
        portrait.node_tree.nodes.get("Principled BSDF").inputs["Base Color"])
    portrait.node_tree.links.new(texture.outputs["Alpha"],
        portrait.node_tree.nodes.get("Principled BSDF").inputs["Alpha"])
    mesh.materials.append(portrait)
    for name, color in [("Mouth interior",(.078,.014,.019,1)),("Upper teeth",(.53,.45,.37,1)),("Tongue",(.31,.105,.116,1))]:
        material = bpy.data.materials.new(name)
        material.diffuse_color = color
        mesh.materials.append(material)
    hair = portrait.copy()
    hair.name = "Nape hair"
    mesh.materials.append(hair)
    uv = mesh.uv_layers.new(name="Skin texture")
    source_uv = mesh.uv_layers.new(name="Portrait coordinates")
    for polygon, material in zip(mesh.polygons,geo.materials):
        polygon.material_index = material
        polygon.use_smooth = True
        corners = [geo.surface_uv[i][0] for i in polygon.vertices]
        wraps = max(corners)-min(corners) > .5
        for li in polygon.loop_indices:
            i = mesh.loops[li].vertex_index
            u,v = geo.surface_uv[i]
            uv.data[li].uv = u+int(wraps and u<.5),v
            source_uv.data[li].uv = geo.uvs[i]
    mesh.uv_layers.active_index = 0
    head.shape_key_add(name="Neutral")
    for name, deltas in [("LipRound",geo.rounded),("Blink",geo.blink)]:
        key = head.shape_key_add(name=name)
        for target, base, delta in zip(key.data,geo.points,deltas):
            target.co = tuple(a+b for a,b in zip(base,delta))

    bones = bpy.data.armatures.new("REIGN joints")
    armature = bpy.data.objects.new("REIGN armature",bones)
    bpy.context.collection.objects.link(armature)
    bpy.context.view_layer.objects.active = armature
    armature.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    parent = None
    for name, pivot, length in [("Base",(0,-.5,0),.18),("Head",HEAD_PIVOT,.30),("Jaw",JAW_PIVOT,.10)]:
        joint = bones.edit_bones.new(name)
        joint.head = blender_point(pivot)
        joint.tail = blender_point((pivot[0],pivot[1]+length,pivot[2]))
        joint.parent = parent
        parent = joint
    bpy.ops.object.mode_set(mode="OBJECT")
    for joint, name in enumerate(("Base","Head","Jaw")):
        group = head.vertex_groups.new(name=name)
        for index, weight in enumerate(geo.weights):
            if weight[joint] > 1e-6:
                group.add([index],weight[joint],"REPLACE")
    modifier = head.modifiers.new("Expression rig","ARMATURE")
    modifier.object = armature
    head.parent = armature
    head.select_set(True)
    bpy.ops.export_scene.gltf(filepath=str(ASSETS/"reign-lab-head.glb"),export_format="GLB",
        use_selection=True,export_animations=False,export_materials="EXPORT",export_normals=False,
        export_morph_normal=False,export_morph_tangent=False)
    if "--" in sys.argv and len(sys.argv) > sys.argv.index("--")+1:
        bpy.ops.wm.save_as_mainfile(filepath=sys.argv[sys.argv.index("--")+1])


if __name__ == "__main__":
    make_scene()
