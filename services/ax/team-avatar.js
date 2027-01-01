/* The existing neural portrait follows the sound actually being played.
 * Mouth openness follows PCM energy, not phoneme prediction. Audio never waits
 * for portrait loading or model inference. */
import { createReignAvatar, speechEnvelope, phraseCue } from '/assets/reign-avatar.js';
export { mixAxis, speechEnvelope } from '/assets/reign-avatar.js';

export function audioOutputTime(context, now = performance.now()) {
  const time = Number(context?.currentTime) || 0;
  try {
    const stamp = context.getOutputTimestamp?.();
    if (Number.isFinite(stamp?.contextTime) && stamp.contextTime >= 0 &&
        Number.isFinite(stamp.performanceTime) && stamp.performanceTime > 0 &&
        now >= stamp.performanceTime && now - stamp.performanceTime <= 500) {
      // Use a recent device timestamp, never beyond the rendered position.
      return Math.min(time, stamp.contextTime + Math.min(.1, (now - stamp.performanceTime) / 1000));
    }
  } catch { /* Older browsers expose only context and latency estimates. */ }
  const latency = Math.min(1, Math.max(0, Number(context?.baseLatency) || 0) +
    Math.max(0, Number(context?.outputLatency) || 0));
  return Math.max(0, time - latency);
}

export function pcmEnvelope(buffer) {
  if (!Number.isFinite(buffer.duration) || buffer.duration <= 0 || buffer.duration > 30 || buffer.numberOfChannels !== 1 ||
      !Number.isFinite(buffer.sampleRate) || buffer.sampleRate < 8000 || buffer.sampleRate > 192000) throw Error('audio limit');
  const pcm = buffer.getChannelData(0), window = Math.max(1, Math.round(buffer.sampleRate / 100));
  if (!pcm.length || pcm.length > buffer.sampleRate * 30 + 1) throw Error('audio limit');
  const values = new Float32Array(Math.ceil(pcm.length / window));
  for (let offset = 0, index = 0; offset < pcm.length; offset += window, index++)
    values[index] = speechEnvelope(pcm.subarray(offset, Math.min(pcm.length, offset + window)));
  return {values, step: window / buffer.sampleRate};
}

export function createTeamAvatar({canvas, api, onStatus = () => {}}) {
  let ready = false, dead = false, unlocked = false, revision = 0, pending = null;
  let audioContext = null, clip = null, queued = null, drainTimer = null, playbackTimer = null, requestAbort = null;
  let speaking = false, loadingAudio = false;
  let livePlayback = null;
  const resumeWaiters = new Set();
  function status(state, message) {
    if (!dead) onStatus({state, message, audioEnabled: !!(unlocked && audioContext?.state === 'running'),
      retryAvailable: !!(pending && unlocked && audioContext?.state === 'running')});
  }
  function playbackState() {
    if (livePlayback) { canvas.dataset.audioState = livePlayback.audioState || 'running'; return livePlayback; }
    canvas.dataset.audioState = audioContext?.state || 'locked';
    if (!clip) return {active: false};
    if (audioContext?.state !== 'running') return {active: false, clockMs: clip.position * 1000, segment: clip.segment};
    const position = audioOutputTime(audioContext);
    clip.position = position;
    const elapsed = position - clip.start;
    const active = elapsed >= 0 && elapsed < clip.duration;
    if (active && !speaking) { speaking = true; status('speaking', clip.text || 'REIGN is speaking.'); }
    const index = Math.max(0, Math.min(clip.envelope.values.length - 1, elapsed / clip.envelope.step));
    const low = Math.floor(index), fraction = index - low;
    const level = active ? clip.envelope.values[low] * (1 - fraction) +
      clip.envelope.values[Math.min(low + 1, clip.envelope.values.length - 1)] * fraction : 0;
    return {active, level, expression: clip.expression, phrase: clip.phrase, clockMs: position * 1000,
      cueMs: clip.start * 1000, expressionSource: clip.expressionSource, segment: clip.segment};
  }
  const portrait = createReignAvatar({canvas, render3D: true,
    onStatus(value) {
      if (dead) return;
      ready = value.state === 'ready';
      if (value.state === 'ready' && (speaking || pending || loadingAudio)) return;
      status(value.state, value.message);
    }, getPlaybackState: playbackState});
  function wakeResumeWaiters() { for (const resume of [...resumeWaiters]) resume(); }
  function endAudio() {
    if (drainTimer !== null) clearTimeout(drainTimer); drainTimer = null;
    if (playbackTimer !== null) clearTimeout(playbackTimer); playbackTimer = null;
    for (const item of [clip, queued]) {
      if (!item) continue;
      item.source.onended = null;
      try { item.source.stop(); } catch {}
      item.source.disconnect();
      item.resolve();
    }
    clip = queued = null;
    speaking = false; portrait.setPlaybackState({active: false});
  }
  function stop() {
    revision++; pending = null; loadingAudio = false;
    livePlayback = null;
    requestAbort?.abort(); requestAbort = null;
    endAudio(); wakeResumeWaiters(); portrait.stop();
    if (ready) status('ready', 'REIGN is ready.');
  }
  function startLivePlayback() {
    stop(); livePlayback = {active: false, audioState: 'connecting'};
    portrait.setPlaybackState(livePlayback);
  }
  function setLivePlayback(value = {}, segmentText) {
    // Incoming native WebRTC audio owns the same prepared portrait. An idle
    // live microphone must not erase another participant's cached room speech.
    if (!livePlayback && !value.active) return;
    if (!livePlayback) startLivePlayback();
    livePlayback = {...value, active: value.active === true, phrase: phraseCue(segmentText,value.expression)};
    portrait.setPlaybackState(livePlayback);
    if (livePlayback.active && !speaking) { speaking = true; status('speaking', 'REIGN is speaking live.'); }
    else if (!livePlayback.active && speaking) { speaking = false; status('ready', 'REIGN is listening.'); }
  }
  function endLivePlayback() { if (livePlayback) stop(); }
  function finishWhenHeard() {
    if (drainTimer !== null) clearTimeout(drainTimer); drainTimer = null;
    if (!clip?.ended || audioContext?.state !== 'running') return;
    if (audioOutputTime(audioContext) < clip.start + clip.duration &&
        performance.now() - clip.endedAt < 1500) {
      drainTimer = setTimeout(finishWhenHeard, 10);
      return;
    }
    const previous = clip;
    previous.source.onended = null;
    previous.source.disconnect();
    clip = queued; queued = null; speaking = false;
    previous.resolve();
    if (clip) {
      tickPlayback();
      if (clip.ended) finishWhenHeard();
    } else {
      portrait.setPlaybackState({active: false});
    }
  }
  function tickPlayback() {
    if (playbackTimer !== null) clearTimeout(playbackTimer); playbackTimer = null;
    if (dead || !clip) return;
    portrait.setPlaybackState(playbackState());
    // Audio status and completion work even if the portrait is still loading,
    // missing, or its animation is hidden. This loop exists only during output.
    if (audioContext?.state === 'running') playbackTimer = setTimeout(tickPlayback, 33);
  }
  function contextChanged() {
    if (dead || !audioContext) return;
    unlocked = audioContext.state === 'running';
    canvas.dataset.audioState = audioContext.state;
    if (audioContext.state === 'closed') {
      const interrupted = !!(clip || loadingAudio || pending);
      stop();
      if (interrupted) status('paused', 'The audio connection closed. The written reply is saved; enable audio before asking again.');
      return;
    }
    if (!unlocked) {
      if (playbackTimer !== null) clearTimeout(playbackTimer); playbackTimer = null;
      speaking = false; portrait.setPlaybackState(playbackState());
      if (clip || loadingAudio || pending) status('paused', 'REIGN audio is paused. Tap Enable REIGN audio to resume.');
    } else {
      // A long suspension is not running output time. Give the device tail a
      // fresh bounded drain window when the audio clock starts moving again.
      if (clip?.ended) clip.endedAt = performance.now();
      wakeResumeWaiters(); finishWhenHeard();
      if (clip) tickPlayback();
    }
  }
  async function unlock() {
    if (dead) return false;
    try {
      const Audio = window.AudioContext || window.webkitAudioContext;
      if (!Audio) throw Error('audio unavailable');
      if (!audioContext || audioContext.state === 'closed') {
        audioContext?.removeEventListener('statechange', contextChanged);
        audioContext = new Audio(); audioContext.addEventListener('statechange', contextChanged);
      }
      // This call begins synchronously inside Ask, Talk, or Listen's gesture.
      await audioContext.resume();
      if (dead) return false;
      contextChanged();
      if (!unlocked) { status('paused', 'Tap Enable REIGN audio to hear the reply.'); return false; }
      if (pending) { const next = pending; pending = null; void play(next.roomId, next.event); }
      else if (!clip && !loadingAudio) status('ready', 'REIGN audio is enabled.');
      return true;
    } catch {
      unlocked = false;
      status('paused', 'Audio could not start. Tap Enable REIGN audio to try again. The written reply is saved.');
      return false;
    }
  }
  function waitUntilRunning(current) {
    if (dead || current !== revision) return Promise.resolve(false);
    if (audioContext?.state === 'running') return Promise.resolve(true);
    status('paused', 'REIGN audio is paused. Tap Enable REIGN audio to resume.');
    return new Promise(resolve => {
      const check = () => {
        if (dead || current !== revision || audioContext?.state === 'running') {
          resumeWaiters.delete(check); resolve(!dead && current === revision && audioContext?.state === 'running');
        }
      };
      resumeWaiters.add(check); check();
    });
  }
  async function play(roomId, event) {
    if (dead) return;
    const data = event?.data || {};
    let segments = Array.isArray(data.segments) ? data.segments.slice(0, 4) : [];
    if (!segments.length && data.audio_id) segments = [{audio_id: data.audio_id, text: data.text, expression: 'neutral', annotated: false}];
    if (!segments.some(segment => segment.audio_id)) {
      if (clip || pending || loadingAudio || livePlayback) return;
      status(data.speech_status === 'unavailable' ? 'error' : 'ready', data.speech_status === 'unavailable'
        ? 'The reply is saved, but speech could not be generated.' : 'REIGN replied in the conversation.');
      return;
    }
    stop();
    if (!unlocked || !audioContext || audioContext.state !== 'running') {
      pending = {roomId, event}; status('paused', 'Tap Enable REIGN audio to hear this reply.'); return;
    }
    const current = revision;
    requestAbort = new AbortController(); loadingAudio = true;
    const abort = requestAbort, context = audioContext;
    let index = 0;
    const load = async segment => {
      if (!/^[a-f0-9-]{36}$/.test(segment?.audio_id || '')) return null;
      const blob = await api('/api/team/rooms/' + encodeURIComponent(roomId) + '/audio/' + encodeURIComponent(segment.audio_id),
        'GET', undefined, {responseType: 'blob', signal: abort.signal, timeout: 45000});
      if (dead || current !== revision) return null;
      if (blob.size > 1_500_000) throw Error('audio limit');
      const buffer = await context.decodeAudioData(await blob.arrayBuffer());
      if (dead || current !== revision) return null;
      return {buffer, envelope: pcmEnvelope(buffer)};
    };
    // Schedule one buffer ahead on the audio clock. Device latency affects
    // the face and completion notifications, never the next source's start.
    status('buffering', 'Preparing REIGN’s voice…');
    try {
      for (; index < segments.length; index++) {
        if (queued) await clip.done;
        if (dead || current !== revision) return;
        const segment = segments[index];
        if (index && !clip) status('buffering', 'Preparing REIGN’s next sentence…');
        const decoded = await load(segment);
        if (dead || current !== revision) return;
        if (!decoded) continue;
        if (!await waitUntilRunning(current) || current !== revision) return;
        const {buffer, envelope} = decoded;
        const source = context.createBufferSource();
        source.buffer = buffer;
        source.connect(context.destination);
        const start = Math.max(context.currentTime + .02, clip ? clip.start + clip.duration : 0);
        const annotated = segment.annotated !== false && ['neutral', 'warm', 'thoughtful', 'concerned'].includes(segment.expression);
        const item = {source, start, duration: buffer.duration, position: audioOutputTime(context), envelope,
          expression: annotated ? segment.expression : 'neutral', expressionSource: annotated ? 'response-segment' : 'neutral',
          text: segment.text, phrase: phraseCue(segment.text,segment.expression), segment: index + 1, ended: false};
        item.done = new Promise(resolve => { item.resolve = resolve; });
        source.onended = () => {
          if (current !== revision || dead) return;
          item.ended = true; item.endedAt = performance.now(); finishWhenHeard();
        };
        try { source.start(start); }
        catch (error) { source.disconnect(); throw error; }
        if (clip) queued = item;
        else { clip = item; tickPlayback(); }
      }
      while (current === revision && clip) await clip.done;
      if (current === revision) { endAudio(); portrait.stop(); status('ready', 'REIGN is ready.'); }
    } catch {
      // A failed prefetch must never cut off the sentence already playing.
      if (current === revision && clip) await clip.done;
      if (!dead && current === revision) {
        endAudio(); portrait.stop();
        pending = {roomId, event: {data: {...data, segments: segments.slice(index)}}};
        status('error', 'REIGN’s remaining speech could not load. Tap Retry REIGN audio to try again. The written reply is saved.');
      }
    } finally {
      if (current === revision) { loadingAudio = false; requestAbort = null; }
    }
  }
  function destroy() {
    if (dead) return;
    stop(); dead = true; portrait.destroy();
    if (audioContext) {
      audioContext.removeEventListener('statechange', contextChanged);
      void audioContext.close().catch(() => {});
    }
    audioContext = null; ready = false;
  }
  return {play, stop, unlock, destroy, startLivePlayback, setLivePlayback, endLivePlayback,
    acknowledgeSpeechEnd: () => portrait.acknowledgeSpeechEnd(),
    setListeningLevel: value => portrait.setListeningLevel?.(value)};
}
