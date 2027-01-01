// Avatar Lab's reference-fitted mesh. Face UVs project the existing frontal
// portrait; synthesized side reference views add texture to the modeled depth.
const radians = degrees => degrees * Math.PI / 180;
const limit = (value, min, max) => Number.isFinite(value) ? Math.max(min, Math.min(max, value)) : 0;

export function rigPose(playback, turn, reducedMotion = false) {
  const active = playback?.active === true;
  const motion = active ? playback.motion : null;
  const animateHead = motion && !reducedMotion;
  return {
    yaw: limit(turn + (animateHead ? motion.yaw * 4 : 0), -42, 42),
    pitch: animateHead ? limit(motion.nod * 4, -10, 10) : 0,
    roll: animateHead ? limit(motion.tilt, -5, 5) : 0,
    open: active ? limit(motion?.mouthOpen ?? playback.level, 0, 1) : 0,
    round: active ? limit(motion?.mouthRound, 0, 1) : 0,
  };
}

export function easeRigAngles(previous, target, elapsedMs, timeConstant, settleDistance = .03) {
  const blend = -Math.expm1(-limit(elapsedMs, 0, 100) / timeConstant);
  return target.map((angle, i) => {
    const delta = angle - previous[i];
    return Math.abs(delta) < settleDistance ? angle : previous[i] + delta * blend;
  });
}

// A damped angular follower for each layer of hair. Integrate in short
// steps so a slow phone and a 120 Hz screen settle on the same pose.
export function createHairDynamics() {
  const layers = [19,14,10].map(rate=>({rate,angle:0,speed:0}));
  let initialized=false;
  return (angles, elapsed, reduced=false) => {
    const target=angles[0]+angles[2]*1.7;
    const reset=!initialized || reduced || elapsed>250 || elapsed<0;
    initialized=true;
    const steps=Math.max(1,Math.ceil(limit(elapsed,0,250)/8));
    const dt=limit(elapsed,0,250)/1000/steps;
    return layers.map(layer=>{
      if(reset) { layer.angle=target; layer.speed=0; }
      for(let i=0;i<steps;i++){
        const k=layer.rate;
        layer.speed+=((target-layer.angle)*k*k-1.15*k*layer.speed)*dt;
        layer.angle+=layer.speed*dt;
      }
      if(Math.abs(layer.speed)<.15 && Math.abs(layer.angle-target)<.02){
        layer.angle=target; layer.speed=0;
      }
      return Math.tanh((layer.angle-target)/16);
    });
  };
}

function appendHair(vertices,indices) {
  // Quadratic cross-sections form curved, tapered ribbons. Roots are
  // embedded inside the temple hair. Tips spread over the nape and shirt.
  for(const side of [-1,1]) for(let id=0;id<36;id++){
    const seed=(id*.618034+(side+1)*.11)%1;
    const az=1.64+id*.022;
    const start=.36+.13*seed;
    const end=.838+.046*seed-.017*Math.sin(az)**4;
    const halfWidth=.003+.007*(1-seed);
    for(let row=0;row<=20;row++){
      const t=row/20, v=start+(end-start)*t;
      const bend=Math.sin(t*4.3+seed*2)*.012;
      const width=halfWidth*(1-.9*t**7);
      for(let col=0;col<3;col++){
        const s=col-1;
        const a=az+.058*Math.sin(t*3.8+seed*3)+s*width/.29;
        const lift=.032*(1-(1-t)**4)-.009*s*s;
        const radius=.236+lift+bend-.025*t**4;
        const x=side*radius*Math.sin(a)+.003;
        const z=(.119+lift-.066*t*t)*Math.cos(a)-.019+.006*Math.sin(t*5+id);
        const u=.235+seed*.038+s*.005;
        vertices.push(x,.5-v,z,side<0?u:1-u,.32+.45*t,1,0,7,seed,side,az,0,0,0,col/2,t);
        if(row && col){
          const k=vertices.length/16-1;
          indices.push(k-4,k-1,k-3,k-3,k-1,k);
        }
      }
    }
  }
}

export function readHeadRig(bytes) {
  const header = new DataView(bytes);
  if (header.getUint32(0,true) !== 0x46546c67 || header.getUint32(4,true) !== 2 ||
      header.getUint32(8,true) !== bytes.byteLength || header.getUint32(16,true) !== 0x4e4f534a)
    throw Error('Invalid head asset');
  const jsonLength = header.getUint32(12,true);
  const model = JSON.parse(new TextDecoder().decode(new Uint8Array(bytes,20,jsonLength)));
  const chunk = 20 + jsonLength;
  if (header.getUint32(chunk+4,true) !== 0x004e4942) throw Error('Missing head geometry');
  const binary = chunk + 8;
  const types = {5121: Uint8Array, 5123: Uint16Array, 5125: Uint32Array, 5126: Float32Array};
  const widths = {SCALAR:1, VEC2:2, VEC3:3, VEC4:4, MAT4:16};
  const data = (Type, id, offset, length) => {
    const view = model.bufferViews[id];
    if (!Type || !view || view.byteStride || view.buffer !== 0) throw Error('Unsupported head geometry');
    return new Type(bytes,binary+(view.byteOffset||0)+(offset||0),length);
  };
  const take = id => {
    const accessor = model.accessors[id];
    const Type = types[accessor.componentType], width = widths[accessor.type];
    const length = accessor.count*width;
    if (!Type || !length) throw Error('Unsupported head geometry');
    const dense = accessor.bufferView === undefined ? new Type(length)
      : data(Type,accessor.bufferView,accessor.byteOffset,length);
    if (!accessor.sparse) return dense;
    const {count,indices,values} = accessor.sparse;
    const map = data(types[indices.componentType],indices.bufferView,indices.byteOffset,count);
    const changes = data(Type,values.bufferView,values.byteOffset,count*width);
    const result = dense.slice();
    for (let k=0; k<count; k++) result.set(changes.subarray(k*width,(k+1)*width),map[k]*width);
    return result;
  };
  const meshNode = model.nodes.find(node => node.name === 'REIGN head');
  const mesh = model.meshes[meshNode.mesh], skin = model.skins[meshNode.skin];
  const joints = skin.joints.map(id => model.nodes[id].name);
  const head = joints.indexOf('Head'), jaw = joints.indexOf('Jaw');
  const targets = mesh.extras.targetNames;
  const roundKey = targets.indexOf('LipRound'), blinkKey = targets.indexOf('Blink');
  if ([head,jaw,roundKey,blinkKey].includes(-1)) throw Error('Incomplete head rig');
  const binds = take(skin.inverseBindMatrices);
  const pivot = joint => Array.from(binds.subarray(joint*16+12,joint*16+15),value=>-value);
  const vertices = [], indices = [];
  const materials = ['Portrait','Mouth interior','Upper teeth','Tongue','', 'Nape hair'];
  for (const primitive of mesh.primitives) {
    const first = vertices.length/16;
    const a = primitive.attributes;
    const position = take(a.POSITION), uv = take(a.TEXCOORD_1), surface = take(a.TEXCOORD_0), ids = take(a.JOINTS_0), weights = take(a.WEIGHTS_0);
    const round = take(primitive.targets[roundKey].POSITION), blink = take(primitive.targets[blinkKey].POSITION);
    const part = materials.indexOf(model.materials[primitive.material].name);
    if (part < 0) throw Error('Unknown head material');
    for (let i=0; i<position.length/3; i++) {
      let headWeight = 0, jawWeight = 0;
      for (let j=i*4; j<i*4+4; j++) {
        if (ids[j] === head) headWeight += weights[j];
        if (ids[j] === jaw) jawWeight += weights[j];
      }
      vertices.push(...position.subarray(i*3,i*3+3), ...uv.subarray(i*2,i*2+2),
        headWeight,jawWeight,part,...round.subarray(i*3,i*3+3),...blink.subarray(i*3,i*3+3),...surface.subarray(i*2,i*2+2));
    }
    for (const index of take(primitive.indices)) indices.push(first+index);
  }
  // Elliptical neck rings from the skull base to the clavicles. The head
  // overlaps this surface, so jaw motion can uncover real skin beneath it.
  appendHair(vertices,indices);
  const neck = vertices.length/16;
  for (let row=0;row<=24;row++) for (let col=0;col<=64;col++) {
    const t=row/24, angle=(col/64-.5)*Math.PI*2;
    const flare=Math.max(0,(t-.57)/.43)**2;
    const x=Math.sin(angle)*(.147+.068*flare+.016*(1-t)**3);
    const z=Math.cos(angle)*(.089+.067*flare)-.030-.072*(1-t)**2;
    const v=.552+.377*t-.056*flare*Math.sin(angle)**2;
    vertices.push(x,.5-v,z,.5+.112*Math.sin(angle),v,0,0,6,0,0,0,0,0,0,col/64,t);
    if (row && col) {
      const k=neck+row*65+col;
      indices.push(k-66,k-1,k-65,k-65,k-1,k);
    }
  }
  const plate = vertices.length/16;
  // Subdivide the collar and shoulders so the two sides can turn independently.
  const stride = 49;
  if (plate+stride*22 > 65535) throw Error('Head geometry exceeds WebGL index range');
  for (let j=0;j<22;j++) for (let i=0;i<stride;i++) {
    const u=i/(stride-1), v=j ? .58+.02*j : 0;
    vertices.push(u-.5,.5-v,-.8,u,v,0,0,4,0,0,0,0,0,0,u,v);
    if (i && j) {
      const k=plate+j*stride+i;
      indices.push(k-stride-1,k-1,k-stride,k-stride,k-1,k);
    }
  }
  const portrait = model.materials.find(material => material.name === 'Portrait');
  const texture = model.textures[portrait.pbrMetallicRoughness.baseColorTexture.index];
  const encoded = model.images[texture.source];
  const view = model.bufferViews[encoded.bufferView];
  const albedo = new Blob([new Uint8Array(bytes,binary+(view.byteOffset||0),view.byteLength)],{type:encoded.mimeType});
  return {vertices:new Float32Array(vertices),indices:new Uint16Array(indices),headPivot:pivot(head),jawPivot:pivot(jaw),albedo};
}

// One contour for the physical undercut and the skin-to-shadow transition.
const jawContour = `
float jawEdge(vec2 uv) {
  float d = min(1.,abs(uv.x-.509)/.212);
  return .751-.164*pow(d,2.18);
}
`;
const vertex = `
${jawContour}
attribute vec3 point;
attribute vec2 uv;
attribute vec2 surface;
attribute vec3 skin;
attribute vec3 lipRound;
attribute vec3 eyelid;
uniform vec3 pose;
uniform float torso;
varying highp vec3 hairMap;
varying highp vec2 referenceUV;
uniform vec3 headPivot;
uniform vec3 jawPivot;
uniform vec3 face;
uniform vec3 expression;
uniform vec2 hairLag;
uniform vec3 hairSwing;
uniform float bodyLean;
varying highp vec2 sourceUV;
varying highp vec3 posedPoint;
varying highp vec2 skinUV;
varying mediump float material;

mat2 turn(float angle) { return mat2(cos(angle),-sin(angle),sin(angle),cos(angle)); }

vec3 rotateHead(vec3 p) {
  p -= headPivot;
  p.xz = turn(pose.x) * p.xz;
  p.yz = turn(pose.y) * p.yz;
  p.xy = turn(pose.z) * p.xy;
  return p + headPivot;
}

void main() {
  sourceUV = uv;
  skinUV = surface;
  material = skin.z;
  if (material > 6.5) {
    float t=surface.y;
    float seed=lipRound.x;
    float side=lipRound.y;
    float swing=mix(hairSwing.x,hairSwing.y,smoothstep(.0,.64,seed));
    swing=mix(swing,hairSwing.z,smoothstep(.50,1.,seed));
    vec3 lock=rotateHead(point);
    float tip=t*t*(1.25-.25*t)*smoothstep(.69,.81,.5-point.y);
    swing *= smoothstep(.69,.81,.5-point.y);
    lock.x+=tip*(swing*(.026+.013*seed)+hairLag.y*.001*side);
    lock.x+=side*.030*tip*(1.-smoothstep(.0,.68,abs(pose.x)));
    lock.y+=tip*(.013*abs(swing)+.0016*hairLag.y);
    lock.z-=tip*.039*swing*side;
    lock.z+=.105*bodyLean*(1.-smoothstep(.62,.90,.5-point.y));
    lock.y-=.018*bodyLean*(1.-smoothstep(.62,.90,.5-point.y));
    hairMap=vec3(seed,swing,lipRound.z);
    referenceUV=uv;
    posedPoint=lock;
    gl_Position=vec4(lock.xy*2.,-lock.z,1.-lock.z*.165);
    return;
  }
  vec3 p = point + lipRound * face.y + eyelid * face.z;
  // The existing expression cues deform the mesh independently of the jaw.
  float front = smoothstep(.10,.19,point.z);
  vec2 corner = vec2((abs(uv.x-.51)-.061)/.027,(uv.y-.616)/.032);
  vec2 brow = vec2((abs(uv.x-.51)-.105)/.063,(uv.y-.348)/.030);
  vec2 inner = vec2((abs(uv.x-.51)-.057)/.043,(uv.y-.350)/.032);
  p.y += front * (
    .011 * expression.x * exp(-dot(corner,corner))
    + .009 * expression.y * exp(-dot(brow,brow))
    + .008 * expression.z * exp(-dot(inner,inner))
  );
  // Lift the upper lip and its lining together. Preserve the mouth corners.
  vec2 lip = (uv-vec2(.509,.615))/vec2(.059,.023);
  float lift = exp(-dot(lip,lip)) * front * (1.-smoothstep(.01,.42,skin.y));
  if (material < 1.5) p.y += .010 * face.x * lift;
  // Project the rest mesh into the two three-quarter hair references.
  // These coordinates are fixed to vertices, never tied to camera angle.
  float sideSign = point.x < 0. ? -1. : 1.;
  float depth = point.z*.743 + abs(point.x)*.669;
  float lateral = (abs(point.x)*.743 - point.z*.669)/(1.-.165*depth);
  hairMap = vec3(lateral, .5-point.y/(1.-.165*depth),sideSign);
  // Fit a rounded cap instead of exposing the straight profile segments.
  if (material < .5 && uv.y < .23) {
    float radius = sqrt(max(0.,1.-pow(max(0.,(.23-uv.y)/.225),2.)));
    float theta = (surface.x-.5)*6.2831853;
    float cap = 1.-smoothstep(.10,.23,uv.y);
    p.x = mix(p.x,.01+.277*radius*sin(theta),cap);
    p.z = mix(p.z,.243*radius*cos(theta),cap);
  }
  if (material < .5) {
    // Occiput bulges behind the ears and narrows below the skull base.
    float rear = smoothstep(.0,.19,-point.z);
    // Recess the ear roots behind the cheekbones. A cylindrical face
    // otherwise puts the near ear almost halfway across a turned cheek.
    float temple = smoothstep(.125,.232,abs(uv.x-.505))*
      (1.-smoothstep(.242,.32,abs(uv.x-.505)));
    float nearSide = smoothstep(-.066,.066,(.505-uv.x)*pose.x);
    p.z -= .119*nearSide*temple*smoothstep(.0,.15,point.z)*smoothstep(.14,.39,uv.y)*
      (1.-smoothstep(.60,.81,uv.y));
    float vault = exp(-pow(abs(uv.y-.365)/.24,2.));
    p.z += rear*(.064*smoothstep(.42,.74,uv.y)+.011*vault);
    float crown = (1.-smoothstep(.12,.43,uv.y))*(1.-smoothstep(.0,.22,point.z));
    p.y -= .020*crown;
    p.x *= 1.-.052*crown;
    p.x *= 1.-.11*rear*smoothstep(.44,.78,uv.y);
    // Preserve the chin eminence before rolling underneath the jaw.
    vec2 chin = vec2((uv.x-.509)/.104,(uv.y-.716)/.062);
    p.z += .051*front*exp(-dot(chin,chin));
    float under = smoothstep(.001,.086,uv.y-jawEdge(uv));
    float mandible = 1.-smoothstep(.174,.211,abs(uv.x-.509));
    float fold = under*mandible*front;
    p.z -= .097*fold;
    p.y += .061*fold;
    p.x *= 1.-.075*fold;
  }
  if (material > 4.5 && material < 5.5) {
    p.x *= .87;
    p.y += .065*smoothstep(.715,.783,uv.y);
    p.z = min(-.075,p.z*.63);
  }
  vec2 orbit = vec2((abs(uv.x-.504)-.101)/.069,(uv.y-.40)/.055);
  p.z += front*.021*exp(-dot(orbit,orbit));
  if (material > 1.5 && material < 2.5) {
    // Broaden the contact surfaces while keeping the incisal edges rounded.
    float x = abs(point.x-.009);
    float center = x < .0129 ? .0066 : (x < .02325 ? .018 : .0278);
    float radius = center < .01 ? .006 : (center < .02 ? .0049 : .0044);
    float u = (x-center)/radius;
    float h = (point.y+.119-.055*x)/(.0051-.062*max(0.,center-.0066));
    float contact = sign(u)*pow(abs(u),.74);
    float arch = (center+contact*radius*1.075)*1.58;
    p.x = .009+sign(point.x-.009)*arch;
    p.y = -.1192+.055*arch + .0082*sign(h)*pow(abs(h),.67);
    p.z -= .002+2.2*arch*arch;
    skinUV = vec2(arch,h);
  }
  // Project neutral vertices into the two measured reference cameras.
  // Keep the UV anchored when the mouth, eyelids and expressions move.
  float signX = pose.x < 0. ? -1. : 1.;
  vec3 rest = p - lipRound*face.y - eyelid*face.z;
  rest.y -= .010*face.x*lift;
  rest.y -= front*(.011*expression.x*exp(-dot(corner,corner))
    + .009*expression.y*exp(-dot(brow,brow))+.008*expression.z*exp(-dot(inner,inner)));
  vec2 camera = turn(signX*.7330383)*rest.xz;
  float scale = 1.-camera.y*.165;
  referenceUV = vec2(.5+(camera.x-signX*.0254*smoothstep(.06,.23,point.z))/scale,
                     .5-rest.y/scale);
  // Fit the orbital ridge and labial seam to the observed cameras.
  float eyeZone = exp(-pow(abs(uv.y-.396)/.083,2.))*front;
  float lateralEye = smoothstep(.03,.10,abs(uv.x-.506));
  float nearEye = smoothstep(-.06,.06,(.506-uv.x)*clamp(pose.x*3.,-1.,1.));
  float orbitalFit = mix(.047,.024,nearEye)*lateralEye*eyeZone;
  float mouthZone = exp(-pow(abs(uv.y-.615)/.058,2.))*front;
  float lipFit = .024*mouthZone;
  float noseFit = .017*front*exp(-pow(abs(uv.y-.50)/.079,2.));
  float fit = orbitalFit+lipFit+noseFit;
  if (material < 3.5) p.z += fit;
  referenceUV.x += signX*.69*fit;
  referenceUV.y -= .015*mouthZone+.003*eyeZone;
  vec3 jaw = p - jawPivot;
  jaw.yz = turn(-face.x * .39) * jaw.yz;
  jaw += jawPivot;
  p = p * (1.-skin.x-skin.y) + rotateHead(p)*skin.x + rotateHead(jaw)*skin.y;
  if (material < .5 || (material > 4.5 && material < 5.5)) {
    // Move both the visible lower hair curtain and its overlapping nape layer.
    // In rest space the face and collar stay outside the deformation mask.
    float atlasAngle = (surface.x - .5) * 6.2831853;
    float side = 1.-smoothstep(.52,.79,cos(atlasAngle));
    float ends = smoothstep(.70,.88,uv.y);
    float tip = material > 4.5 ? smoothstep(.716,.783,uv.y)
      : ends*max(side,smoothstep(.72,.89,uv.y)*step(.18,abs(uv.x-.509)));
    float bundle = .5+.5*sin(11.*atlasAngle+2.*uv.y);
    float sweep = mix(hairSwing.x,hairSwing.z,bundle);
    p.x += (.0009*hairLag.x+.019*hairSwing.y+.012*sweep)*tip;
    p.y += (.0019*hairLag.y+.009*abs(sweep))*tip;
    p.z -= .018*sweep*tip*sin(atlasAngle);
  }
  if (material > 5.5) {
    // Distributed cervical rotation with a fixed base and a mobile upper neck.
    float upper = 1.-smoothstep(.04,.91,surface.y);
    float swivel = mix(torso*.17,pose.x*.59,upper);
    p.xz = turn(swivel)*point.xz;
    p.x += torso*.036*(1.-upper)+pose.z*.12*upper;
    p.z += upper*(bodyLean*.060+pose.y*.082);
    p.y -= torso*point.x*.056*(1.-upper);
  } else if (abs(material - 4.) < .25) {
    float shoulder = smoothstep(.68,.84,uv.y)*(1.-smoothstep(.86,.92,uv.y));
    float falloff = 1.-smoothstep(.34,.5,abs(point.x));
    p.x += torso * .036 * shoulder * falloff;
    p.y -= torso * point.x * .056 * shoulder;
    float clavicle = exp(-pow(abs(abs(point.x)-.235)*5.,2.));
    p.y += (.009*bodyLean-.032*torso*point.x)*clavicle*shoulder;
    p.z += .13*clavicle*shoulder;
  } else {
    p.x -= sin(pose.x)*.038*smoothstep(.06,.23,point.z);
    // Inside the profile camera the under-jaw strip must share its exact
    // projection with the neck, including the curvature of the mandible.
    if (material < .5 && uv.y>.52 && abs(uv.x-.509)<.19) {
      float weight = smoothstep(.52,.64,uv.y)*(1.-smoothstep(.01,.15,abs(pose.y)));
      float join = smoothstep(-.04,.0,uv.y-jawEdge(uv));
      referenceUV = mix(referenceUV,vec2(.5+p.x/(1.-.165*p.z),.5-p.y/(1.-.165*p.z)),
        weight*join*smoothstep(.54,.733,abs(pose.x)));
    }
    float back = smoothstep(.02,.25,-point.z);
    p.x -= sin(pose.x)*back*(-.033+.070*smoothstep(.36,.74,uv.y));
    float rearSide = 1.-smoothstep(.0,.18,point.z);
    p.x *= 1.-.105*abs(sin(pose.x))*rearSide;
    float aboveCollar = 1. - smoothstep(.62,.90,uv.y);
    p.z += .105 * bodyLean * aboveCollar;
    p.y -= .018 * bodyLean * aboveCollar;
  }
  posedPoint = p;
  // One camera for every angle. The planar background stays in screen space.
  float perspective = abs(material - 4.) < .25 ? 1. : 1. - p.z*.165;
  gl_Position = vec4(p.xy*2., -p.z, perspective);
}`;

const fragment = `
#ifdef GL_OES_standard_derivatives
#extension GL_OES_standard_derivatives : enable
#endif
precision highp float;
${jawContour}
uniform sampler2D portrait;
uniform sampler2D albedo;
uniform sampler2D profiles;
varying highp vec3 hairMap;
varying highp vec2 referenceUV;
uniform vec2 frameSize;
uniform float bodyLean;
uniform vec3 pose;
varying highp vec2 sourceUV;
varying highp vec3 posedPoint;
varying highp vec2 skinUV;
varying mediump float material;
vec3 visibleNormal() {
#ifdef GL_OES_standard_derivatives
  return normalize(cross(dFdx(posedPoint), dFdy(posedPoint)));
#else
  return normalize(vec3(posedPoint.x*2., .2, 1.));
#endif
}
vec2 shoulderSource(vec2 point) {
  // Keep the portrait background fixed. The warp lives inside the shirt.
  float fabric = smoothstep(.81,.91,point.y) * (1. - smoothstep(.95,1.,point.y));
  fabric *= 1. - smoothstep(.27,.46,abs(point.x-.5));
  return point + vec2((point.x-.5)*-.036, .013) * bodyLean * fabric;
}
void main() {
  vec3 normal = visibleNormal();
  vec2 uv = clamp(sourceUV, .001, .999);
  float part = floor(material + .5);
  float view = smoothstep(.13,.73,abs(pose.x));
  float offset = pose.x < 0. ? 0. : .5;
  if (part == 7.) {
    float seed=hairMap.x;
    float along=skinUV.y;
    float crossStrand=skinUV.x+.035*sin(12.*along+seed*5.);
    float bundle=abs(crossStrand-.5)*2.;
    float strand=fract(crossStrand*13.+seed*19.);
    if (bundle>.80+.16*strand || along>.94+.06*strand) discard;
    vec3 strandColor=texture2D(portrait,uv).rgb;
    float sheen=pow(max(0.,1.-abs(along-.43+.09*hairMap.y+.1*seed)*4.),4.);
    float edge=1.-.19*bundle;
    gl_FragColor=vec4(strandColor*(.74+.34*seed+.085*strand)*edge+vec3(.036,.030,.028)*sheen,1.);
    return;
  }
  if (part == 1.) {
    float depth = smoothstep(.06,.88,skinUV.x);
    gl_FragColor = vec4(mix(vec3(.28,.105,.122),vec3(.141,.047,.059),depth),1.);
    return;
  }
  if (part == 3.) {
    float softLight = max(0.,dot(normal,normalize(vec3(-.18,.39,.90))));
    gl_FragColor = vec4(vec3(.29,.101,.121) * (.55+.23*softLight),1.);
    return;
  }
  if (part == 2.) {
    float curve = max(0.,dot(normal,normalize(vec3(-.27,.5,.78))));
    float highlight = pow(max(0.,dot(normal,normalize(vec3(-.18,.34,.92)))),16.);
    // Warm reflected light from the lips, softer near the corners.
    float shade = 1.-.40*smoothstep(.008,.050,skinUV.x);
    float edge = 1.-smoothstep(-.95,.60,skinUV.y);
    vec3 enamel = mix(vec3(.47,.317,.26),vec3(.81,.746,.664),edge);
    gl_FragColor = vec4(shade*(enamel*(.68+.17*curve)+vec3(.028,.023,.018)*highlight),1.);
    return;
  }
  if (part == 6.) {
    float t = skinUV.y;
    float flank = abs(sin((skinUV.x-.5)*6.2831853));
    float edge = smoothstep(.69,1.,flank);
    float light = .96+.055*normal.y-.08*normal.x-.15*edge;
    float shadow = 1.-smoothstep(.718,.846+pose.y*.12,uv.y+.033*abs(sin(pose.x)*normal.x));
    float tendon = exp(-pow(abs(flank-.76+.38*t)*10.,2.));
    vec2 sampleUV = vec2(uv.x,.778+.114*t);
    vec3 neck = texture2D(portrait,sampleUV).rgb;
    neck *= light*(1.-.46*shadow)+.032*tendon;
    vec2 screen = vec2(gl_FragCoord.x/frameSize.x,1.-gl_FragCoord.y/frameSize.y);
    vec3 sideNeck = texture2D(profiles,vec2(offset+.5*screen.x,screen.y)).rgb;
    float neckMix = view*(1.-smoothstep(.035,.24,abs(pose.y)));
    neckMix *= smoothstep(.58,.72,screen.y);
    neck = mix(neck,sideNeck,neckMix);
    gl_FragColor=vec4(mix(neck,texture2D(portrait,screen).rgb,smoothstep(.82,.99,t)),1.);
    return;
  }
  if (part == 4.) {
    // Restore a background behind the rotating silhouette from adjacent
    // portrait pixels. Preserve the original shirt and lower neck.
    float body = .823 + .065 * (1. - smoothstep(.12,.36,abs(uv.x-.5)));
    float center = 1. - smoothstep(.34,.48,abs(uv.x-.5));
    float head = center * (1. - smoothstep(body-.012,body+.01,uv.y));
    vec3 left = texture2D(portrait,vec2(min(uv.x,.13),uv.y)).rgb;
    vec3 right = texture2D(portrait,vec2(max(uv.x,.87),uv.y)).rgb;
    vec3 plate = mix(texture2D(portrait,shoulderSource(uv)).rgb,mix(left,right,smoothstep(.13,.87,uv.x)),head);
    // Continue the reference groom through the gap behind the moving neck.
    vec2 collarUV = vec2(gl_FragCoord.x/frameSize.x,1.-gl_FragCoord.y/frameSize.y);
    float farSide = (collarUV.x-.5)*sign(pose.x);
    float nape = smoothstep(.048,.12,farSide)*(1.-smoothstep(.19,.223,farSide))
      *smoothstep(.59,.74,collarUV.y)*(1.-smoothstep(.85,.92,collarUV.y));
    plate = mix(plate,texture2D(profiles,vec2(offset+.5*collarUV.x,collarUV.y)).rgb,nape*view);
    gl_FragColor = vec4(plate,1.);
    return;
  }
  vec4 surfaceColor = texture2D(albedo,skinUV);
  if (surfaceColor.a < .52 && uv.y > .08) discard;
  vec3 color = surfaceColor.rgb;
  // Only sample hair. Keep eyes, ears and mouth on the original facial UVs.
  float forward = cos((skinUV.x-.5)*6.2831853);
  float sideBand = max(1.-smoothstep(.16,.54,forward),1.-smoothstep(.52,.91,surfaceColor.a));
  float h = clamp(hairMap.y,.04,.89);
  float span = smoothstep(.085,.354,hairMap.x);
  float u = mix(.068,.196,span)+.137*(1.-pow(1.-min(1.,h/.40),2.));
  u += .066*(1.-span)*smoothstep(.06,.34,h);
  u -= .026*smoothstep(.60,.89,h);
  vec2 hairUV = vec2(hairMap.z < 0. ? .75-.5*u : .25+.5*u,.11+h*.80);
  vec3 strands = texture2D(profiles,hairUV).rgb;
  color = mix(color,strands,sideBand*(1.-smoothstep(.80,.91,uv.y)));
  if (part == 5.) {
    color = texture2D(portrait,vec2(.23+.022*sin(skinUV.x*19.),uv.y)).rgb*.65;
    vec2 neckUV = vec2(gl_FragCoord.x/frameSize.x,1.-gl_FragCoord.y/frameSize.y);
    color = mix(color,texture2D(profiles,vec2(offset+.5*neckUV.x,neckUV.y)).rgb,view);
  }
  float key = dot(normal,normalize(vec3(-.29,.50,.82)));
  float form = .87 + .19 * smoothstep(-.25,.93,key);
  color *= mix(1.,form,smoothstep(.04,.34,abs(pose.x)));
  if (part == 0.) {
    float below = uv.y-jawEdge(uv);
    float d = abs(uv.x-.509);
    if (forward > .0 && d < .202 && below > .0) {
      if (below > .034 && d < .175) discard;
      color *= 1.-.42*smoothstep(.0,.042,below);
    }
    if (uv.y>.865-.036*smoothstep(.23,.31,d)+.003*sin(uv.x*127.)) discard;
    if ((below > .005 && d >= .175) || forward < .0) {
      float s = clamp((d-.175)*6.8,0.,1.);
      float lock = .239+.056*s+.004*sin(uv.y*14.+s);
      vec3 fiber = texture2D(portrait,vec2(uv.x<.5 ? lock : 1.-lock,.255+.566*uv.y)).rgb;
      float curtain = smoothstep(.005,.052,below)*smoothstep(.18,.64,forward);
      if (forward < .0) curtain = smoothstep(.52,.71,uv.y);
      color = mix(color,fiber*mix(.68,1.,smoothstep(-.30,.65,forward)),curtain);
    }
  }
  if (part == 0.) {
    vec2 source = clamp(referenceUV,.002,.998);
    vec3 profile = texture2D(profiles,vec2(offset+.5*source.x,source.y)).rgb;
    vec3 original = texture2D(portrait,uv).rgb;
    float frontal = smoothstep(.36,.63,forward)*(1.-smoothstep(.003,.021,uv.y-jawEdge(uv)));
    frontal *= smoothstep(.14,.24,uv.y);
    color = mix(color,original,frontal);
    float tilt = smoothstep(.05,.29,abs(pose.y));
    float visibility = 1.-tilt*(1.-smoothstep(.13,.30,source.y));
    float cap = (1.-smoothstep(.085,.19,uv.y));
    float shine = smoothstep(.27,.52,max(color.r,max(color.g,color.b)));
    if (forward < .68) color = mix(color,strands,cap*shine);
    if (uv.y<.11 && forward<.34) color = mix(color,texture2D(portrait,vec2(.48+.046*sin(6.*skinUV.x),.075+uv.y*.4)).rgb,.65);

    float matchView = smoothstep(.40,.716,abs(pose.x))*visibility;
    // Prefer a single camera for high-contrast landmarks when the two
    // projected samples disagree (avoids translucent double pupils).
    float contrast = length(profile-color);
    float confidence = smoothstep(.10,.38,contrast);
    matchView = mix(matchView,smoothstep(.43,.57,matchView),confidence);
    if (uv.y < .12 && forward < .3 && source.y < .08)
      profile = mix(profile,strands,tilt);
    color = mix(color,profile,matchView);
    if (forward>.0 && forward<.95 && uv.y>.64 && abs(uv.x-.509)>.17) {
      vec2 ndc=vec2(gl_FragCoord.x/frameSize.x,1.-gl_FragCoord.y/frameSize.y);
      float lower=smoothstep(.64,.72,ndc.y)*view*(1.-tilt);
      color=mix(color,texture2D(profiles,vec2(offset+.5*ndc.x,ndc.y)).rgb,lower);
    }
  }
  gl_FragColor = vec4(color,1.);
}`;

export async function createHeadRig(canvas, signal, unavailable) {
  const profiles = new Image();
  profiles.src = '/assets/team-avatar-assets/rig-side-references.webp';
  const portrait = new Image();
  portrait.src = '/assets/team-avatar-assets/idle-portrait.png';
  const [geometry] = await Promise.all([
    fetch('/assets/team-avatar-assets/reign-lab-head.glb', {signal}).then(response => {
      if (!response.ok) throw Error('Could not load the head rig');
      return response.arrayBuffer();
    }).then(readHeadRig),
    portrait.decode(), profiles.decode(),
  ]);
  if (signal.aborted) return null;
  const gl = canvas.getContext('webgl', {alpha: false, depth: true, antialias: true});
  if (!gl) throw Error('WebGL unavailable');
  gl.getExtension('OES_standard_derivatives');
  const albedo = await createImageBitmap(geometry.albedo);
  if (signal.aborted) { albedo.close(); return null; }
  const program = gl.createProgram();
  const shaders = [], buffers = [];
  const textures = [];
  let disposed = false;
  function destroy() {
    if (disposed) return;
    disposed = true;
    canvas.removeEventListener('webglcontextlost', lost);
    for (const buffer of buffers) gl.deleteBuffer(buffer);
    for (const shader of shaders) gl.deleteShader(shader);
    for (const texture of textures) gl.deleteTexture(texture);
    gl.deleteProgram(program);
    canvas.dataset.state = 'destroyed';
  }
  function lost() { destroy(); unavailable(); }

  try {
    for (const [kind, source] of [[gl.VERTEX_SHADER, vertex], [gl.FRAGMENT_SHADER, fragment]]) {
      const shader = gl.createShader(kind);
      shaders.push(shader);
      gl.shaderSource(shader, source);
      gl.compileShader(shader);
      if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw Error('Could not compile head shader');
      gl.attachShader(program, shader);
    }
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw Error('Could not link head shader');
    gl.useProgram(program);
    for (const [target, data] of [[gl.ARRAY_BUFFER, geometry.vertices], [gl.ELEMENT_ARRAY_BUFFER, geometry.indices]]) {
      const buffer = gl.createBuffer();
      buffers.push(buffer);
      gl.bindBuffer(target, buffer);
      gl.bufferData(target, data, gl.STATIC_DRAW);
    }
    for (const [name, size, offset] of [['point',3,0], ['uv',2,12], ['skin',3,20], ['lipRound',3,32], ['eyelid',3,44], ['surface',2,56]]) {
      const attribute = gl.getAttribLocation(program, name);
      gl.enableVertexAttribArray(attribute);
      gl.vertexAttribPointer(attribute, size, gl.FLOAT, false, 64, offset);
    }
    for (const [unit, [name, image]] of [['portrait', portrait], ['albedo', albedo], ['profiles', profiles]].entries()) {
      const texture = gl.createTexture();
      textures.push(texture);
      gl.activeTexture(gl.TEXTURE0 + unit);
      gl.bindTexture(gl.TEXTURE_2D, texture);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, name === 'albedo' ? gl.REPEAT : gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, image);
      gl.uniform1i(gl.getUniformLocation(program, name), unit);
    }
    gl.enable(gl.DEPTH_TEST);
    gl.clearColor(.107, .084, .11, 1);
    gl.viewport(0, 0, canvas.width, canvas.height);
    gl.uniform2f(gl.getUniformLocation(program, 'frameSize'),canvas.width,canvas.height);
    const pose = gl.getUniformLocation(program, 'pose');
    const face = gl.getUniformLocation(program, 'face');
    const hairLag = gl.getUniformLocation(program, 'hairLag');
    const hairSwing = gl.getUniformLocation(program,'hairSwing');
    const dynamics = createHairDynamics();
    const torso = gl.getUniformLocation(program, 'torso');
    const bodyLean = gl.getUniformLocation(program, 'bodyLean');
    const expression = gl.getUniformLocation(program, 'expression');
    gl.uniform3fv(gl.getUniformLocation(program, 'headPivot'), geometry.headPivot);
    gl.uniform3fv(gl.getUniformLocation(program, 'jawPivot'), geometry.jawPivot);
    if (gl.getError() !== gl.NO_ERROR) throw Error('Could not allocate head geometry');
    canvas.addEventListener('webglcontextlost', lost, {once: true});
    canvas.dataset.state = 'ready';
    let lastFrame, lastTime, headAngles, hairAngles, lastLag, lean = 0;
    return {
      paint(frame, now = performance.now()) {
        if (disposed) return false;
        const target = [frame.yaw, frame.pitch, frame.roll];
        const dt = lastTime === undefined ? 0 : now - lastTime;
        lastTime = now;
        headAngles = !headAngles || frame.reducedMotion || !frame.smoothPose
          ? target : easeRigAngles(headAngles, target, dt, 185);
        hairAngles = !hairAngles || frame.reducedMotion
          ? headAngles : easeRigAngles(hairAngles, headAngles, dt, 245);
        const leanTarget = frame.reducedMotion ? 0 : limit(frame.lean, 0, 1);
        lean = frame.reducedMotion ? 0 : easeRigAngles([lean], [leanTarget], dt, 340, .002)[0];
        const lag = hairAngles.slice(0,2).map((angle, i) => limit(angle-headAngles[i], -6, 6));
        const swing=dynamics(headAngles,dt,frame.reducedMotion);
        const moving = swing.some(Boolean) || lean !== leanTarget || headAngles.some((angle,i) => angle !== target[i]) ||
          hairAngles.some((angle,i) => angle !== headAngles[i]);
        const [yaw, pitch, roll] = headAngles;
        frame = {...frame, yaw, pitch, roll, lean, swing};
        if (lastFrame && swing.every((v,i)=>v===lastFrame.swing[i]) && frame.lean === lastFrame.lean && lag.every((value,i) => value === lastLag[i]) && frame.yaw === lastFrame.yaw && frame.pitch === lastFrame.pitch &&
            frame.roll === lastFrame.roll && frame.open === lastFrame.open && frame.round === lastFrame.round && frame.blink === lastFrame.blink &&
            frame.warm === lastFrame.warm && frame.thoughtful === lastFrame.thoughtful && frame.concerned === lastFrame.concerned) return moving;
        lastFrame = frame;
        lastLag = lag;
        gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
        gl.uniform3f(pose, radians(frame.yaw), radians(frame.pitch), radians(frame.roll));
        gl.uniform2f(hairLag, ...lag);
        gl.uniform3fv(hairSwing,swing);
        gl.uniform1f(torso, frame.reducedMotion || !frame.smoothPose ? 0 : Math.sin(radians(hairAngles[0])));
        gl.uniform1f(bodyLean, lean);
        gl.uniform3f(face, frame.open, frame.round, frame.blink || 0);
        gl.uniform3f(expression, frame.warm || 0, frame.thoughtful || 0, frame.concerned || 0);
        gl.drawElements(gl.TRIANGLES, geometry.indices.length, gl.UNSIGNED_SHORT, 0);
        canvas.dataset.turn = frame.yaw.toFixed(1);
        canvas.dataset.lean = lean.toFixed(3);
        canvas.dataset.open = frame.open.toFixed(2);
        canvas.dataset.round = frame.round.toFixed(2);
        return moving;
      },
      destroy,
    };
  } catch (error) {
    destroy();
    throw error;
  } finally {
    albedo.close();
  }
}
