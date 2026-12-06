class TalkbackMicrophone extends AudioWorkletProcessor {
  constructor() {
    super();
    this.samples = Math.round(sampleRate * 0.064);
    this.frame = new DataView(new ArrayBuffer(this.samples * 2));
    this.offset = 0;
  }

  process(inputs) {
    const microphone = inputs[0]?.[0];
    if (!microphone) return true;
    for (const value of microphone) {
      const sample = Math.min(1, Math.max(-1, value));
      this.frame.setInt16(this.offset * 2, Math.round(sample * 32767), true);
      this.offset += 1;
      if (this.offset === this.samples) {
        this.port.postMessage(this.frame.buffer, [this.frame.buffer]);
        this.frame = new DataView(new ArrayBuffer(this.samples * 2));
        this.offset = 0;
      }
    }
    return true;
  }
}

registerProcessor('eufy-talkback', TalkbackMicrophone);
