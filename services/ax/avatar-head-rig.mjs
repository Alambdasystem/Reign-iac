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
  const plate = vertices.length/16;
  if (plate+4 > 65535) throw Error('Head geometry exceeds WebGL index range');
  for (const [u,v] of [[0,0],[1,0],[0,1],[1,1]]) vertices.push(u-.5,.5-v,-.8,u,v,0,0,4,0,0,0,0,0,0,u,v);
  indices.push(plate,plate+2,plate+1,plate+1,plate+2,plate+3);
  const portrait = model.materials.find(material => material.name === 'Portrait');
  const texture = model.textures[portrait.pbrMetallicRoughness.baseColorTexture.index];
  const encoded = model.images[texture.source];
  const view = model.bufferViews[encoded.bufferView];
  const albedo = new Blob([new Uint8Array(bytes,binary+(view.byteOffset||0),view.byteLength)],{type:encoded.mimeType});
  return {vertices:new Float32Array(vertices),indices:new Uint16Array(indices),headPivot:pivot(head),jawPivot:pivot(jaw),albedo};
}

const vertex = `
attribute vec3 point;
attribute vec2 uv;
attribute vec2 surface;
attribute vec3 skin;
attribute vec3 lipRound;
attribute vec3 eyelid;
uniform vec3 pose;
uniform vec3 headPivot;
uniform vec3 jawPivot;
uniform vec3 face;
uniform vec3 expression;
uniform vec2 hairLag;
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
  vec3 jaw = p - jawPivot;
  jaw.yz = turn(-face.x * .47) * jaw.yz;
  jaw += jawPivot;
  p = p * (1.-skin.x-skin.y) + rotateHead(p)*skin.x + rotateHead(jaw)*skin.y;
  if (material < .5 || material > 4.5) {
    // Move both the visible lower hair curtain and its overlapping nape layer.
    // In rest space the face and collar stay outside the deformation mask.
    float atlasAngle = (surface.x - .5) * 6.2831853;
    float side = 1. - smoothstep(.30,.51,cos(atlasAngle));
    float tip = material > 4.5 ? smoothstep(.716,.783,uv.y)
      : smoothstep(.72,.865,uv.y) * side;
    p.x += hairLag.x * .0017 * tip;
    p.y += hairLag.y * .0014 * tip;
  }
  if (abs(material - 4.) > .25) {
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
uniform sampler2D portrait;
uniform sampler2D albedo;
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
  if (part == 1.) {
    float depth = smoothstep(.06,.88,skinUV.x);
    gl_FragColor = vec4(mix(vec3(.28,.105,.122),vec3(.080,.027,.035),depth),1.);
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
    vec3 enamel = vec3(.83,.775,.69) * (.48 + .29*curve);
    gl_FragColor = vec4(enamel + vec3(.048,.040,.027)*highlight,1.);
    return;
  }
  if (part == 4.) {
    // Restore a background behind the rotating silhouette from adjacent
    // portrait pixels. Preserve the original shirt and lower neck.
    float body = .82 + .092 * (1. - smoothstep(.10,.38,abs(uv.x-.5)));
    float center = 1. - smoothstep(.34,.48,abs(uv.x-.5));
    float head = center * (1. - smoothstep(body-.012,body+.01,uv.y));
    vec3 left = texture2D(portrait,vec2(min(uv.x,.13),uv.y)).rgb;
    vec3 right = texture2D(portrait,vec2(max(uv.x,.87),uv.y)).rgb;
    gl_FragColor = vec4(mix(texture2D(portrait,shoulderSource(uv)).rgb,mix(left,right,smoothstep(.13,.87,uv.x)),head),1.);
    return;
  }
  vec4 surfaceColor = texture2D(albedo,skinUV);
  if (surfaceColor.a < .52) discard;
  vec3 color = surfaceColor.rgb;
  float key = dot(normal,normalize(vec3(-.29,.50,.82)));
  float form = .87 + .19 * smoothstep(-.25,.93,key);
  color *= mix(1.,form,smoothstep(.04,.34,abs(pose.x)));
  // The central neck crosses into the original collar before the mesh ends.
  float collar = smoothstep(.785,.88,uv.y) * (1. - smoothstep(.105,.228,abs(uv.x-.5)));
  vec2 screen = vec2(gl_FragCoord.x/frameSize.x,1.-gl_FragCoord.y/frameSize.y);
  if (part == 0.) color = mix(color,texture2D(portrait,shoulderSource(screen)).rgb,collar);
  gl_FragColor = vec4(color,1.);
}`;

export async function createHeadRig(canvas, signal, unavailable) {
  const portrait = new Image();
  portrait.src = '/assets/team-avatar-assets/idle-portrait.png';
  const [geometry] = await Promise.all([
    fetch('/assets/team-avatar-assets/reign-lab-head.glb', {signal}).then(response => {
      if (!response.ok) throw Error('Could not load the head rig');
      return response.arrayBuffer();
    }).then(readHeadRig),
    portrait.decode(),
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
    for (const [unit, [name, image]] of [['portrait', portrait], ['albedo', albedo]].entries()) {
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
        const moving = lean !== leanTarget || headAngles.some((angle,i) => angle !== target[i]) ||
          hairAngles.some((angle,i) => angle !== headAngles[i]);
        const [yaw, pitch, roll] = headAngles;
        frame = {...frame, yaw, pitch, roll, lean};
        if (lastFrame && frame.lean === lastFrame.lean && lag.every((value,i) => value === lastLag[i]) && frame.yaw === lastFrame.yaw && frame.pitch === lastFrame.pitch &&
            frame.roll === lastFrame.roll && frame.open === lastFrame.open && frame.round === lastFrame.round && frame.blink === lastFrame.blink &&
            frame.warm === lastFrame.warm && frame.thoughtful === lastFrame.thoughtful && frame.concerned === lastFrame.concerned) return moving;
        lastFrame = frame;
        lastLag = lag;
        gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
        gl.uniform3f(pose, radians(frame.yaw), radians(frame.pitch), radians(frame.roll));
        gl.uniform2f(hairLag, ...lag);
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
