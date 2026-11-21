// What the Talqin API sends and receives (talqin-api: docs/protocol.md), for the web page and the mobile app.

export type Verdict = 'ok' | 'tashkeel' | 'letter' | 'missing' | 'unsure'

export interface WordVerdict {
  w: number // word index in the whole Quran
  v: Verdict
  t0: number // seconds from the start of the recording
  t1: number
  kind?: Verdict // for an unsure word: what the difference looked like
  exp?: string // the expected sounds, in plain Arabic letters with harakat
  got?: string // what was heard
  conf?: number // %
  why?: string // why the correct sound differs from the spelling, or why the word is only unsure (a stop not heard)
  ways?: { got: string; when: string }[] // every correct way of saying it, with when it applies (flagged words)
  piece?: [number, number] // the stretch it was heard in (added by the page)
}

export interface Extra {
  after: number // the word before the extra one
  got: string
  t0: number
  t1: number
}

export interface Candidate {
  w0: number
  w1: number
  sura: number
  ayah: number // 0 = basmala
  ayah_end: number
  score: number // 0..1
}

/** A phrase, at a pause: where it is and the verdict of each word (reciting from memory), or only where (following). */
export interface Piece {
  type: 'piece'
  t0: number
  t1: number
  heard: string
  special?: 'istiadha' | 'basmala'
  found?: boolean
  w0?: number
  w1?: number
  score?: number
  words?: WordVerdict[]
  extras?: Extra[]
  skipped?: number[] // reciting from memory: words jumped over before the phrase; following: words of w0..w1 not heard
  candidates?: Candidate[]
  elsewhere?: Candidate // heard in another surah than the reciter's: offered, not taken (the page asks)
}

/** While the reciter speaks: where they are now, the words just said, or the likely places while still unknown. */
export interface Interim {
  type: 'interim'
  word?: number // the marker: the last word heard
  said?: [number, number] | null // the words just recited (only when the place is sure)
  skipped?: number[] // ...those of them left out (not recited)
  found?: boolean // the place was found just now
  candidates?: Candidate[]
  next?: number // following: the word the reciter is probably starting as the voice comes back (a guess)
  elsewhere?: Candidate // heard in another surah while still speaking: offered, not taken (the page asks)
}

/** GET /v1/riwayat/{id}/quran: what a page needs to show the Mushaf. */
export interface QuranData {
  surahs: [number, string, number][] // number, name, ayah count
  markers: Record<string, string> // "sura:ayah" -> end-of-ayah glyph (in the riwayah's Mushaf font)
  pages: Record<string, [number, number]> // "sura:ayah" -> [Mushaf page, juz]
  words: [string, number, number][] // text, sura, ayah (0 = basmala)
  istiadha: string[]
}

/** A riwayah's streaming model, for following on the device: its files' addresses on the API. */
export interface StreamInfo {
  name: string
  version: string // part of the addresses: a new model has new addresses (cache them for good)
  size: number // bytes of the model file
  model: string // path of model.int8.onnx on the API
  tokens: string // path of tokens.txt on the API
}

/** GET /v1/riwayat/{id} (and each of GET /v1/riwayat): a riwayah the server has. */
export interface RiwayahInfo {
  id: string
  name: string // in Arabic
  short: string // in Arabic, for a header
  model: { name: string; device: string; int8: boolean } // the judging model
  mistakes?: boolean // the server can check mistakes (false: its judging model is not there yet; missing: it can)
  stream: StreamInfo | null // null: the server follows the reciter itself
  audio?: ('float32' | 'int16')[] // the formats a recitation's audio may come in (missing: float32 only)
}

/** Client -> server, on WS /v1/riwayat/{id}/recite (audio goes as binary frames: 16 kHz float32, or 16-bit
 * little-endian PCM after a start with audio: 'int16', to a server whose RiwayahInfo.audio has it). */
export type ClientMessage =
  | {
      type: 'start'
      source: 'mic' | 'file'
      word: number | null
      check?: boolean
      tracker?: 'device'
      audio?: 'int16' // binary frames as 16-bit PCM (default float32)
      range?: [number, number] // a lesson's first and last word: only they are searched (production server)
      near?: [number, number] // the pages in view, first and last word: the place unknown, looked for there first
    }
  | { type: 'stop' }
  | { type: 'seek'; word: number }
  | { type: 'place'; t: number; w0: number; w1: number; found?: boolean } // where the device heard the reciter
  | { type: 'tracker'; device: false } // the device fell behind: the server follows from now on

/** Server -> client. */
export type ServerMessage = { type: 'started' } | Interim | Piece | { type: 'done' } | { type: 'error'; message: string }
