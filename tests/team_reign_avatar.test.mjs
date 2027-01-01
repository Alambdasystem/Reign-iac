import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../services/ax/reign-avatar.js', import.meta.url), 'utf8')
  .replaceAll('export function ', 'function ').replaceAll('export const ', 'const ');
function harness({hold = false} = {}) {
  let resolve, now = 1000, next = 0, images = 0;
  const pending = new Promise(yes => { resolve = yes; });
  const frames = new Map(), listeners = new Map(), urls = [], statuses = [];
  const document = {hidden: false, addEventListener(name, callback) { listeners.set(name, callback); },
    removeEventListener(name, callback) { if (listeners.get(name) === callback) listeners.delete(name); }};
  class Image {
    constructor() { images++; this.naturalWidth = 768; this.naturalHeight = 4096; }
    set src(value) { urls.push(value); }
    async decode() { if (hold) await pending; }
  }
  const realm = vm.createContext({Image, document, performance: {now: () => now}, setTimeout, clearTimeout,
    requestAnimationFrame(callback) { frames.set(++next, callback); return next; },
    cancelAnimationFrame(id) { frames.delete(id); }});
  vm.runInContext(source, realm);
  function create() {
    const draws = [], ctx = {fillRect() {}, drawImage(...args) { draws.push(args); }};
    const canvas = {width: 0, height: 0, dataset: {}, getContext: () => ctx};
    const avatar = realm.createReignAvatar({canvas, onStatus: value => statuses.push(value)});
    return {canvas, avatar, draws};
  }
  function advance(ms = 50) {
    now += ms;
    for (const [id, callback] of [...frames]) { frames.delete(id); callback(now); }
  }
  return {mouthGeometry: (w,h) => realm.mouthOverlayGeometry(w,h),
    create, advance, frames, document, listeners, urls, statuses, resolve,
    crispAxis: weights => realm.crispAxis(weights), get images() { return images; }};
}

test('multiple portraits share one versioned image decode without an audio or model runtime', async () => {
  const h = harness(), first = h.create(), second = h.create();
  assert.equal(await first.avatar.ready, true); assert.equal(await second.avatar.ready, true);
  assert.equal(h.images, 1); assert.equal(h.urls.length, 1);
  assert.match(h.urls[0], /portrait-atlas\.webp\?v=[a-f0-9]{64}$/);
  assert.equal(first.canvas.dataset.ready, 'true'); assert.ok(first.draws.length > 0);
  first.avatar.destroy(); h.advance();
  assert.equal(second.canvas.dataset.ready, 'true'); assert.ok(second.draws.length > first.draws.length);
  const third = h.create(); await third.avatar.ready; assert.equal(h.images, 1);
  assert.doesNotMatch(source, /new Worker|\.onnx|new Audio|AudioContext|fetch\(/);
  second.avatar.destroy(); third.avatar.destroy();
});

test('idle never talks and active output closes immediately on stop or interruption', async () => {
  const h = harness(), {avatar, canvas} = h.create(); await avatar.ready;
  avatar.setSpeechLevel(.8); h.advance();
  assert.equal(canvas.dataset.mouth, '0.000'); assert.equal(canvas.dataset.speaking, 'false');
  avatar.setSpeaking(true); h.advance();
  assert.equal(canvas.dataset.mouth, '0.000', 'an inactive level must not leak into the next turn');
  avatar.setSpeechLevel(.8); h.advance(100);
  assert.ok(Number(canvas.dataset.mouth) > .5); assert.equal(canvas.dataset.speaking, 'true');
  avatar.setSpeaking(false);
  assert.equal(canvas.dataset.mouth, '0.000'); assert.equal(canvas.dataset.speaking, 'false');
  avatar.setSpeaking(true); avatar.setSpeechLevel(.9); avatar.setExpression('warm'); h.advance(100);
  assert.equal(canvas.dataset.expression, 'warm');
  avatar.stop(); assert.equal(canvas.dataset.mouth, '0.000'); assert.equal(canvas.dataset.expression, 'neutral');
  avatar.destroy(); assert.equal(canvas.width, 0); assert.equal(canvas.dataset.state, 'destroyed');
  assert.equal(h.frames.size, 0);
});

test('page visibility pauses presentation and resumes from current speech state', async () => {
  const h = harness(), {avatar, canvas} = h.create(); await avatar.ready;
  avatar.setSpeaking(true); avatar.setSpeechLevel(.8); h.advance(100);
  h.document.hidden = true; h.listeners.get('visibilitychange')();
  assert.equal(h.frames.size, 0);
  avatar.stop(); assert.equal(canvas.dataset.mouth, '0.000');
  h.document.hidden = false; h.listeners.get('visibilitychange')(); h.advance(50);
  assert.equal(canvas.dataset.speaking, 'false'); assert.equal(canvas.dataset.mouth, '0.000');
  avatar.destroy();
});

test('destroy before decoding cannot resurrect or paint a retired canvas', async () => {
  const h = harness({hold: true}), {avatar, canvas, draws} = h.create();
  avatar.destroy(); h.resolve();
  assert.equal(await avatar.ready, false); assert.equal(canvas.width, 0);
  assert.equal(canvas.dataset.ready, 'false'); assert.equal(draws.length, 0); assert.equal(h.frames.size, 0);
});

test('verified playback separates activity from silence and blends expressions on its media clock', async () => {
  const h = harness(), {avatar, canvas} = h.create(); await avatar.ready;
  const state = {active: true, level: .8, expression: 'warm', clockMs: 50, cueMs: 0, expressionSource: 'response-segment', segment: 1};
  avatar.setPlaybackState(state); h.advance(50);
  avatar.setPlaybackState({...state, clockMs: 150}); h.advance(100);
  assert.ok(Number(canvas.dataset.mouth) > .5);
  const progress = canvas.dataset.expressionProgress, mouth = canvas.dataset.mouth;
  h.advance(500);
  assert.equal(canvas.dataset.expressionProgress, progress); assert.equal(canvas.dataset.mouth, mouth);
  avatar.setPlaybackState({...state, level: 0, clockMs: 180}); h.advance(50);
  assert.equal(canvas.dataset.speaking, 'true');
  assert.ok(Number(canvas.dataset.mouth) > 0 && Number(canvas.dataset.mouth) < Number(mouth), 'silent PCM eases rather than resets a live mouth');
  assert.equal(canvas.dataset.expressionSource, 'response-segment'); assert.equal(canvas.dataset.audioTime, '0.180');
  avatar.destroy();
});

test('an explicit inactive neutral state clears an interrupted sentence and its model cue immediately', async () => {
  const h = harness(), {avatar, canvas} = h.create(); await avatar.ready;
  avatar.setPlaybackState({active: true, level: .8, expression: 'warm', clockMs: 1000, cueMs: 900, expressionSource: 'response-segment', segment: 2});
  h.advance(50);
  assert.equal(canvas.dataset.expression, 'warm');
  avatar.setPlaybackState({active: false, level: 0, expression: 'neutral', segment: 0});
  assert.equal(canvas.dataset.expression, 'neutral'); assert.equal(canvas.dataset.expressionSource, 'neutral');
  assert.equal(canvas.dataset.mouth, '0.000'); assert.equal(canvas.dataset.speaking, 'false');
  assert.equal(canvas.dataset.segment, '0'); assert.equal(canvas.dataset.audioTime, '0.000');
  h.advance(500); assert.equal(canvas.dataset.expression, 'neutral');
  avatar.destroy();
});

test('speech-driven head gesture stays within the existing atlas and follows playback time', () => {
  const h = harness(), yaw = h.create(); // Same implementation, no extra model runtime.
  const pose = h => h.canvas.dataset.yaw;
  return yaw.avatar.ready.then(() => {
    yaw.avatar.setPlaybackState({active:true, level:.8, clockMs:1000, expression:'neutral'});
    h.advance(50);
    const first = Number(pose(yaw));
    h.advance(300);
    assert.equal(Number(pose(yaw)), first, 'a stopped playback clock must not advance the head');
    yaw.avatar.setPlaybackState({active:true, level:.8, clockMs:1600, expression:'neutral'});
    h.advance(50);
    const second = Number(pose(yaw));
    assert.notEqual(first, second);
    for (const time of [0, 250, 1000, 2500, 5000, 10000]) {
      const value = yaw.avatar.setPlaybackState({active:true, level:.9, clockMs:time, expression:'neutral'});
      h.advance(50);
      assert.ok(Math.abs(Number(pose(yaw))) <= 3, 'yaw must remain inside precomputed frames');
    }
    yaw.avatar.stop();
    assert.equal(yaw.canvas.dataset.yaw, '0.000');
    yaw.avatar.destroy();
  });
});

test('sharpened interpolation preserves endpoints and weights real atlas frames', () => {
  const h = harness();
  const left = h.crispAxis([[0, 1], [1, 0]]);
  assert.deepEqual(Array.from(left, pair => Array.from(pair)), [[0,1],[1,0]]);
  const sharpened = Array.from(h.crispAxis([[0,.75],[1,.25]]), pair => Array.from(pair));
  assert.ok(sharpened[0][1] > .75, 'favor the nearest generated frame');
  assert.ok(Math.abs(sharpened[0][1]+sharpened[1][1]-1)<1e-10);
});

test('mouth response is stronger but stops immediately and stays silent without audio', async () => {
  const h=harness(), {avatar,canvas}=h.create(); await avatar.ready;
  avatar.setPlaybackState({active:true, level:.35, clockMs:10, expression:'neutral'});
  h.advance(50);
  avatar.setPlaybackState({active:true, level:.35, clockMs:110, expression:'neutral'});
  h.advance(100);
  assert.ok(Number(canvas.dataset.mouth) > .35, 'spoken energy should create visible jaw motion');
  const peak = Number(canvas.dataset.mouth);
  avatar.setPlaybackState({active:true, level:0, clockMs:210, expression:'neutral'});
  h.advance(100);
  assert.ok(Number(canvas.dataset.mouth) < peak);
  avatar.stop(); assert.equal(canvas.dataset.mouth,'0.000');
  avatar.destroy();
});

test('listening energy drives bounded nod and tilt without opening speaking audio', async () => {
  const h=harness(), {avatar,canvas}=h.create(); await avatar.ready;
  avatar.setListeningLevel(.7); h.advance(50);
  assert.equal(canvas.dataset.speaking,'false');
  assert.equal(canvas.dataset.mouth,'0.000');
  const nod=Number(canvas.dataset.nod), tilt=Number(canvas.dataset.tilt);
  assert.ok(Number.isFinite(nod) && Math.abs(nod) <= 2.2);
  assert.ok(Number.isFinite(tilt) && Math.abs(tilt) <= 1.6);
  avatar.stop();
  assert.equal(canvas.dataset.nod,'0.000');
  assert.equal(canvas.dataset.tilt,'0.000');
  avatar.destroy();
});

// The low-resolution atlas must be used only for center-aligned lip shapes.
test('sharp original face stays primary and neural mouth has no yaw mixing', async () => {
  const h=harness(), {avatar, canvas, draws}=h.create(); await avatar.ready;
  avatar.setPlaybackState({active:true,level:.8,clockMs:1000,expression:'neutral'});
  h.advance(50);
  assert.equal(canvas.dataset.composite, 'sharp-original-eyes-and-mouth');
  const frames=draws.filter(row=>row.length===9&&row[0]?.naturalWidth===768);
  assert.ok(frames.length>0);
  assert.ok(frames.every(row=>row[1]===256),
    'source atlas x must always select the center-column mouth frames');
  avatar.stop();avatar.destroy();
});

test('mouth overlay follows object-fit cover crop in portrait and landscape', () => {
  const h = harness();
  const tall = h.mouthGeometry(390,884), wide = h.mouthGeometry(1280,720);
  assert.ok(tall && wide);
  assert.ok(Math.abs(tall.centerY - (884/2 + 884*.11))<.01);
  assert.ok(Math.abs(wide.centerY - (720/2 + 1280*.11))<.01);
  assert.ok(wide.centerY>720*.62, 'wide fullscreen mouth must not mask the nose');
  assert.ok(wide.radiusY < wide.radiusX/2, 'keep neural patch localized to lips and jaw');
  assert.equal(h.mouthGeometry(0,100), null);
});

test('timed cues control mouth and head independently and interruption clears both', async () => {
  const h = harness(), {avatar, canvas} = h.create();
  await avatar.ready;
  avatar.setPlaybackState({active: true, level: .9, clockMs: 500,
    motion: {mouthOpen: 0, mouthRound: .8, yaw: 5, nod: 1, tilt: NaN}});
  h.advance();
  assert.equal(canvas.dataset.mouth, '0.000', 'loud audio cannot force a timed closure open');
  assert.equal(canvas.dataset.mouthRound, '0.800');
  assert.equal(canvas.dataset.yaw, '3.000');
  assert.equal(canvas.dataset.nod, '1.000');
  assert.equal(canvas.dataset.tilt, '0.000');
  avatar.stop();
  assert.equal(canvas.dataset.mouthRound, '0.000');
  assert.equal(canvas.dataset.nod, '0.000');
  assert.equal(canvas.dataset.motionSource, 'audio-level');
  avatar.destroy();
});

test('listening acknowledgment returns to neutral and cancels when a reply starts', async () => {
  const h = harness(), {avatar, canvas} = h.create();
  await avatar.ready;
  avatar.acknowledgeSpeechEnd();
  h.advance(210);
  assert.equal(canvas.dataset.nod, '1.400');
  avatar.acknowledgeSpeechEnd();
  h.advance(220);
  assert.equal(canvas.dataset.nod, '0.000');
  h.advance(1200);
  avatar.acknowledgeSpeechEnd();
  h.advance(210);
  assert.equal(canvas.dataset.nod, '1.400');
  avatar.setPlaybackState({active: true, level: 0, clockMs: 0,
    motion: {mouthOpen: 0, nod: 0}});
  h.advance();
  assert.equal(canvas.dataset.nod, '0.000');
  avatar.stop();
  h.advance();
  assert.equal(canvas.dataset.nod, '0.000');
  avatar.destroy();
});

test('the same fixture gives audio-level and articulated playback with silence on interruption', async () => {
  const {demoPlayback} = await import('../services/ax/avatar-speech-demo.mjs');
  assert.ok(demoPlayback(530, true, 'level').level > 0);
  assert.equal(demoPlayback(530, true, 'level').motion, undefined);
  assert.equal(demoPlayback(530, true, 'timed').motion.mouthOpen, 0);
  assert.equal(demoPlayback(600, true, 'timed').motion.mouthRound, .85);
  assert.equal(demoPlayback(350, true, 'timed').motion.mouthOpen, .82);
  assert.equal(demoPlayback(600, false, 'timed').active, false);
  assert.equal(demoPlayback(1600, true, 'timed').active, false);
});

test('3D rig keeps manual depth turns and uses the current timed or audio-level mouth state', async () => {
  const {rigPose} = await import('../services/ax/avatar-head-rig.mjs');
  const {demoPlayback} = await import('../services/ax/avatar-speech-demo.mjs');
  assert.deepEqual(rigPose(null, -35), {yaw: -35, pitch: 0, roll: 0, open: 0, round: 0});
  assert.equal(rigPose(demoPlayback(530, true, 'level'), 0).open > 0, true);
  assert.equal(rigPose(demoPlayback(530, true, 'timed'), 0).open, 0);
  assert.equal(rigPose(demoPlayback(600, true, 'timed'), 0).round, .85);
  assert.notEqual(rigPose(demoPlayback(1070, true, 'timed'), 30).pitch, 0);
  assert.equal(rigPose(demoPlayback(1070, true, 'timed'), 30, true).pitch, 0);
  assert.deepEqual(rigPose(demoPlayback(600, false, 'timed'), 35),
    {yaw: 35, pitch: 0, roll: 0, open: 0, round: 0});
});

test('the bundled Blender rig has independent jaw weights and editable facial targets', async () => {
  const {readHeadRig} = await import('../services/ax/avatar-head-rig.mjs');
  const source = fs.readFileSync(new URL('../services/ax/team-avatar-assets/reign-lab-head.glb', import.meta.url));
  const rig = readHeadRig(Uint8Array.from(source).buffer);
  const {vertices, indices, headPivot, jawPivot} = rig;
  assert.ok(vertices.length > 9000 * 16 && indices.length > 50000);
  assert.ok(Math.abs(headPivot[1] + .315) < .001);
  assert.ok(Math.abs(jawPivot[2] - .105) < .001);
  const regions = new Set();
  let movingJaw = false, rounded = false, blink = false;
  for (let offset = 0; offset < vertices.length; offset += 16) {
    regions.add(vertices[offset + 7]);
    movingJaw ||= vertices[offset + 6] > .6 && vertices[offset + 5] < .4;
    rounded ||= vertices[offset + 10] > .01;
    blink ||= Math.abs(vertices[offset + 12]) > .005;
  }
  assert.deepEqual([...regions].sort(), [0,1,2,3,4,5,6,7]);
  let roots=0, tips=0;
  for(let i=0;i<vertices.length;i+=16) if(vertices[i+7]===7) {
    roots+=Number(vertices[i+15]===0); tips+=Number(vertices[i+15]===1);
  }
  assert.equal(roots,72*3); assert.equal(tips,roots);
  const neck = [];
  for (let i=0;i<vertices.length;i+=16) if (vertices[i+7]===6) neck.push(vertices.subarray(i,i+16));
  assert.equal(neck.length,65*25);
  assert.ok(neck.every(v=>v[5]===0 && v[6]===0),'neck is independent of jaw and skull skinning');
  assert.ok(neck[24*65+16][0] < neck[16][0],'neck flares at the clavicles');
  assert.ok(movingJaw && rounded && blink);

  const mouth = [], hair = [];
  for (let offset = 0; offset < vertices.length; offset += 16) {
    const point = vertices.subarray(offset, offset + 16);
    if (point[7] === 1) mouth.push(point);
    if (point[7] === 5) hair.push(point);
  }
  assert.ok(mouth.some(point => point[14] < .001 && point[10] > .01),
    'the inner rim shares the lip-round deformation');
  assert.ok(mouth.some(point => point[14] > .99 && point[6] > .8),
    'the deep lower lining moves with the jaw');
  assert.ok(mouth.some(point => point[14] > .99 && point[5] > .99),
    'the deep upper lining stays with the skull');
  assert.ok(hair.some(point => point[4] < .72) && hair.some(point => point[4] > .78),
    'the nape layer spans the stationary roots and moving tips');
  assert.ok(hair.every(point => point[5] > .99 && point[6] === 0),
    'the hair follows the head and is independent of the jaw');
  assert.equal(rig.albedo.type,'image/png');
  assert.ok(rig.albedo.size > 10000);
  assert.equal(new Uint8Array(await rig.albedo.arrayBuffer())[25],6,'the baked PNG includes its silhouette alpha channel');
  assert.throws(() => readHeadRig(new ArrayBuffer(20)), /Invalid head asset/);
});

test('the 3D renderer anchors profile detail to the mesh and shades dental geometry', () => {
  const source = fs.readFileSync(new URL('../services/ax/avatar-head-rig.mjs', import.meta.url), 'utf8');
  assert.match(source, /texture2D\(albedo,skinUV\)/);
  assert.match(source, /rig-side-references\.webp/);
  assert.match(source, /texture2D\(profiles,hairUV\)/);
  assert.match(source, /hairMap = vec3\(lateral/);
  assert.match(source, /skinUV = vec2\(arch,h\)/, 'preserve arch distance and height for dental shading');
  assert.match(source, /p\.z -= [\d.]+\+[\d.]+\*arch\*arch/, 'outer teeth recede along the arch');
  assert.match(source, /vec3 enamel = mix\(vec3\(.+?,vec3\(.+?,edge\)/, 'warm reflected lip light fades into enamel');
  assert.match(source, /shade\*\(enamel\*/, 'corners receive less light');
});

test('phrase accents use only the opening cue and settle without repeated gestures', async () => {
  const {phraseCue,phrasePose} = await import('../services/ax/reign-avatar.js');
  assert.equal(phraseCue('Got it. I will check.'),'agree');
  assert.equal(phraseCue('Right now the answer is no.'),'');
  assert.equal(phraseCue('She said yes.'),'');
  assert.equal(phraseCue('Let me think about it.'),'consider');
  assert.equal(phraseCue('What if we change it?'),'invite');
  assert.equal(phraseCue('Thanks.'),'welcome');
  assert.ok(phrasePose('agree',225).pitch < -3);
  assert.equal(phrasePose('correct',170).rest,1);
  assert.ok(phrasePose('consider',390).yaw < -4);
  for(const name of ['agree','correct','invite','welcome','consider'])
    assert.ok(Object.values(phrasePose(name,900)).every(value=>value===0));
});

test('audio accents drive brows and head only on advancing playback', async () => {
  const {createSpeechGestures} = await import('../services/ax/reign-avatar.js');
  const motion = createSpeechGestures();
  motion(1000,.8,true);
  const peak = motion(1130,.55,true);
  assert.ok(peak.brow > .3 && peak.pitch > 0 && peak.lean > 0);
  assert.deepEqual(motion(1130,.1,true),peak);
  for (const value of Object.values(motion(1140,0,false))) assert.equal(Math.abs(value),0);
  assert.equal(motion(1270,0,true).brow,0);
});

test('hair layers lag independently, rebound, settle, and honor reduced motion', async () => {
  const {createHairDynamics}=await import('../services/ax/avatar-head-rig.mjs');
  const step=createHairDynamics();
  assert.deepEqual(step([0,0,0],0),[0,0,0]);
  const turn=step([22,0,0],70);
  assert.ok(turn[2]<turn[1] && turn[1]<turn[0] && turn[0]<0);
  let bounced=false, swing;
  for(let i=0;i<150;i++) {
    swing=step([22,0,0],16);
    bounced ||= swing.some(v=>v>0);
    assert.ok(swing.every(v=>Math.abs(v)<=1));
  }
  assert.ok(bounced);
  assert.deepEqual(swing,[0,0,0]);
  assert.deepEqual(step([-42,0,0],16,true),[0,0,0]);
  assert.deepEqual(step([42,0,0],1000),[0,0,0]);
});

test('3D head and hair easing is bounded and reaches a stable rest pose', async () => {
  const {easeRigAngles} = await import('../services/ax/avatar-head-rig.mjs');
  const target = [35, -8, 2];
  let angles = [0, 0, 0];
  const head = easeRigAngles(angles, target, 16, 85);
  const hair = easeRigAngles(angles, target, 16, 130);
  assert.ok(hair[0] > 0 && hair[0] < head[0] && head[0] < 35);
  assert.deepEqual(easeRigAngles(angles, target, 2000, 85),
    easeRigAngles(angles, target, 100, 85));
  for (let i = 0; i < 90; i++) angles = easeRigAngles(angles, target, 16, 130);
  assert.deepEqual(angles, target);
});

test('3D speech posture grows across a phrase and returns neutral when playback ends', async () => {
  const {speechBodyPose} = await import('../services/ax/reign-avatar.js');
  assert.deepEqual(speechBodyPose(0, true), {yaw: 0, pitch: -0, roll: 0, lean: 0});
  assert.ok(speechBodyPose(350, true).lean < speechBodyPose(700, true).lean);
  assert.equal(speechBodyPose(2000, true).lean, .62);
  assert.ok(speechBodyPose(960, true).pitch < 0);
  assert.deepEqual(speechBodyPose(2000, false), {yaw: 0, pitch: 0, roll: 0, lean: 0});
});
