// The streaming model through sherpa-onnx's WebAssembly runtime (talqin-mobile: web/ear/sherpa-onnx): audio in, the sounds it
// heard out, each with its time in the recording. It hears 0.32 s slices and writes a sound about 0.3-0.5 s after
// it is said.
import type { Sounds } from './sounds'

export interface Token {
  code: number // the sound, as Sounds numbers it
  t: number // when it was heard: seconds from the start of the recitation
}

/** The runtime once loaded: its Module (with the model files in its file system) and sherpa-onnx's JS API. */
export interface Runtime {
  Module: unknown
  createOnlineRecognizer: (Module: unknown, config: object) => Recognizer
}
interface Stream {
  acceptWaveform(sampleRate: number, pcm: Float32Array): void
  inputFinished(): void
  free(): void
}
interface Recognizer {
  createStream(): Stream
  isReady(s: Stream): boolean
  decode(s: Stream): void
  reset(s: Stream): void
  getResult(s: Stream): { tokens: string[]; timestamps: number[]; start_time: number }
  free(): void
}

const SR = 16000

export function recognizer(rt: Runtime, model: string, tokens: string): Recognizer {
  return rt.createOnlineRecognizer(rt.Module, {
    featConfig: { sampleRate: SR, featureDim: 80 },
    modelConfig: {
      transducer: { encoder: '', decoder: '', joiner: '' },
      paraformer: { encoder: '', decoder: '' },
      zipformer2Ctc: { model },
      nemoCtc: { model: '' },
      toneCtc: { model: '' },
      tokens,
      numThreads: 1,
      provider: 'cpu',
      debug: 0,
      modelType: '',
      modelingUnit: 'cjkchar',
      bpeVocab: '',
    },
    decodingMethod: 'greedy_search',
    maxActivePaths: 4,
    enableEndpoint: 0,
    rule1MinTrailingSilence: 2.4,
    rule2MinTrailingSilence: 1.2,
    rule3MinUtteranceLength: 20,
    hotwordsFile: '',
    hotwordsScore: 1.5,
    ctcFstDecoderConfig: { graph: '', maxActive: 3000 },
    ruleFsts: '',
    ruleFars: '',
  })
}

export class Hearing {
  fedS = 0 // seconds of audio given to the model since the start
  segmentTokens = 0 // sounds written since the model last started afresh
  private stream: Stream
  private shown = 0 // sounds of the current result already handed out

  constructor(private rec: Recognizer, private sounds: Sounds) {
    this.stream = rec.createStream()
  }

  /** A new recitation: a fresh stream, times from 0 again. */
  begin() {
    this.stream.free()
    this.stream = this.rec.createStream()
    this.fedS = 0
    this.shown = this.segmentTokens = 0
  }

  /** New audio (16 kHz); returns the sounds the model wrote meanwhile. */
  feed(pcm: Float32Array): Token[] {
    this.stream.acceptWaveform(SR, pcm)
    this.fedS += pcm.length / SR
    let decoded = false
    while (this.rec.isReady(this.stream)) {
      this.rec.decode(this.stream)
      decoded = true
    }
    return decoded ? this.collect() : []
  }

  /** The recitation ended: half a second of silence and the end of input, so the last sounds come out too. */
  flush(): Token[] {
    this.stream.acceptWaveform(SR, new Float32Array(SR / 2))
    this.stream.inputFinished()
    while (this.rec.isReady(this.stream)) this.rec.decode(this.stream)
    return this.collect()
  }

  /** Start afresh, in a long silence: the model's training pieces start after a pause, and its result stays short. */
  restart() {
    this.rec.reset(this.stream)
    this.shown = this.segmentTokens = 0
  }

  private collect(): Token[] {
    const r = this.rec.getResult(this.stream)
    const out: Token[] = []
    for (let i = this.shown; i < r.tokens.length; i++) {
      const code = this.sounds.codeOf(r.tokens[i])
      if (code !== undefined) out.push({ code, t: r.start_time + r.timestamps[i] })
    }
    this.shown = this.segmentTokens = r.tokens.length
    return out
  }
}
