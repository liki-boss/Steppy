// Mic capture: downsample whatever the device gives (usually 48 kHz) to 16 kHz mono PCM16,
// and post ~32 ms chunks to the page, which forwards them to the server. Each chunk carries its
// loudness too, so the page can lower Steppy's voice the instant the tenant talks over it.
class Capture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ratio = sampleRate / 16000;
    this.pos = 0;
    this.buf = new Int16Array(512); // 32 ms at 16 kHz
    this.n = 0;
    this.sq = 0;
  }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    while (this.pos < ch.length) {
      const i = Math.floor(this.pos);
      const s = Math.max(-1, Math.min(1, ch[i]));
      this.buf[this.n++] = s < 0 ? s * 0x8000 : s * 0x7fff;
      this.sq += s * s;
      if (this.n === this.buf.length) {
        this.port.postMessage({ pcm: this.buf.buffer.slice(0), level: Math.sqrt(this.sq / this.n) });
        this.n = 0;
        this.sq = 0;
      }
      this.pos += this.ratio;
    }
    this.pos -= ch.length;
    return true;
  }
}
registerProcessor("capture", Capture);
