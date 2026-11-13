// The three edlib alignments that talqin/locate.py uses, written to give exactly edlib's answers (edlib 1.3.9,
// checked against Python's edlib on random and real cases by test/edlib_parity.ts):
//   hw:     where a query fits best inside a stretch of text ("HW" mode, task "locations"): the edit distance and
//           every best place, as (start, end) with the end inclusive, in edlib's order;
//   fit:    how a query lines up with a whole text ("NW" mode, task "path"): the edit distance and the number of
//           sounds matched exactly on edlib's path;
//   prefix: how a query lines up with the start of a text ("SHW" mode, task "locations"): the edit distance and how
//           far into the text its last best place ends.
// Sounds are small integers (one per sound of the model's alphabet).

const BLOCK = 32 // bits per block (edlib uses 64; the scores, and so the places, do not depend on it)

/** A query prepared once for many searches: its match bits per sound and block (Myers' "Peq"). */
export class Query {
  readonly m: number
  readonly blocks: number
  readonly peq: Int32Array // [sound * blocks + block]
  readonly lastBit: number // bit of the query's last sound in the last block

  constructor(readonly q: Uint8Array, readonly alphabet = 256) {
    const m = (this.m = q.length)
    const nb = (this.blocks = Math.max(1, Math.ceil(m / BLOCK)))
    this.lastBit = (m - 1) % BLOCK
    const peq = (this.peq = new Int32Array(alphabet * nb))
    // Rows past the query's end match every sound, as edlib pads the query (they never change rows above them).
    for (let b = 0; b < nb; b++) {
      let pad = 0
      for (let r = 0; r < BLOCK; r++) if (b * BLOCK + r >= m) pad |= 1 << r
      for (let s = 0; s < alphabet; s++) peq[s * nb + b] = pad
    }
    for (let i = 0; i < m; i++) peq[q[i] * nb + ((i / BLOCK) | 0)] |= 1 << i % BLOCK
  }
}

/** Edit distance of q anywhere in text[lo, hi), and the end (inclusive, absolute) of every place with it, in
 * order. As edlib: lo - 1 stands for "before the text" and is listed only when nothing fits better than leaving
 * the whole query out (and the query does not fill whole blocks of 64). */
export function hwEnds(Q: Query, text: Uint8Array, lo: number, hi: number): [number, number[]] {
  const { m, blocks: nb, peq, lastBit } = Q
  if (m === 0 || hi <= lo) return [m, [lo - 1]] // edlib's answer when one of them is empty
  const Pv = new Int32Array(nb).fill(-1)
  const Mv = new Int32Array(nb)
  let last = m // score of the query's last row, column -1: every sound inserted
  let best = m % 64 !== 0 ? m : Infinity
  let ends: number[] = m % 64 !== 0 ? [lo - 1] : []
  for (let j = lo; j < hi; j++) {
    const base = text[j] * nb
    let hin = 0 // HW: the row above the query is all zeros (a place may start anywhere)
    for (let b = 0; b < nb; b++) {
      const eq0 = peq[base + b]
      const pv = Pv[b]
      const mv = Mv[b]
      const hneg = hin < 0 ? 1 : 0
      const xv = eq0 | mv
      const eq = eq0 | hneg
      const xh = ((((eq & pv) + pv) | 0) ^ pv) | eq
      let ph = mv | ~(xh | pv)
      let mh = pv & xh
      if (b === nb - 1) last += ((ph >>> lastBit) & 1) - ((mh >>> lastBit) & 1)
      const hout = (ph >>> 31) - (mh >>> 31)
      ph = (ph << 1) | (hin > 0 ? 1 : 0)
      mh = (mh << 1) | hneg
      Pv[b] = mh | ~(xv | ph)
      Mv[b] = ph & xv
      hin = hout
    }
    if (last < best) {
      best = last
      ends = [j]
    } else if (last === best) ends.push(j)
  }
  return [best, ends]
}

/** Start (absolute) of the best place of q ending at `end` within text[lo, ...]: as edlib, the earliest start among
 * the equally good ones ("the alignment will not start with insertions if it can start with mismatches"). */
export function startOf(q: Uint8Array, text: Uint8Array, lo: number, end: number, dist: number): number {
  if (end < lo) return lo // edlib's convention for a place before the text
  const m = q.length
  let prev = new Int32Array(m + 1)
  let cur = new Int32Array(m + 1)
  for (let i = 0; i <= m; i++) prev[i] = i
  let best = Infinity
  let at = 0
  // The query backwards against the text backwards from `end`: the text's first sound is fixed, its end free.
  for (let j = 0; j <= end - lo; j++) {
    const s = text[end - j]
    cur[0] = j + 1
    let low = cur[0]
    for (let i = 1; i <= m; i++) {
      const diag = prev[i - 1] + (q[m - i] === s ? 0 : 1)
      const up = cur[i - 1] + 1
      const left = prev[i] + 1
      const v = diag < up ? (diag < left ? diag : left) : up < left ? up : left
      cur[i] = v
      if (v < low) low = v
    }
    if (cur[m] < best) {
      best = cur[m]
      at = j
    } else if (cur[m] === best) at = j // the last of the equally good ones
    if (low > dist) break // every later column is worse still
    const t = prev
    prev = cur
    cur = t
  }
  return end - at
}

/** hw with the places as (start, end); only the first `withStarts` places get their start computed (the others
 * get NaN), since finding a start costs a small alignment each. */
export function hw(Q: Query, text: Uint8Array, lo: number, hi: number, withStarts = Infinity): [number, [number, number][]] {
  if (Q.m === 0 || hi <= lo) return [Q.m, [[NaN, lo - 1]]] // edlib gives no start then (None in Python)
  const [d, ends] = hwEnds(Q, text, lo, hi)
  return [d, ends.map((e, k) => [k < withStarts ? startOf(Q.q, text, lo, e, d) : NaN, e])]
}

/** (edit distance, sounds matched exactly - edit distance) of q against all of t, on edlib's path: from the end,
 * edlib steps up (a sound of q not in t) when it can, else left (a sound of t not in q), else diagonally. */
export function fit(q: Uint8Array, t: Uint8Array): [number, number] {
  const m = q.length
  const n = t.length
  if (m === 0 || n === 0) return [Math.max(m, n), -Math.max(m, n)]
  const w = n + 1
  const D = new Int32Array((m + 1) * w)
  for (let j = 0; j <= n; j++) D[j] = j
  for (let i = 1; i <= m; i++) {
    const row = i * w
    const qi = q[i - 1]
    D[row] = i
    for (let j = 1; j <= n; j++) {
      const diag = D[row - w + j - 1] + (qi === t[j - 1] ? 0 : 1)
      const up = D[row - w + j] + 1
      const left = D[row + j - 1] + 1
      D[row + j] = diag < up ? (diag < left ? diag : left) : up < left ? up : left
    }
  }
  const dist = D[m * w + n]
  let i = m
  let j = n
  let same = 0
  while (i > 0 && j > 0) {
    const here = D[i * w + j]
    if (D[(i - 1) * w + j] + 1 === here) i--
    else if (D[i * w + j - 1] + 1 === here) j--
    else {
      if (D[(i - 1) * w + j - 1] === here) same++
      i--
      j--
    }
  }
  return [dist, same - dist]
}

/** edlib's "SHW" (prefix): q against the start of t, t's end free. The edit distance, and how many sounds of t the
 * best alignment uses (the most, when several are as good: the reciter is taken as far on as what was heard allows). */
export function prefix(q: Uint8Array, t: Uint8Array): [number, number] {
  const m = q.length
  const n = t.length
  let prev = new Int32Array(n + 1)
  let cur = new Int32Array(n + 1)
  for (let j = 0; j <= n; j++) prev[j] = j
  for (let i = 1; i <= m; i++) {
    const qi = q[i - 1]
    cur[0] = i
    for (let j = 1; j <= n; j++) {
      const diag = prev[j - 1] + (qi === t[j - 1] ? 0 : 1)
      const up = prev[j] + 1
      const left = cur[j - 1] + 1
      cur[j] = diag < up ? (diag < left ? diag : left) : up < left ? up : left
    }
    const swap = prev
    prev = cur
    cur = swap
  }
  let d = prev[0]
  let used = 0
  for (let j = 1; j <= n; j++) {
    if (prev[j] <= d) {
      d = prev[j]
      used = j
    }
  }
  return [d, used]
}
