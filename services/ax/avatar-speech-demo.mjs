// Flite synthetic fixture. Segment end times and baseline RMS describe the checked-in WAV.
const segments = [[193, "pau"], [224, "b"], [435, "aa"], [483, "b"], [553, "m"], [649, "uw"], [697, "v"], [772, "d"], [806, "dh"], [840, "ax"], [920, "b"], [960, "l"], [993, "uw"], [1061, "b"], [1280, "aa"], [1347, "k"], [1457, "s"], [1541, "pau"]];
const energy = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 28, 52, 61, 58, 55, 56, 55, 55, 57, 59, 65, 68, 54, 35, 55, 76, 82, 83, 86, 90, 93, 83, 63, 43, 19, 15, 20, 25, 31, 41, 55, 63, 56, 38, 21, 21, 46, 63, 70, 71, 59, 35, 30, 46, 50, 51, 55, 55, 54, 55, 58, 57, 49, 32, 11, 1, 2, 6, 12, 16, 17, 13, 6, 0, 0, 0];

// These weights control the existing portrait. The narrow rounded shape is
// a stylized prototype built from the existing atlas and localized lip warp.
const shapes = {
  pau: {open: 0, round: 0},
  b: {open: 0, round: 0},
  m: {open: 0, round: 0},
  aa: {open: .82, round: 0},
  uw: {open: .29, round: .85},
  ax: {open: .35, round: 0},
};
const consonant = {open: .16, round: 0};
const interpolate = (from, to, weight) => from + (to - from) * weight;
const quiet = {active: false, expression: 'neutral', level: 0};

export function demoPlayback(clockMs, playing, mode) {
  const index = segments.findIndex(([end]) => clockMs < end);
  if (!playing || !Number.isFinite(clockMs) || clockMs < 0 || index < 0) return quiet;

  const offset = clockMs / 20;
  const frame = Math.floor(offset);
  const level = interpolate(energy[frame] || 0, energy[frame + 1] || 0, offset - frame) / 100;
  const playback = {active: true, level, clockMs, expression: 'neutral'};
  if (mode !== 'timed') return playback;

  const [end, phone] = segments[index];
  const previous = shapes[segments[index - 1]?.[1]] ?? consonant;
  const next = shapes[segments[index + 1]?.[1]] ?? consonant;
  const target = shapes[phone] ?? consonant;
  const start = segments[index - 1]?.[0] ?? 0;
  // Blend around boundaries, while keeping closures at the center of B and M.
  const nearStart = Math.max(0, 1 - (clockMs - start) / 12) * .5;
  const nearEnd = Math.max(0, 1 - (end - clockMs) / 12) * .5;
  const shape = key => target[key] + nearStart * (previous[key] - target[key])
    + nearEnd * (next[key] - target[key]);
  const emphasis = Math.max(0, 1 - Math.abs(clockMs - 1070) / 240);
  return {...playback, motion: {
    mouthOpen: shape('open'), mouthRound: shape('round'),
    yaw: -.8 * emphasis ** 2, nod: 1.1 * emphasis ** 2, tilt: 0,
  }};
}
