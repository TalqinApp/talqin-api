// Microphone -> 16 kHz float32 chunks of 100 ms, posted to the page (which sends them to the server).
// The page asks for a 16 kHz AudioContext (the browser then resamples properly); if it could not get one,
// this resamples: average over one output step (a simple low-pass), then pick.
class Pcm16k extends AudioWorkletProcessor {
  constructor() {
    super()
    this.step = sampleRate / 16000 // input samples per output sample
    this.hist = new Float32Array(0) // the end of the previous block
    this.t = 0 // position of the next output sample, in samples of hist + block
    this.out = new Float32Array(1600)
    this.n = 0
  }

  emit(v) {
    this.out[this.n++] = v
    if (this.n === this.out.length) {
      this.port.postMessage(this.out, [this.out.buffer])
      this.out = new Float32Array(1600)
      this.n = 0
    }
  }

  process(inputs) {
    const x = inputs[0] && inputs[0][0]
    if (!x) return true
    if (this.step === 1) {
      for (let i = 0; i < x.length; i++) this.emit(x[i])
      return true
    }
    const buf = new Float32Array(this.hist.length + x.length)
    buf.set(this.hist)
    buf.set(x, this.hist.length)
    const half = this.step / 2
    while (this.t + half < buf.length) {
      const a = Math.max(0, Math.floor(this.t - half))
      const b = Math.floor(this.t + half)
      let s = 0
      for (let i = a; i <= b; i++) s += buf[i]
      this.emit(s / (b - a + 1))
      this.t += this.step
    }
    const drop = Math.max(0, buf.length - Math.ceil(this.step) - 1)
    this.hist = buf.slice(drop)
    this.t -= drop
    return true
  }
}

registerProcessor('pcm-16k', Pcm16k)
