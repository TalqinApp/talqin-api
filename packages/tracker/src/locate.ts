// Where in the Quran: talqin/locate.py, line for line, on the device. Same scores, same thresholds, same tie-breaks
// (test/replay_follow.ts checks it gives the server's answers on thousands of recorded pieces).
import { fit, hw, hwEnds, Query, startOf } from './edlib'
import type { Sounds } from './sounds'

export const BACK = 600 // follow window, in sounds around where the reciter was (about 80 words each way)
export const FWD = 600

/** score: 1 - edit distance per heard sound; maybe: when other places nearby fit as well (follow), the last word at
 * each of them, nearest first (empty when the place is sure). */
export interface Place {
  score: number
  w0: number
  w1: number
  maybe: number[]
}

/** Python's round(x, 3): to the nearest thousandth, and when x is exactly halfway, to the even one. */
export function round3(x: number): number {
  const s = x * 16 // exact; an odd multiple of 1/16 is the only way a float lies exactly halfway at the 4th decimal
  if (Number.isInteger(s) && Math.abs(s % 2) === 1) {
    const low = Math.floor(x * 1000)
    return (low % 2 === 0 ? low : low + 1) / 1000
  }
  return Number(x.toFixed(3))
}

type Loc = [number, number]
const before = (a: Loc, b: Loc) => a[0] - b[0] || a[1] - b[1]

/** Where to search, by surah number: only one surah, or all but one. */
export interface Scope {
  only?: number
  skip?: number
}

export class Locator {
  constructor(readonly s: Sounds) {}

  private hw(Q: Query, lo: number, hi: number): [number, Loc[]] {
    return hw(Q, this.s.stream, lo, hi)
  }

  /** Place of the words heard as q, found at sounds a..b of the stream. */
  words(q: Uint8Array, a: number, b: number): Place {
    const { tokWord, wordLen, wordStart, stream, nWords } = this.s
    const hits = new Map<number, number>()
    for (let k = a; k <= b; k++) hits.set(tokWord[k], (hits.get(tokWord[k]) ?? 0) + 1)
    const all = [...hits.keys()].sort((x, y) => x - y)
    const half = all.filter((w) => 2 * hits.get(w)! >= wordLen[w])
    const ws = half.length ? half : all
    // The alignment may stop a sound short of an edge word or borrow one from a neighbour: keep the word range
    // whose sounds fit what was heard best (see fit; the found one wins ties).
    const ranges: Loc[] = [[ws[0], ws[ws.length - 1]]]
    for (const i of [-1, 0, 1]) for (const j of [-1, 0, 1]) ranges.push([ws[0] + i, ws[ws.length - 1] + j])
    let best: [number, number, number, number] | null = null
    for (const [x0, x1] of ranges) {
      if (0 <= x0 && x0 <= x1 && x1 < nWords) {
        const [d, s] = fit(q, stream.subarray(wordStart[x0], wordStart[x1] + wordLen[x1]))
        if (best === null || s > best[1]) best = [d, s, x0, x1]
      }
    }
    return { score: round3(1 - best![0] / q.length), w0: best![2], w1: best![3], maybe: [] }
  }

  /** The k best places in the whole Quran (only in surah `only`, or in all but surah `skip`, when given), best first,
   * without overlaps. */
  candidates(q: Uint8Array, k = 5, { only, skip }: Scope = {}): Place[] {
    const Q = new Query(q)
    const { stream } = this.s
    const spans = this.s.spans.filter((_, i) => (only === undefined || i + 1 === only) && i + 1 !== skip)
    // Every surah's best places, as locate.py, which keeps up to 6 of each and then the 4k best of all, by edit
    // distance, start and end. Starts are found only where they can matter (they cost a small alignment each).
    const bySpan = spans.map(([lo, hi]) => ({ lo, hi, ends: hwEnds(Q, stream, lo, hi) }))
    const levels = bySpan.map((x) => [x.ends[0], Math.min(6, x.ends[1].length)] as const).sort((x, y) => x[0] - y[0])
    let need = 4 * k
    let cut = Infinity // the largest edit distance that can reach the 4k best
    for (const [d, n] of levels) {
      if (need <= 0) {
        if (d > cut) break
      }
      cut = d
      need -= n
    }
    const found: [number, number, number][] = []
    for (const { lo, ends: [d, ends] } of bySpan)
      if (d <= cut)
        for (const e of ends.slice(0, 6)) found.push([d, startOf(q, stream, lo, e, d), e])
    found.sort((x, y) => x[0] - y[0] || x[1] - y[1] || x[2] - y[2])
    const out: Place[] = []
    for (const [, a, b] of found.slice(0, 4 * k)) {
      const p = this.words(q, a, b)
      if (!out.some((o) => p.w0 <= o.w1 && o.w0 <= p.w1)) out.push(p)
    }
    return out.sort((x, y) => y.score - x.score).slice(0, k)
  }

  /** Place of q when the reciter was last at sound `pos`: reading on wins unless going back fits clearly better (a
   * repeat), because nearby ayahs share phrases. Among places that fit exactly as well, the nearest to `pos`. When
   * other places fit as well or nearly, `maybe` lists them (the last word at each, nearest first). */
  follow(q: Uint8Array, pos: number): Place {
    const Q = new Query(q)
    const n = this.s.stream.length
    const lo = Math.max(0, pos - BACK)
    const hi = Math.min(n, pos + FWD + 3 * q.length)
    const full = this.hw(Q, lo, hi)
    const fs = Math.max(lo, pos - 2)
    const fwd = fs < hi - Math.floor(q.length / 2) ? this.hw(Q, fs, hi) : full
    // Same end but a better start: the reciter went back a word or two after the pause.
    const back = full[1][0][1] === fwd[1][0][1] && full[0] < fwd[0]
    let [d, locs] = fwd[0] <= full[0] + 0.1 * q.length && !back ? fwd : full
    if (d === full[0]) locs = full[1]
    const near = (loc: Loc): Loc => [Math.max(loc[0] - pos, pos - 1 - loc[1], 0), loc[0] < pos ? 1 : 0] // reading on first
    let best = locs[0]
    for (const loc of locs) if (before(near(loc), near(best)) < 0) best = loc
    const alike = [...locs, ...(d > full[0] ? full[1].slice(0, 1) : [])] // a place back fits a bit better: not sure
    const order = alike.map((loc, i) => [near(loc), i, loc] as const).sort((x, y) => before(x[0], y[0]) || x[1] - y[1])
    const ends = [...new Set(order.map(([, , loc]) => this.s.tokWord[loc[1]]))]
    const place = this.words(q, best[0], best[1])
    place.maybe = ends.length > 1 ? ends.slice(0, 3) : []
    return place
  }

  /** Is the best candidate a clear answer: a long enough piece and a good fit with nothing close, or a long piece heard
   * sound for sound where every other place differs? */
  clear(cands: Place[], n: number): boolean {
    if (!cands.length || n < 10 || cands[0].score < 0.7) return false
    return cands.length === 1 || cands[0].score - cands[1].score >= 0.08 || (cands[0].score === 1 && cands[1].score < 1 && n >= 15)
  }
}
