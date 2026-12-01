// Avatar Lab's reference-fitted mesh. Face UVs project the existing frontal
// portrait; unobserved surfaces use modeled silhouettes and flat materials.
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

function headGeometry() {
  const vertices = [], indices = [];
  function surface(material, moving, center, scale, detail) {
    const columns = 64, rows = 48, first = vertices.length / 5;
    for (let row = 0; row <= rows; row++) {
      const latitude = row / rows * Math.PI;
      for (let column = 0; column <= columns; column++) {
        const longitude = column / columns * Math.PI * 2;
        const x = center[0] + scale[0] * Math.sin(latitude) * Math.sin(longitude);
        const y = center[1] + scale[1] * Math.cos(latitude);
        const z = center[2] + scale[2] * Math.sin(latitude) * Math.cos(longitude);
        vertices.push(x, y, detail?.(x, y, z) ?? z, material, moving);
        if (row < rows && column < columns) {
          const a = first + row * (columns + 1) + column, b = a + columns + 1;
          indices.push(a, b, a + 1, a + 1, b, b + 1);
        }
      }
    }
  }
  const bump = (x, y, cx, cy, rx, ry) => Math.exp(-(((x-cx)/rx)**2 + ((y-cy)/ry)**2));
  surface(0, 0, [0, -1.12, -.03], [1.08, .34, .42]); // shoulders
  surface(1, 0, [0, -.75, -.09], [.27, .47, .26]); // neck
  surface(2, 1, [0, .00, -.24], [.67, .88, .36]); // back of hair
  for (const side of [-1, 1]) {
    surface(1, 1, [.55 * side, -.07, -.07], [.115, .19, .12]); // ears
  }
  surface(3, 1, [0, .08, 0], [.60, .77, .53], (x,y,z) =>
    z + Math.max(0, z) * (
      .36 * bump(x,y,0,-.03,.13,.20) -
      .11 * (bump(x,y,.22,.19,.12,.10) + bump(x,y,-.22,.19,.12,.10))
    ));
  surface(4, 1, [0, -.29, .502], [.158, .034, .023]); // mouth interior
  return {vertices: new Float32Array(vertices), indices: new Uint16Array(indices)};
}

const vertex = `
attribute vec3 point;
attribute vec2 type;
uniform vec3 pose;
uniform vec2 mouth;
varying mediump vec3 rest;
varying mediump vec3 position;
varying mediump float material;

void main() {
  rest = point;
  material = type.x;
  vec3 p = point;
  if (material == 3.0) {
    float front = smoothstep(.12, .42, p.z);
    float jaw = 1. - smoothstep(-.64, -.25, p.y);
    p.y -= mouth.x * .11 * jaw * front;
    vec2 lipOffset = vec2(p.x/.23, (p.y+.29)/.13);
    float lip = exp(-dot(lipOffset, lipOffset)) * front;
    p.x *= 1. - mouth.y * lip * .20;
    p.z += mouth.y * lip * .044;
  }
  if (material == 4.0) {
    p.y = -.29 + (p.y+.29) * mouth.x * 1.4 - mouth.x * .025;
    p.x *= 1. - mouth.y * .25;
    p.z += mouth.y * .036;
    if (mouth.x < .025) p.z -= .08;
  }
  if (type.y > .5) {
    p.y += .55;
    p.xz = mat2(cos(pose.x), -sin(pose.x), sin(pose.x), cos(pose.x)) * p.xz;
    p.yz = mat2(cos(pose.y), -sin(pose.y), sin(pose.y), cos(pose.y)) * p.yz;
    p.xy = mat2(cos(pose.z), -sin(pose.z), sin(pose.z), cos(pose.z)) * p.xy;
    p.y -= .55;
  }
  position = p;
  float distance = 3.9 - p.z;
  gl_Position = vec4(p.x * 2.85, (p.y+.20) * 2.85, .2 * distance - 1.2, distance);
}`;

const fragment = `
precision mediump float;
uniform sampler2D portrait;
varying mediump vec3 rest;
varying mediump vec3 position;
varying mediump float material;
void main() {
  vec3 skin = vec3(.65,.43,.31);
  float part = floor(material + .5);
  vec3 color = skin;
  if (part == 0.0) color = vec3(.122,.111,.124);
  if (part == 2.0) color = vec3(.135,.095,.08);
  if (part == 4.0) color = vec3(.19,.072,.068);
  if (part == 3.0) {
    vec2 uv = vec2(.5+rest.x*.42, .482-rest.y*.47);
    vec3 textureColor = texture2D(portrait, clamp(uv, .01, .99)).rgb;
    float face = smoothstep(.02,.32,rest.z);
    vec3 side = mix(skin, vec3(.15,.10,.085), smoothstep(.32,.57,rest.y) * (1.-face));
    color = mix(side, textureColor, face);
  }
  float shade = .83 + .17 * smoothstep(-.55,.54,position.z)
    + .07 * smoothstep(0.,.6,position.y);
  gl_FragColor = vec4(color * shade, 1.);
}`;

export async function createHeadRig(canvas, signal, unavailable) {
  const portrait = new Image();
  portrait.src = '/assets/team-avatar-assets/idle-portrait.png';
  await portrait.decode();
  if (signal.aborted) return null;
  const gl = canvas.getContext('webgl', {alpha: false, depth: true, antialias: true});
  if (!gl) throw Error('WebGL unavailable');
  const program = gl.createProgram();
  const shaders = [], buffers = [];
  const texture = gl.createTexture();
  let disposed = false;
  function destroy() {
    if (disposed) return;
    disposed = true;
    canvas.removeEventListener('webglcontextlost', lost);
    for (const buffer of buffers) gl.deleteBuffer(buffer);
    for (const shader of shaders) gl.deleteShader(shader);
    gl.deleteTexture(texture);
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
    const geometry = headGeometry();
    for (const [target, data] of [[gl.ARRAY_BUFFER, geometry.vertices], [gl.ELEMENT_ARRAY_BUFFER, geometry.indices]]) {
      const buffer = gl.createBuffer();
      buffers.push(buffer);
      gl.bindBuffer(target, buffer);
      gl.bufferData(target, data, gl.STATIC_DRAW);
    }
    for (const [name, size, offset] of [['point', 3, 0], ['type', 2, 12]]) {
      const attribute = gl.getAttribLocation(program, name);
      gl.enableVertexAttribArray(attribute);
      gl.vertexAttribPointer(attribute, size, gl.FLOAT, false, 20, offset);
    }
    gl.bindTexture(gl.TEXTURE_2D, texture);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, portrait);
    gl.enable(gl.DEPTH_TEST);
    gl.clearColor(.107, .084, .11, 1);
    gl.viewport(0, 0, canvas.width, canvas.height);
    const pose = gl.getUniformLocation(program, 'pose');
    const mouth = gl.getUniformLocation(program, 'mouth');
    if (gl.getError() !== gl.NO_ERROR) throw Error('Could not allocate head geometry');
    canvas.addEventListener('webglcontextlost', lost, {once: true});
    canvas.dataset.state = 'ready';
    let lastFrame;
    return {
      paint(frame) {
        if (disposed || (lastFrame && frame.yaw === lastFrame.yaw && frame.pitch === lastFrame.pitch &&
            frame.roll === lastFrame.roll && frame.open === lastFrame.open && frame.round === lastFrame.round)) return;
        lastFrame = frame;
        gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
        gl.uniform3f(pose, radians(frame.yaw), radians(frame.pitch), radians(frame.roll));
        gl.uniform2f(mouth, frame.open, frame.round);
        gl.drawElements(gl.TRIANGLES, geometry.indices.length, gl.UNSIGNED_SHORT, 0);
        canvas.dataset.turn = frame.yaw.toFixed(1);
        canvas.dataset.open = frame.open.toFixed(2);
        canvas.dataset.round = frame.round.toFixed(2);
      },
      destroy,
    };
  } catch (error) {
    destroy();
    throw error;
  }
}
