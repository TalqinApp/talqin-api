// The marker as a reader sees it, on recorded recitations: the tracker (src/tracker.ts, as the phone runs it) fed the
// sounds the model heard (test/record_hearing.ts), and its messages fed to the marker (src/steady.ts) and to the words
// shown, as the app does (talqin-mobile's recitation.dart). Scored against the reviewed timings of every clip:
//   right   the marker on a word said in the last 3 s (give or take one), share of the time
//   behind  seconds the marker was more than 6 words behind the reciter; frozen: the longest such stretch
//   backs   times the marker went back more than 2 words where the reciter did not
//   find    from a place not given (auto) or a wrong one (wrong: An-Nas), seconds until the marker is right for 3 s
//   switch  a reciter who changes surah: seconds until another surah is offered, and until the marker is there
//   offers  another surah offered where the reciter did not change (false)
//   green   words shown as recited that were left out (skip recordings); skipped: words reported skipped, right/false
// Run from packages/tracker/:  npm run test:marker -- <bundle dir> [only these recordings...]  (VERBOSE=1: every
//   wrong jump back)
import { readFileSync } from 'fs'
import { join } from 'path'
import { Locator } from '../src/locate'
import { Sounds } from '../src/sounds'
import { Steady, markerOn, type Marker, type MarkerMessage } from '../src/steady'
import { ALONE, Tracker, type Out } from '../src/tracker'

const [bundle, ...only] = process.argv.slice(2)
const VERBOSE = !!process.env.VERBOSE
const sounds = new Sounds(JSON.parse(readFileSync(join(bundle, 'sounds.json'), 'utf8')))
const words = JSON.parse(readFileSync(join(bundle, 'words.json'), 'utf8')) as { sura: number[]; ayah: number[] }
const tracker = new Tracker(sounds, new Locator(sounds), Uint8Array.from(words.sura), Uint16Array.from(words.ayah))
interface Truth { start: number; end: number; t0: number; t1: number }
const recordings = (JSON.parse(readFileSync(join(bundle, 'recordings.json'), 'utf8')) as
  { name: string; seconds: number; first: number; truth: Truth[]; note?: string }[]).filter((r) => !only.length || only.includes(r.name))
const nas = words.sura.findIndex((s, i) => s === 114 && words.ayah[i] === 1)

type Any = Out & { said?: [number, number] | null; skipped?: number[]; elsewhere?: { w0: number; w1: number; sura: number } }
const fmt = (x: number) => (Number.isFinite(x) ? x.toFixed(1) : 'never')
const sum: Record<string, number[]> = {}
const add = (k: string, v: number) => (sum[k] ??= []).push(v)

for (const r of recordings) {
  const rec = JSON.parse(readFileSync(join(bundle, 'tokens', `${r.name}.json`), 'utf8')) as
    { steps: { tokens: [number, number][]; heardS: number }[]; flush: { tokens: [number, number][]; heardS: number } }
  const buf = readFileSync(join(bundle, `${r.name}.f32`))
  const audio = new Float32Array(buf.buffer, buf.byteOffset, buf.byteLength / 4)
  const T = r.truth
  const trueWord = (t: number): number | null => {
    for (const c of T) if (c.start <= t && t <= c.end) return Math.round(c.t0 + ((c.t1 - c.t0) * (t - c.start)) / Math.max(c.end - c.start, 0.1))
    return null
  }
  const saidIn = (a: number, b: number) => T.filter((c) => c.end >= a && c.start <= b)
  const switchAt = r.note?.match(/at ([\d.]+) s/) ? Number(r.note.match(/at ([\d.]+) s/)![1]) : null
  const leftOut = new Set<number>()
  if (r.note?.startsWith('left out'))
    for (const m of r.note.matchAll(/\((\d+), (\d+)\)/g)) for (let w = Number(m[1]); w <= Number(m[2]); w++) leftOut.add(w)
  // said again: [first word, last word] of the phrases said twice
  const again = r.note?.startsWith('said again') ? [...r.note.matchAll(/\((\d+), (\d+)\)/g)].map((m) => [Number(m[1]), Number(m[2])]) : []
  const recited = new Set<number>()
  for (const c of T) for (let w = c.t0; w <= c.t1; w++) recited.add(w)
  const modes: [string, number | null][] = [['given', r.first], ['auto', null], ['wrong', nas]]
  for (const [how, start] of modes) {
    if (how !== 'given' && (r.name.startsWith('skip_') || switchAt !== null)) continue
    tracker.start(start, ALONE)
    const steady = new Steady()
    let marker: Marker = { current: start !== null ? start - 1 : null, next: null, before: true }
    const said = new Set<number>()
    const verdict = new Map<number, 'ok' | 'missing'>()
    const skippedRep = new Set<number>()
    const offers: { t: number; sura: number; right: boolean }[] = []
    let offered: { w0: number; w1: number; sura: number } | null = null
    let goAt: { t: number; w: number; said: [number, number] } | null = null
    const line: { t: number; w: number | null }[] = []
    const greenAt = new Map<number, number>() // when each word was first shown recited
    const liveSkipped = new Set<number>() // words the live words said left out (while the phrase went on)
    const shots: { t: number; green: Set<number> }[] = [] // the words shown recited, every half second
    const handle = (outs: Any[], t: number) => {
      for (const o of outs) {
        if (o.type === 'place') continue
        if (o.type === 'piece' && o.w0 !== undefined && o.w1 !== undefined && o.words) {
          for (const w of o.skipped ?? []) {
            skippedRep.add(w)
            if (!verdict.has(w)) verdict.set(w, 'missing')
            said.delete(w)
          }
          for (const v of o.words) verdict.set(v.w, 'ok')
        }
        const [to, heard] = steady.take(o as MarkerMessage, marker)
        marker = to
        const skip = new Set(o.type === 'interim' ? o.skipped ?? [] : [])
        for (const w of skip) liveSkipped.add(w)
        for (const [a, b] of heard) for (let w = a; w <= b; w++) if (!skip.has(w)) said.add(w)
        const e = o.elsewhere
        if (e && !offered) {
          offered = e
          const truth = trueWord(t) ?? trueWord(t - 2)
          const right = truth !== null && words.sura[truth] === e.sura
          offers.push({ t, sura: e.sura, right })
          if (right) goAt = { t: t + 1, w: e.w1 + 1, said: [e.w0, e.w1] } // the reader goes there a second later
          else offered = null // ...or stays (the offer is wrong)
        }
      }
    }
    rec.steps.forEach((s, k) => {
      const pcm = audio.slice(k * 1600, k * 1600 + 1600)
      handle(tracker.update(pcm, s.tokens.map(([code, t]) => ({ code, t })), s.heardS) as Any[], s.heardS)
      if (goAt && s.heardS >= goAt.t) {
        for (let w = goAt.said[0]; w <= goAt.said[1]; w++) said.add(w)
        tracker.at(goAt.w)
        steady.reset()
        marker = { current: goAt.w - 1, next: null, before: true }
        goAt = null
        offered = null
      }
      line.push({ t: s.heardS, w: markerOn(marker) })
      const shown = new Set<number>([...said, ...[...verdict].filter(([, v]) => v === 'ok').map(([w]) => w)])
      for (const w of shown) if (!greenAt.has(w)) greenAt.set(w, s.heardS)
      if (k % 5 === 0) shots.push({ t: s.heardS, green: shown })
    })
    handle(tracker.update(new Float32Array(0), rec.flush.tokens.map(([code, t]) => ({ code, t })), rec.flush.heardS) as Any[], rec.flush.heardS)
    handle(tracker.stop() as Any[], rec.flush.heardS)

    // scores
    const isRight = (p: { t: number; w: number | null }) =>
      p.w !== null && saidIn(p.t - 3, p.t).some((c) => c.t0 - 1 <= p.w! && p.w! <= c.t1 + 1)
    const scored = line.filter((p) => p.t > T[0].start + 1 && saidIn(p.t - 3, p.t).length)
    const right = scored.filter(isRight).length / Math.max(1, scored.length)
    let behind = 0, run = 0, frozen = 0, frozenAt = 0, backs = 0, lastTruth: number | null = null
    let prev: number | null = null
    for (const p of line) {
      const tw = trueWord(p.t)
      if (tw !== null) lastTruth = tw
      if (tw !== null && p.w !== null) {
        if (tw - p.w > 6) {
          behind += 0.1
          run += 0.1
          if (run > frozen) (frozen = run), (frozenAt = p.t)
        } else run = 0
      } else if (run > 0) run += 0.1
      if (prev !== null && p.w !== null && p.w < prev - 2 && lastTruth !== null && p.w < lastTruth - 6) {
        backs++
        if (VERBOSE) console.log(`   ${r.name} ${how}: back at ${p.t.toFixed(1)} s from ${prev} to ${p.w} (reciter at ${lastTruth})`)
      }
      if (p.w !== null) prev = p.w
    }
    // found: right for the next 3 s from here
    const rightFrom = (from: number, ok: (p: { t: number; w: number | null }) => boolean = isRight) => {
      for (let i = 0; i < line.length; i++) {
        if (line[i].t < from) continue
        const span = line.filter((p) => p.t >= line[i].t && p.t <= line[i].t + 3 && saidIn(p.t - 3, p.t).length)
        if (span.length >= 10 && span.every(ok)) return line[i].t - from
      }
      return Infinity
    }
    const out: string[] = [`right ${(100 * right).toFixed(1)}%`, `behind ${behind.toFixed(1)} s`, `frozen ${frozen.toFixed(1)} s${frozen > 2 ? ` (to ${frozenAt.toFixed(0)} s)` : ''}`, `backs ${backs}`]
    add(`${how} right`, 100 * right)
    add(`${how} behind`, behind)
    add(`${how} frozen`, frozen)
    add(`${how} backs`, backs)
    if (how !== 'given') {
      const f = rightFrom(T[0].start)
      out.push(`found after ${fmt(f)} s`)
      add(`${how} found`, f)
    }
    if (switchAt !== null) {
      const offer = offers.find((o) => o.t >= switchAt && o.right)
      const there = rightFrom(switchAt, (p) => isRight(p) && p.w !== null && words.sura[p.w] === 2)
      out.push(`switch: offered after ${fmt(offer ? offer.t - switchAt : Infinity)} s, marker there after ${fmt(there)} s`)
      add('switch offered', offer ? offer.t - switchAt : Infinity)
      add('switch there', there)
    }
    const falseOffers = offers.filter((o) => !o.right).length
    out.push(`false offers ${falseOffers}`)
    add(`${how} false offers`, falseOffers)
    const green = (w: number) => verdict.get(w) === 'ok' || said.has(w)
    if (leftOut.size) {
      const wrongGreen = [...leftOut].filter(green).length
      const rightSkip = [...skippedRep].filter((w) => leftOut.has(w)).length
      out.push(`left out ${leftOut.size} words: shown recited ${wrongGreen}, reported skipped ${rightSkip}`)
      add(`${r.name.slice(0, 12)} shown recited`, wrongGreen)
      add(`${r.name.slice(0, 12)} reported skipped`, rightSkip)
    }
    // holes: a word recited a while ago left white between words shown recited (seconds, over every such word)
    let holes = 0
    const holeAt: string[] = []
    for (const { t, green } of shots)
      for (const c of T)
        if (c.end + 1.5 <= t && c.end + 30 >= t)
          for (let w = c.t0 + 1; w < c.t1; w++)
            if (!green.has(w) && green.has(w - 1) && green.has(w + 1) && !leftOut.has(w)) {
              holes += 0.5
              if (holeAt.length < 6 && !holeAt.some((x) => x.startsWith(`${w} `))) holeAt.push(`${w} at ${t.toFixed(0)} s`)
            }
    // while reciting: a word said 2 words ago or more, white between words shown recited (until the pause fixes it)
    let liveHoles = 0
    let fromSkipped = 0
    const liveAt: string[] = []
    for (const { t, green } of shots) {
      const tw = trueWord(t)
      if (tw === null) continue
      const c = T.find((x) => x.start <= t && t <= x.end)!
      for (let w = c.t0 + 1; w <= tw - 2; w++)
        if (!green.has(w) && green.has(w - 1) && green.has(w + 1)) {
          liveHoles += 0.5
          if (liveSkipped.has(w)) fromSkipped += 0.5
          if (liveAt.length < 6 && !liveAt.some((x) => x.startsWith(`${w} `))) liveAt.push(`${w} at ${t.toFixed(0)} s`)
        }
    }
    out.push(`white while reciting ${liveHoles.toFixed(1)} s (skipped live ${fromSkipped.toFixed(1)} s)${VERBOSE && liveAt.length ? ` (${liveAt.join(', ')})` : ''}`)
    add(`${how} white while reciting`, liveHoles)
    add(`${how} white, skipped live`, fromSkipped)
    // late: words shown recited more than 2 s after their phrase ended (the first time it was said)
    const firstEnd = new Map<number, number>()
    for (const c of T) for (let w = c.t0; w <= c.t1; w++) if (!firstEnd.has(w)) firstEnd.set(w, c.end)
    const late = [...firstEnd].filter(([w, end]) => !leftOut.has(w) && (greenAt.get(w) ?? Infinity) > end + 2 && end + 2 < rec.flush.heardS).length
    out.push(`holes ${holes.toFixed(1)} s${VERBOSE && holeAt.length ? ` (${holeAt.join(', ')})` : ''}, late ${late}`)
    add(`${how} holes`, holes)
    add(`${how} late`, late)
    // said again: how soon the marker goes back with the reciter (from the second time's start)
    for (const [a, b] of again) {
      const twice = T.filter((c) => c.t0 === a && c.t1 === b)
      if (twice.length < 2) continue
      const c = twice[1]
      // back in the phrase's first half (the marker was at its end, from the first time)
      const half = a + Math.max(1, Math.floor((b - a) / 2))
      const back = line.find((p) => p.t >= c.start && p.t <= c.end + 1 && p.w !== null && p.w >= a - 1 && p.w <= half)
      add('repeat followed after', back ? back.t - c.start : Infinity)
      if (VERBOSE) console.log(`   ${r.name} ${how}: said again ${a}-${b} at ${c.start.toFixed(1)} s: ${back ? `followed after ${(back.t - c.start).toFixed(1)} s` : 'not followed'}`)
    }
    const falseSkip = [...skippedRep].filter((w) => recited.has(w)).length
    out.push(`skipped (false) ${falseSkip}`)
    add(`${how} false skipped`, falseSkip)
    console.log(`${r.name} ${how}: ${out.join(', ')}`)
  }
}
console.log('---')
for (const [k, v] of Object.entries(sum)) {
  const fin = v.filter(Number.isFinite)
  const mean = fin.reduce((a, b) => a + b, 0) / Math.max(1, fin.length)
  console.log(`${k.padEnd(28)} mean ${mean.toFixed(2)}${fin.length < v.length ? ` (${v.length - fin.length} never)` : ''}  total ${fin.reduce((a, b) => a + b, 0).toFixed(1)}`)
}
