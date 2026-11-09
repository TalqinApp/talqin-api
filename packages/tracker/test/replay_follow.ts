// The device's search on recorded hearing, clip after clip in recitation order: the same three checks as
// scripts/asr/test_following.py in the training repo (follow, live marker, find an ayah), so the two can be compared
// clip by clip (scripts/asr/test_following_device.py there runs both).
// Run from packages/tracker/:  npm run test:follow -- sounds.json clips.jsonl results.jsonl
//   sounds.json: what /v1/riwayat/{id}/sounds sends; clips.jsonl: {id, reciter, sura, start, t0, t1, pred} per clip, t0/t1 the
//   true first and last word (null when the clip's words are not in the index), pred the sounds heard.
import { readFileSync, writeFileSync } from 'fs'
import { Locator, type Place, type Scope } from '../src/locate'
import { Sounds } from '../src/sounds'

const TAIL = 20 // sounds the marker check hears: about 2 s of recitation
const [soundsPath, clipsPath, outPath] = process.argv.slice(2)
const sounds = new Sounds(JSON.parse(readFileSync(soundsPath, 'utf8')))
const loc = new Locator(sounds)

interface Clip { id: string; reciter: string; sura: number; start: number; t0: number | null; t1: number | null; pred: string }
const clips: Clip[] = readFileSync(clipsPath, 'utf8').split('\n').filter(Boolean).map((l) => JSON.parse(l))

const concat = (parts: Uint8Array[]) => {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0))
  let at = 0
  for (const p of parts) {
    out.set(p, at)
    at += p.length
  }
  return out
}

/** As session.find: a clear place from the whole Quran (or in the scope's surahs), else with the previous unplaced
 * pieces before it. */
function find(q: Uint8Array, recent: Uint8Array[] = [], scope: Scope = {}): Place | null {
  const cands = loc.candidates(q, 5, scope)
  if (loc.clear(cands, q.length)) return cands[0]
  if (recent.length) {
    const ctx = concat([...recent, q])
    const wide = loc.candidates(ctx, 5, scope)
    if (loc.clear(wide, ctx.length)) return loc.follow(q, sounds.wordStart[wide[0].w0])
  }
  return null
}

/** The surah word w is in (its sounds are in that surah's stretch of the stream). */
const suraOf = (w: number) => sounds.spans.findIndex(([lo, hi]) => lo <= sounds.wordStart[w] && sounds.wordStart[w] < hi) + 1
const hasAyah = (p: Place) => {
  for (let w = p.w0; w <= p.w1; w++) if (!sounds.isBasmala[w]) return true
  return false
}

const groups = new Map<string, Clip[]>()
for (const c of clips) {
  const key = `${c.reciter}/${c.sura}`
  groups.set(key, [...(groups.get(key) ?? []), c])
}
const n: Record<string, number> = {}
const add = (k: string, v: number | boolean = 1) => (n[k] = (n[k] ?? 0) + Number(v))
const results: object[] = []
const t = performance.now()
for (const group of groups.values()) {
  group.sort((a, b) => a.start - b.start)
  let pos: number | null = null
  let recent: Uint8Array[] = []
  let home: number | null = null
  let settled = false
  for (const c of group) {
    if (c.t0 == null || c.t1 == null) {
      add('no_ref')
      continue
    }
    const pred = c.pred.split(' ').filter(Boolean)
    const q = sounds.encode(pred)
    if (q.length < 4) {
      add('too_short')
      continue
    }
    add('clips')
    const out: Record<string, unknown> = { id: c.id }
    // find: this clip alone, place unknown
    const f = find(q)
    out.find = f && [f.w0, f.w1]
    add('find_clear', f !== null)
    add('find_right', f !== null && Math.abs(f.w1 - c.t1) <= 1 && Math.abs(f.w0 - c.t0) <= 1)
    // marker: the last sounds only, followed from where the reciter was
    if (pos !== null) {
      const tail = sounds.encode(pred.slice(-TAIL))
      const m = tail.length >= 4 ? loc.follow(tail, pos) : null
      out.marker = m && m.w1
      add('marker_tried')
      add('marker_right', m !== null && Math.abs(m.w1 - c.t1) <= 1)
    }
    // follow: the whole clip from where the last one ended; unknown or lost: the rest of the surah being recited,
    // then the rest of the Quran (a place in another surah is offered, not taken, once one was placed)
    let place: Place | null = pos !== null ? loc.follow(q, pos) : null
    if (place === null || place.score < 0.6) {
      let found = home !== null ? find(q, recent, { only: home }) : null
      if (found !== null && !hasAyah(found)) found = null // a basmala: tells nothing about the place
      if (found === null) found = find(q, recent, home !== null ? { skip: home } : {})
      if (found !== null && settled && suraOf(found.w0) !== home) {
        if (q.length >= 20 && found.w1 - found.w0 + 1 >= 3) {
          out.elsewhere = [found.w0, found.w1] // another surah: offered (a phrase long enough), not taken
          add('follow_elsewhere')
        }
        place = null
      } else if (found !== null) place = found
      else if (place !== null && (place.score < 0.45 || q.length < 12)) place = null
    }
    out.place = place && [place.w0, place.w1]
    if (place !== null) {
      const skipped = loc.skipped(q, place.w0, place.w1) // words of the phrase left out
      if (skipped.length) out.skipped = skipped
    }
    results.push(out)
    if (place === null) {
      recent = [...recent, q].slice(-2)
      add('follow_unplaced')
      continue
    }
    recent = []
    add('follow_end_right', Math.abs(place.w1 - c.t1) <= 1)
    add('follow_exact', place.w0 === c.t0 && place.w1 === c.t1)
    pos = sounds.after(place.w1)
    home = suraOf(place.w1)
    settled = true
  }
}
const c = Math.max(n.clips ?? 0, 1)
const pct = (k: string, of = c) => `${((100 * (n[k] ?? 0)) / of).toFixed(2)}%`
console.log(`${n.clips} clips in ${((performance.now() - t) / 1000).toFixed(0)} s: follow end right ${pct('follow_end_right')}, ` +
  `exact ${pct('follow_exact')}, unplaced ${pct('follow_unplaced')} (offered in another surah ${pct('follow_elsewhere')}) | marker ${pct('marker_right', Math.max(n.marker_tried ?? 0, 1))} | ` +
  `find right ${pct('find_right')}, not sure ${((100 * (c - (n.find_clear ?? 0))) / c).toFixed(2)}%, ` +
  `wrong ${((100 * ((n.find_clear ?? 0) - (n.find_right ?? 0))) / c).toFixed(2)}%`)
writeFileSync(outPath, results.map((r) => JSON.stringify(r)).join('\n') + '\n')
