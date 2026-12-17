const API = 'eufy_home_security/talkback';
const workletURL = new URL('./eufy-talkback-worklet.js', import.meta.url);
workletURL.search = new URL(import.meta.url).search;

const stopTracks = stream => stream?.getTracks().forEach(track => track.stop());

// Answering the browser's microphone prompt takes a click or tap, so a held press always ends before it
export const MIC_ASK = 'Allow the microphone, then press and hold Talk again.';
export const MIC_ALLOWED = 'Microphone allowed. Press and hold Talk to talk.';
// Where the browser cannot say whether it asks (no Permissions API for the microphone), a request this slow did
const PROMPT_MS = 1000;
const permissionBefore = () => {
  try {
    return navigator.permissions.query({ name: 'microphone' }).then(status => status.state, () => null);
  } catch {
    return Promise.resolve(null);
  }
};

function microphoneError(error) {
  if (error?.name === 'NotAllowedError') return 'Allow microphone access to talk.';
  if (error?.name === 'NotFoundError') return 'Connect a microphone to talk.';
  if (error?.name === 'NotReadableError') return 'Your microphone is busy.';
  return error?.message || 'Could not start talkback.';
}

export class Talkback {
  constructor(entity, connection, changed) {
    this.entity = entity;
    this.connection = connection;
    this.changed = changed;
    this.state = 'idle';
    this.onHidden = () => { if (document.hidden) this.stop(); };
    this.onLeaving = () => this.stop();
    this.onDisconnect = () => this.stop('Home Assistant disconnected.');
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
      this.changed(MIC_ASK);
      return;
    }
    const session = { inFlight: 0 };
    this.session = session;
    this.state = 'connecting';
    this.changed();
    document.addEventListener('visibilitychange', this.onHidden);
    window.addEventListener('pagehide', this.onLeaving);
    this.connection.addEventListener('disconnected', this.onDisconnect);
    session.timeout = setTimeout(() => this.stop('Talkback setup timed out.'), 22000);
    try {
      const Context = window.AudioContext || window.webkitAudioContext;
      if (!Context) throw new Error('This browser cannot capture audio for talkback.');
      const context = new Context();
      session.context = context;
      const resume = context.resume();
      resume.catch(() => {});
      // Asked within the press itself (no await before it), as Safari requires
      const before = permissionBefore();
      before.then(state => { session.permission = state; });
      session.askedAt = Date.now();
      const asking = navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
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
    const prompting = session.permission === 'prompt'
      || (session.permission == null && Date.now() - session.askedAt >= PROMPT_MS);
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
