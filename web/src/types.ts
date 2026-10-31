// Messages and data from the Python server (server/session.py, server/quran.py).

export type Mode = 'track' | 'find' | 'memorize'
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
  piece?: [number, number] // the stretch it was heard in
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
  skipped?: number[]
  candidates?: Candidate[]
}

export interface QuranData {
  surahs: [number, string, number][] // number, name, ayah count
  markers: Record<string, string> // "sura:ayah" -> end-of-ayah glyph (Warsh font)
  pages: Record<string, [number, number]> // "sura:ayah" -> [Mushaf page 1..604, juz]
  words: [string, number, number][] // text, sura, ayah (0 = basmala)
  istiadha: string[]
}
