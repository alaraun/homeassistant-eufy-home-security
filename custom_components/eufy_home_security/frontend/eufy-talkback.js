const API = 'eufy_home_security/talkback';
const workletURL = new URL('./eufy-talkback-worklet.js', import.meta.url);
workletURL.search = new URL(import.meta.url).search;

const stopTracks = stream => stream?.getTracks().forEach(track => track.stop());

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
      const mic = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
      if (this.session !== session) {
        stopTracks(mic);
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
