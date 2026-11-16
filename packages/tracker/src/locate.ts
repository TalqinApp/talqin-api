// Where in the Quran: talqin/locate.py, line for line, on the device. Same scores, same thresholds, same tie-breaks
// (test/replay_follow.ts checks it gives the server's answers on thousands of recorded pieces).
import { fit, hw, hwEnds, prefix, Query, startOf } from './edlib'
import type { Sounds } from './sounds'

export const BACK = 600 // follow window, in sounds around where the reciter was (about 80 words each way)
export const FWD = 600
export const BACK_BY = 2 // reading on may fit worse than going back by this many sounds when they are the phrase's
export const LEAD = 2 // first ones (these): a phrase's first sounds are said as after a stop
export const SKIP_SOUNDS = 4 // words left out of a phrase count as skipped from this many sounds unheard (one short
// word unheard is as often the model's miss)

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

/** Where to search, by surah number: only one surah, or all but one; and only within sounds [lo, hi) when given (a
 * lesson's ayahs). */
export interface Scope {
  only?: number
  skip?: number
  within?: Loc
}

export class Locator {
  constructor(readonly s: Sounds) {}

  private hw(Q: Query, lo: number, hi: number): [number, Loc[]] {
    return hw(Q, this.s.stream, lo, hi)
  }

  /** Place of the words heard as q, found at sounds a..b of the stream (its words within sounds [within), if given). */
  words(q: Uint8Array, a: number, b: number, within?: Loc): Place {
    const { tokWord, wordLen, wordStart, stream, nWords } = this.s
    const [first, last] = within ? [tokWord[within[0]], tokWord[within[1] - 1]] : [0, nWords - 1]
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
      if (first <= x0 && x0 <= x1 && x1 <= last) {
        const [d, s] = fit(q, stream.subarray(wordStart[x0], wordStart[x1] + wordLen[x1]))
        if (best === null || s > best[1]) best = [d, s, x0, x1]
      }
    }
    return { score: round3(1 - best![0] / q.length), w0: best![2], w1: best![3], maybe: [] }
  }

  /** The k best places in the whole Quran (only in surah `only`, or in all but surah `skip`, when given), best first,
   * without overlaps. */
  candidates(q: Uint8Array, k = 5, { only, skip, within }: Scope = {}): Place[] {
    const Q = new Query(q)
    const { stream } = this.s
    const spans = this.s.spans
      .filter((_, i) => (only === undefined || i + 1 === only) && i + 1 !== skip)
      .map(([lo, hi]): Loc => (within ? [Math.max(lo, within[0]), Math.min(hi, within[1])] : [lo, hi]))
      .filter(([lo, hi]) => lo < hi)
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
      const p = this.words(q, a, b, within)
      if (!out.some((o) => p.w0 <= o.w1 && o.w0 <= p.w1)) out.push(p)
    }
    return out.sort((x, y) => y.score - x.score).slice(0, k)
  }

  /** Place of q read on from sound [pos], where the reciter was (or from a word or two before it: said again after a
   * breath): q lined up with the words from there, as far on as it goes. A phrase that reads on fits it whatever
   * other places share its words, so the marker can follow while follow is unsure or hears too little in its last
   * seconds. Only within sounds [within) when given (a lesson's ayahs). Null at the end of the Quran (or of within). */
  readOn(q: Uint8Array, pos: number, within?: Loc): Place | null {
    const { stream, tokWord, wordStart, wordLen } = this.s
    const [lo, hi] = within ?? [0, stream.length]
    if (!q.length || pos >= hi) return null
    const w = tokWord[pos]
    let best: [number, number, number] | null = null // edit distance, first sound, last sound
    for (let back = 0; back <= 2 && w - back >= 0 && wordStart[w - back] >= lo; back++) {
      const start = wordStart[w - back]
      const [d, used] = prefix(q, stream.subarray(start, Math.min(hi, start + 2 * q.length + 12)))
      if (best === null || d < best[0]) best = [d, start, start + Math.max(used, 1) - 1] // going back must fit better
    }
    if (best === null) return null
    const [d, start, end] = best
    const w0 = tokWord[start]
    let w1 = tokWord[end]
    if (w1 > w0 && 2 * (end - wordStart[w1] + 1) < wordLen[w1]) w1-- // less than half of the last word heard yet
    return { score: round3(1 - d / q.length), w0, w1, maybe: [] }
  }

  /** Place of q when the reciter was last at sound `pos`: reading on wins unless going back fits clearly better (a
   * repeat), because nearby ayahs share phrases. Among places that fit exactly as well, the nearest to `pos`. When
   * other places fit as well or nearly, `maybe` lists them (the last word at each, nearest first). Only within sounds
   * [within) when given (a lesson's ayahs: the reciter's place is inside them). */
  follow(q: Uint8Array, pos: number, within?: Loc): Place {
    const Q = new Query(q)
    const [a, b] = within ?? [0, this.s.stream.length]
    const lo = Math.max(a, pos - BACK)
    const hi = Math.min(b, pos + FWD + 3 * q.length)
    const full = this.hw(Q, lo, hi)
    const fs = Math.max(lo, pos - 2)
    const fwd = fs < hi - Math.floor(q.length / 2) ? this.hw(Q, fs, hi) : full
    // Same end but a better start: the reciter went back a word or two after the pause.
    const back = full[1][0][1] === fwd[1][0][1] && full[0] < fwd[0]
    // Going back only when it fits clearly better: by more than a tenth of the sounds. Reading on also wins when it
    // fits worse by up to BACK_BY sounds that are the phrase's first ones, said as after a stop (أَلَا where the
    // index reads on وَلَا, which is how the ayah before begins): without them it fits as well. A sound or two wrong
    // further in (غَاسِقٍ said again after وَمِن شَرِّ, where reading on is حَاسِدٍ) is a repeat.
    let on = fwd[0] <= full[0] + 0.1 * q.length
    if (!on && fwd[0] <= full[0] + BACK_BY) // (under six sounds: too few to tell a repeat, reading on)
      on = q.length < 2 * LEAD + 2 || this.hw(new Query(q.subarray(LEAD)), fs, hi)[0] <= full[0] + 0.1 * q.length
    let [d, locs] = on && !back ? fwd : full
    if (d === full[0]) locs = full[1]
    const near = (loc: Loc): Loc => [Math.max(loc[0] - pos, pos - 1 - loc[1], 0), loc[0] < pos ? 1 : 0] // reading on first
    let best = locs[0]
    for (const loc of locs) if (before(near(loc), near(best)) < 0) best = loc
    const alike = [...locs, ...(d > full[0] ? full[1].slice(0, 1) : [])] // a place back fits a bit better: not sure
    const order = alike.map((loc, i) => [near(loc), i, loc] as const).sort((x, y) => before(x[0], y[0]) || x[1] - y[1])
    const ends = [...new Set(order.map(([, , loc]) => this.s.tokWord[loc[1]]))]
    const place = this.words(q, best[0], best[1], within)
    place.maybe = ends.length > 1 ? ends.slice(0, 3) : []
    return place
  }

  /** Edit distance of q against the best stretch of sounds [lo, hi) of the stream. */
  distance(q: Uint8Array, lo: number, hi: number): number {
    return this.hw(new Query(q), lo, hi)[0]
  }

  /** The last sounds of q judged on their own against sounds [lo, hi) of the stream: for each place there (and before
   * its first sound), how well they fit the text ending at it: sounds matched minus sounds wrong (heard or of the
   * text), over as many of q's last sounds as fit best (0: none). hi - lo + 1 numbers. Where the reciter is now shows
   * in what they said last, whatever came before it in the phrase (words said again, the start of an ayah that begins
   * like another one). */
  ends(q: Uint8Array, lo: number, hi: number): Int32Array {
    const t = this.s.stream.subarray(lo, hi)
    const row = new Int32Array(t.length + 1)
    for (let i = 0; i < q.length; i++) {
      const c = q[i]
      let diag = 0
      for (let j = 1; j < row.length; j++) {
        const up = row[j]
        let best = diag + (c === t[j - 1] ? 1 : -1)
        if (up - 1 > best) best = up - 1
        if (row[j - 1] - 1 > best) best = row[j - 1] - 1
        row[j] = best > 0 ? best : 0
        diag = up
      }
    }
    return row
  }

  /** How far q fits words w0..w1 from their start: [sounds of q, sounds of the words] where the fit is at its best
   * (sounds matched minus sounds wrong; the furthest such point). What q says after it is not these words. */
  fitsUntil(q: Uint8Array, w0: number, w1: number): [number, number] {
    const { stream, wordStart, wordLen } = this.s
    const t = stream.subarray(wordStart[w0], wordStart[w1] + wordLen[w1])
    const row = new Int32Array(t.length + 1)
    for (let j = 0; j < row.length; j++) row[j] = -j
    let best = 0
    let bi = 0
    let bj = 0
    for (let i = 1; i <= q.length; i++) {
      const c = q[i - 1]
      let diag = row[0]
      row[0] = -i
      for (let j = 1; j < row.length; j++) {
        const up = row[j]
        let v = diag + (c === t[j - 1] ? 1 : -1)
        if (up - 1 > v) v = up - 1
        if (row[j - 1] - 1 > v) v = row[j - 1] - 1
        row[j] = v
        diag = up
        if (v >= best) {
          best = v
          bi = i
          bj = j
        }
      }
    }
    return [bi, bj]
  }

  /** The words of w0..w1 that q leaves out, in runs of at least SKIP_SOUNDS sounds: words skipped. A word is left out
   * when taking it out of the words lets q fit them better by (nearly) all its sounds: the best alignment needs at most
   * one in eight of them (whichever of several equally good paths edlib takes, as when two words end alike: إِنَّهُمْ
   * هُمُ). A run is checked whole the same way, its ends that do not hold left out of it. (On the model's predictions
   * of 3,631 reviewed clips: no word wrongly skipped; one word taken out of a phrase found 59% of the time, the others
   * mixed up with the words around it.) */
  skipped(q: Uint8Array, w0: number, w1: number): number[] {
    const { wordStart, wordLen, stream } = this.s
    const base = wordStart[w0]
    const t = stream.subarray(base, wordStart[w1] + wordLen[w1])
    const d = fit(q, t)[0]
    // twice the sounds of words a..b the best alignment needs
    const needed2 = (a: number, b: number) => {
      const x = wordStart[a] - base
      const y = wordStart[b] + wordLen[b] - base
      const u = new Uint8Array(t.length - (y - x))
      u.set(t.subarray(0, x))
      u.set(t.subarray(y), x)
      return fit(q, u)[0] + (y - x) - d
    }
    const need = new Map<number, number>() // each word's own, for the runs
    const out: number[] = []
    let run: number[] = []
    const done = () => {
      // a run checked whole: while it does not hold, the end the alignment needs more goes (the last on a tie)
      while (run.length) {
        let n = 0
        for (const w of run) n += wordLen[w]
        if (n < SKIP_SOUNDS) break
        if (needed2(run[0], run[run.length - 1]) <= 2 * (n >> 3)) {
          out.push(...run)
          break
        }
        if (need.get(run[0])! > need.get(run[run.length - 1])!) run.shift()
        else run.pop()
      }
      run = []
    }
    for (let w = w0; w <= w1; w++) {
      if (wordLen[w] > 0) {
        const nd = needed2(w, w)
        need.set(w, nd)
        if (nd <= 2 * (wordLen[w] >> 3)) {
          run.push(w)
          continue
        }
      }
      done()
    }
    done()
    return out
  }

  /** Is the best candidate a clear answer: a long enough piece and a good fit with nothing close, or a long piece heard
   * sound for sound where every other place differs? */
  clear(cands: Place[], n: number): boolean {
    if (!cands.length || n < 10 || cands[0].score < 0.7) return false
    return cands.length === 1 || cands[0].score - cands[1].score >= 0.08 || (cands[0].score === 1 && cands[1].score < 1 && n >= 15)
  }
}
