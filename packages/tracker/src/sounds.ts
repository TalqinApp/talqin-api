// The Quran as the device searches it: the same one-character-per-sound stream the server builds (talqin/quran.py),
// sent by the server itself (/v1/riwayat/{id}/sounds), so the device and the server can never disagree about it.

/** What /v1/riwayat/{id}/sounds sends. */
export interface SoundsData {
  version: string
  chars: Record<string, string> // sound -> its one character in `words`
  words: string[] // every word's sounds, as characters
  spans: [number, number][] // each surah's stretch of the stream, as locate.py searches it
  basmala: number[] // the basmala's words (before every surah but 9)
  istiadha: string // أعوذ بالله من الشيطان الرجيم, as characters
  arabic: { letters: Record<string, string>; haraka: Record<string, string>; long: Record<string, string>; shadda: string; sukun: string }
}

export class Sounds {
  readonly stream: Uint8Array // every sound of the Quran, as a small number
  readonly wordStart: Int32Array
  readonly wordLen: Int32Array
  readonly tokWord: Int32Array // the word of every sound of the stream
  readonly spans: [number, number][]
  readonly isBasmala: Uint8Array
  readonly istiadha: Uint8Array
  readonly nWords: number
  private readonly code = new Map<string, number>() // sound -> number
  private readonly sound: string[] = [] // number -> sound
  private readonly base: number

  constructor(readonly data: SoundsData) {
    this.base = Math.min(...Object.values(data.chars).map((c) => c.charCodeAt(0)))
    for (const [s, c] of Object.entries(data.chars)) {
      this.code.set(s, c.charCodeAt(0) - this.base)
      this.sound[c.charCodeAt(0) - this.base] = s
    }
    const n = (this.nWords = data.words.length)
    this.wordStart = new Int32Array(n)
    this.wordLen = new Int32Array(n)
    let total = 0
    for (let w = 0; w < n; w++) {
      this.wordStart[w] = total
      this.wordLen[w] = data.words[w].length
      total += data.words[w].length
    }
    this.stream = new Uint8Array(total)
    this.tokWord = new Int32Array(total)
    for (let w = 0, k = 0; w < n; w++)
      for (const c of data.words[w]) {
        this.stream[k] = c.charCodeAt(0) - this.base
        this.tokWord[k++] = w
      }
    this.spans = data.spans
    this.isBasmala = new Uint8Array(n)
    for (const w of data.basmala) this.isBasmala[w] = 1
    this.istiadha = this.fromChars(data.istiadha)
  }

  fromChars(s: string): Uint8Array {
    return Uint8Array.from(s, (c) => c.charCodeAt(0) - this.base)
  }

  /** The model's sounds (as tokens.txt writes them) as numbers; anything the Quran index does not know is left out. */
  encode(tokens: string[]): Uint8Array {
    const out: number[] = []
    for (const t of tokens) {
      const c = this.code.get(t)
      if (c !== undefined) out.push(c)
    }
    return Uint8Array.from(out)
  }

  codeOf(token: string): number | undefined {
    return this.code.get(token)
  }

  /** The end of word w in the stream (where the reciter is once they said it). */
  after(w: number): number {
    return this.wordStart[w] + this.wordLen[w]
  }

  /** Sounds written as plain Arabic letters with harakat (talqin/checker.py to_arabic), to show what was heard. */
  toArabic(codes: Uint8Array): string {
    const { letters, haraka, long, shadda, sukun } = this.data.arabic
    const toks = Array.from(codes, (c) => this.sound[c])
    const vowel = (t: string) => t in long || t in haraka
    const base = (t: string) => {
      const half = t.slice(0, t.length >> 1)
      return half + half === t ? half : t
    }
    let out = ''
    toks.forEach((t, i) => {
      if (vowel(t)) {
        if (!out || vowel(toks[i - 1])) out += 'ا' // a vowel with no consonant before it
        out += haraka[t[0]] + (long[t] ?? '')
      } else {
        out += (letters[base(t)] ?? '') + (base(t) !== t ? shadda : '')
        if (i + 1 === toks.length || !vowel(toks[i + 1])) out += sukun
      }
    })
    return out.normalize('NFC')
  }
}
