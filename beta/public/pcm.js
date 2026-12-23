// Capture mono 16 kHz linear PCM independently of the archival MediaRecorder.
class MeetingPCM extends AudioWorkletProcessor {
  constructor() {
    super();
    this.frame = new Int16Array(1600);
    this.index = this.phase = this.sum = this.samples = 0;
    this.port.onmessage = () => {
      this.finished = true;
      if (this.index) this.port.postMessage(this.frame.slice(0, this.index).buffer);
      this.port.postMessage(null);
    };
  }
  process(inputs) {
    if (this.finished) return false;
    const channel = inputs[0][0];
    if (!channel) return true;
    for (const value of channel) {
      this.sum += value;
      this.samples++;
      this.phase += 16000;
      if (this.phase < sampleRate) continue;
      this.phase -= sampleRate;
      const sample = Math.max(-1, Math.min(1, this.sum / this.samples));
      this.frame[this.index++] = Math.round(sample * 32767);
      this.sum = this.samples = 0;
      if (this.index === this.frame.length) {
        this.port.postMessage(this.frame.buffer, [this.frame.buffer]);
        this.frame = new Int16Array(1600);
        this.index = 0;
      }
    }
    return true;
  }
}
registerProcessor("meeting-pcm", MeetingPCM);
