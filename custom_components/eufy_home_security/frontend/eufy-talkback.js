const API = 'eufy_home_security/talkback';
const workletURL = new URL('./eufy-talkback-worklet.js', import.meta.url);
workletURL.search = new URL(import.meta.url).search;

const stopTracks = stream => stream?.getTracks().forEach(track => track.stop());

const MIC = { audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } };
// Answering the browser's microphone prompt takes a click or tap, so a held press always ends before it.
// Where the browser reports its microphone permission the card asks with a tap first (allow()); these
// messages are for browsers that do not.
export const MIC_ASK = 'Allow the microphone, then press and hold Talk again.';
export const MIC_ALLOWED = 'Microphone allowed. Press and hold Talk to talk.';
// A press or click while the browser still asks (either talk mode)
export const MIC_PENDING = "Answer the browser's microphone prompt first.";
// A tap-to-allow the browser refused without blocking the microphone for the site (a dismissed prompt)
export const MIC_NOT_ALLOWED = 'The microphone was not allowed. Tap to try again.';
// Without the Permissions API, a request still pending this long at the release was a prompt
const PROMPT_MS = 1000;
// Longer than a talk takes to start at most: the previous talk's end, the live view, over WebRTC a call to the
// station, and the camera's answer
const SETUP_MS = 40000;

function microphoneError(error) {
  if (error?.name === 'NotAllowedError') return 'Allow microphone access to talk.';
  if (error?.name === 'NotFoundError') return 'Connect a microphone to talk.';
  if (error?.name === 'NotReadableError') return 'Your microphone is busy.';
  return error?.message || 'Could not start talkback.';
}

// The browser's microphone permission now, or null where it does not say
async function queryMicrophone() {
  try {
    return (await navigator.permissions.query({ name: 'microphone' })).state;
  } catch {
    return null;
  }
}

export class Talkback {
  constructor(entity, connection, changed) {
    this.entity = entity;
    this.connection = connection;
    this.changed = changed;
    this.state = 'idle';
    // The browser's microphone permission ('granted', 'prompt', 'denied'), or null where it does not say
    this.permission = null;
    // The watched PermissionStatus: the browser keeps it, and all its handler reaches, while the handler is set
    this.watched = null;
    this.ended = false;
    this.allowing = false;
    this.onHidden = () => { if (document.hidden) this.stop(); };
    this.onLeaving = () => this.stop();
    this.onDisconnect = () => this.stop('Home Assistant disconnected.');
  }

  // Follow the browser's microphone permission (where it reports one) until unwatch()
  async watchPermission() {
    try {
      const status = await navigator.permissions.query({ name: 'microphone' });
      if (this.ended) return;
      this.permission = status.state;
      this.watched = status;
      status.onchange = () => {
        this.permission = status.state;
        this.changed();
      };
    } catch {
      this.permission = null;
    }
  }

  // The live view ended (stop() ends one talk): also for a permission query still on its way
  unwatch() {
    this.ended = true;
    if (this.watched) this.watched.onchange = null;
    this.watched = null;
  }

  // Ask for the microphone with a tap (the browser may prompt) and close it again: the next press talks
  async allow() {
    if (this.asking) return;
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
      this.changed('Open the dashboard over HTTPS to use your microphone.');
      return;
    }
    const asking = navigator.mediaDevices.getUserMedia(MIC);
    this.asking = asking;
    this.allowing = true;
    this.changed();
    let message = '';
    try {
      stopTracks(await asking);
      // Safari can keep reporting 'prompt' after a grant for the page
      this.permission = 'granted';
    } catch (error) {
      if (error?.name !== 'NotAllowedError') message = microphoneError(error);
      // Blocked only when the browser says so: a dismissed prompt leaves the permission at 'prompt'
      else if (await queryMicrophone() === 'denied') this.permission = 'denied';
      else message = MIC_NOT_ALLOWED;
    } finally {
      this.asking = null;
      this.allowing = false;
    }
    this.changed(message);
  }

  toggle() {
    if (this.session) this.stop();
    else void this.start();
  }

  async start() {
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
      this.changed('Open the dashboard over HTTPS to use your microphone.');
      return;
    }
    // The browser still asks for an earlier press: no second request
    if (this.asking) {
      this.changed(MIC_PENDING);
      return;
    }
    const session = { inFlight: 0 };
    this.session = session;
    this.state = 'connecting';
    this.changed();
    document.addEventListener('visibilitychange', this.onHidden);
    window.addEventListener('pagehide', this.onLeaving);
    this.connection.addEventListener('disconnected', this.onDisconnect);
    session.timeout = setTimeout(() => this.stop('Talkback setup timed out.'), SETUP_MS);
    try {
      const Context = window.AudioContext || window.webkitAudioContext;
      if (!Context) throw new Error('This browser cannot capture audio for talkback.');
      const context = new Context();
      session.context = context;
      const resume = context.resume();
      resume.catch(() => {});
      // Asked before any await, so a release while the browser asks finds the request pending
      session.askedAt = Date.now();
      const asking = navigator.mediaDevices.getUserMedia(MIC);
      this.asking = asking;
      let mic;
      try {
        mic = await asking;
      } catch (error) {
        // A press released while the browser asked hears why the microphone stayed off
        if (!this.session && session.prompted) this.changed(microphoneError(error));
        throw error;
      } finally {
        this.asking = null;
      }
      if (this.session !== session) {
        stopTracks(mic);
        if (!this.session && session.prompted) this.changed(MIC_ALLOWED);
        return;
      }
      session.mic = mic;
      mic.getAudioTracks().forEach(track => track.addEventListener('ended', () => {
        if (this.session === session) this.stop('Microphone disconnected.');
      }, { once: true }));
      await resume;
      await context.audioWorklet.addModule(workletURL.href);
      if (this.session !== session) return;
      const unsubscribe = await this.connection.subscribeMessage(event => this.onEvent(session, event), {
        type: `${API}/start`, entity_id: this.entity, sample_rate: context.sampleRate,
      }, { resubscribe: false });
      if (this.session === session) session.unsubscribe = unsubscribe;
      else unsubscribe().catch(() => {});
    } catch (error) {
      if (this.session === session) this.stop(microphoneError(error));
    }
  }

  onEvent(session, event) {
    if (this.session !== session) return;
    if (event.state === 'stopped') {
      this.stop(event.error || 'Talkback ended.');
      return;
    }
    if (event.state !== 'ready' || session.worklet) return;
    try {
      session.source = session.context.createMediaStreamSource(session.mic);
      session.worklet = new AudioWorkletNode(session.context, 'eufy-talkback', {
        channelCount: 1, channelCountMode: 'explicit',
        processorOptions: { frameSamples: event.frame_samples },
      });
      session.worklet.port.onmessage = ({ data }) => this.send(session, event.token, data);
      session.source.connect(session.worklet);
      // The worklet sends PCM through its port and leaves its speaker output silent.
      session.worklet.connect(session.context.destination);
      clearTimeout(session.timeout);
      this.state = 'talking';
      this.changed();
    } catch (error) {
      this.stop(microphoneError(error));
    }
  }

  send(session, token, audio) {
    if (this.session !== session || session.inFlight >= 3) return;
    session.inFlight += 1;
    const pcm = btoa(String.fromCharCode(...new Uint8Array(audio)));
    this.connection.sendMessagePromise({ type: `${API}/audio`, entity_id: this.entity, token, pcm })
      .catch(error => { if (this.session === session) this.stop(microphoneError(error)); })
      .finally(() => { session.inFlight -= 1; });
  }

  // The end of a held press: while the browser still asks for the microphone, say how to talk instead
  release() {
    const session = this.session;
    if (!session) return;
    const asking = this.asking && !session.mic;
    const prompting = this.permission === null && Date.now() - session.askedAt >= PROMPT_MS;
    session.prompted = asking && prompting;
    this.stop(session.prompted ? MIC_ASK : '');
  }

  stop(message = '') {
    const session = this.session;
    if (!session) return;
    this.session = null;
    this.state = 'idle';
    clearTimeout(session.timeout);
    document.removeEventListener('visibilitychange', this.onHidden);
    window.removeEventListener('pagehide', this.onLeaving);
    this.connection.removeEventListener('disconnected', this.onDisconnect);
    stopTracks(session.mic);
    session.source?.disconnect();
    session.worklet?.disconnect();
    session.worklet?.port.close();
    session.context?.close().catch(() => {});
    session.unsubscribe?.().catch(() => {});
    this.changed(message);
  }
}
