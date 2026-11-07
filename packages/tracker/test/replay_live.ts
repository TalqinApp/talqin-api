// The device's live tracking on whole recordings, as a phone would run it: the real WebAssembly model of the page
// (sherpa-onnx, loaded under Node) hears 0.1 s pieces of audio as they would come from the microphone, and the
// tracker (src/tracker.ts) moves the marker, finds the ayah and places the phrases. Scored against the true
// words of every clip (from the reviewed clip timings).
// Run from packages/tracker/:  npm run test:live -- <sherpa-onnx runtime dir> <model dir> <bundle dir> [auto]
//   (the runtime: talqin-mobile's web/ear/sherpa-onnx; the model: a streaming model folder, as ./run.sh --stream takes)
//   bundle: sounds.json (/v1/riwayat/{id}/sounds), words.json ({sura, ayah} of every word), recordings.json
//   ([{name, seconds, first, truth: [{start, end, t0, t1}]}]) and <name>.f32 (16 kHz float32 audio) for each.
//   auto: the place is not given (find it first), else the recitation starts at its first word, as picked on the page.
import { readFileSync } from 'fs'
import { createRequire } from 'module'
import { join } from 'path'
import vm from 'vm'
import { Hearing, recognizer, type Runtime } from '../src/hearing'
import { Locator } from '../src/locate'
import { Sounds } from '../src/sounds'
import { ALONE, Tracker, type Out } from '../src/tracker'

const [rtDir, modelDir, bundle, how] = process.argv.slice(2)
const auto = how === 'auto'

function loadRuntime(): Promise<Runtime> {
  const g = globalThis as Record<string, unknown>
  g.require = createRequire(import.meta.url)
  g.module = { exports: {} }
  g.__dirname = rtDir
  g.__filename = join(rtDir, 'sherpa-onnx-wasm-main-asr.js')
  return new Promise((resolve) => {
    g.Module = {
      locateFile: (p: string) => join(rtDir, p),
      print: () => undefined,
      printErr: () => undefined,
      onRuntimeInitialized: () => resolve({ Module: g.Module, createOnlineRecognizer: g.createOnlineRecognizer as Runtime['createOnlineRecognizer'] }),
    }
    vm.runInThisContext(readFileSync(join(rtDir, 'sherpa-onnx-asr.js'), 'utf8'))
    vm.runInThisContext(readFileSync(join(rtDir, 'sherpa-onnx-wasm-main-asr.js'), 'utf8'))
  })
}

interface Truth { start: number; end: number; t0: number; t1: number }
const median = (xs: number[]) => (xs.length ? [...xs].sort((a, b) => a - b)[xs.length >> 1] : NaN)
const share = (xs: boolean[]) => (xs.length ? `${((100 * xs.filter(Boolean).length) / xs.length).toFixed(1)}%` : '-')

const rt = await loadRuntime()
const M = rt.Module as { FS_createDataFile: (...a: unknown[]) => void }
M.FS_createDataFile('/', 'model.onnx', readFileSync(join(modelDir, 'model.int8.onnx')), true, true, true)
M.FS_createDataFile('/', 'tokens.txt', readFileSync(join(modelDir, 'tokens.txt')), true, true, true)
const sounds = new Sounds(JSON.parse(readFileSync(join(bundle, 'sounds.json'), 'utf8')))
const words = JSON.parse(readFileSync(join(bundle, 'words.json'), 'utf8')) as { sura: number[]; ayah: number[] }
const tracker = new Tracker(sounds, new Locator(sounds), Uint8Array.from(words.sura), Uint16Array.from(words.ayah))
const hearing = new Hearing(recognizer(rt, '/model.onnx', '/tokens.txt'), sounds)
const recordings = JSON.parse(readFileSync(join(bundle, 'recordings.json'), 'utf8')) as
  { name: string; seconds: number; first: number; truth: Truth[] }[]

const all = { jumps: [] as boolean[], right: [] as boolean[], behind: [] as number[], start: [] as number[], end: [] as number[], pieces: [] as boolean[], found: [] as number[] }
let audioS = 0
let busyS = 0
for (const r of recordings) {
  const buf = readFileSync(join(bundle, `${r.name}.f32`))
  const audio = new Float32Array(buf.buffer, buf.byteOffset, buf.byteLength / 4)
  hearing.begin()
  tracker.start(auto ? null : r.first, ALONE) // the device all alone: it also finds and places the phrases
  const marks: { t: number; w: number; guess?: boolean }[] = []
  const pieces: Extract<Out, { type: 'piece' }>[] = []
  let found: { t: number; w: number } | null = null
  let restarts = 0
  const t0 = performance.now()
  const take = (outs: Out[]) => {
    for (const o of outs) {
      if (o.type === 'interim' && o.next !== undefined) marks.push({ t: hearing.fedS, w: o.next, guess: true })
      if (o.type === 'interim' && o.word !== undefined) {
        marks.push({ t: hearing.fedS, w: o.word })
        if (o.found && !found) found = { t: hearing.fedS, w: o.word }
      } else if (o.type === 'piece') {
        pieces.push(o)
        if (o.found && !found && o.w1 !== undefined) found = { t: hearing.fedS, w: o.w1 }
      }
    }
  }
  for (let k = 0; k < audio.length; k += 1600) {
    const pcm = audio.slice(k, k + 1600)
    take(tracker.update(pcm, hearing.feed(pcm), hearing.fedS))
    if (tracker.canRestart() && hearing.segmentTokens) {
      hearing.restart()
      restarts++
    }
  }
  take(tracker.update(new Float32Array(0), hearing.flush(), hearing.fedS + 0.5))
  take(tracker.stop())
  const took = (performance.now() - t0) / 1000
  audioS += r.seconds
  busyS += took

  // The true word at second t: within a clip, the words spread evenly over its time.
  const trueWord = (t: number): number | null => {
    for (const c of r.truth)
      if (c.start <= t && t <= c.end) return Math.round(c.t0 + ((c.t1 - c.t0) * (t - c.start)) / Math.max(c.end - c.start, 0.1))
    return null
  }
  // Right: the marker is on a word said in the last 3 s (give or take one word), where the clips were reviewed.
  const saidIn = (a: number, b: number) => r.truth.filter((c) => c.end >= a && c.start <= b)
  const scored = marks.filter((m) => m.t > r.truth[0].start + 1 && saidIn(m.t - 3, m.t).length) // where clips were reviewed
  const right = scored.map((m) => saidIn(m.t - 3, m.t).some((c) => c.t0 - 1 <= m.w && m.w <= c.t1 + 1))
  if (process.env.VERBOSE)
    scored.forEach((m, i) => {
      if (!right[i]) console.log(`   wrong at ${m.t.toFixed(1)} s: word ${m.w}, said then ${saidIn(m.t - 3, m.t).map((c) => `${c.t0}–${c.t1}`).join(', ')}`)
    })
  const behind = marks.flatMap((m) => {
    const w = trueWord(m.t)
    return w === null ? [] : [w - m.w]
  })
  // How long after a phrase starts the marker reaches it, and after it ends the marker reaches its last word.
  const start: number[] = []
  const end: number[] = []
  r.truth.forEach((c, i) => {
    if (i === 0) return
    const a = marks.find((m) => m.t >= c.start - 0.5 && m.w >= c.t0 && m.w <= c.t1 + 1)
    if (a) start.push(a.t - c.start)
    const b = marks.find((m) => m.t >= c.start && m.w >= c.t1 - 1 && m.w <= c.t1 + 2)
    if (b) end.push(b.t - c.end)
  })
  // A jump is right when the model then hears the reciter at that word or just after it.
  const guessesRight = marks.flatMap((m, i) => {
    if (!m.guess) return []
    const next = marks.slice(i + 1).find((x) => !x.guess)
    return next && next.t - m.t < 3 ? [m.w - 1 <= next.w && next.w <= m.w + 3] : []
  })
  all.jumps.push(...guessesRight)
  const placed = pieces.filter((p) => p.w1 !== undefined).map((p) => {
    const w = trueWord(p.t1 - 0.4) ?? trueWord(p.t1 - 1)
    return w !== null && Math.abs((p.w1 as number) - w) <= 3
  })
  all.right.push(...right)
  all.behind.push(...behind)
  all.start.push(...start)
  all.end.push(...end)
  all.pieces.push(...placed)
  const f = found as { t: number; w: number } | null
  if (auto) all.found.push(f ? f.t - r.truth[0].start : Infinity)
  console.log(`${r.name}: ${r.seconds.toFixed(0)} s heard in ${took.toFixed(1)} s (${(r.seconds / took).toFixed(1)}x), ` +
    `${marks.length} marker moves, right ${share(right)}, words behind (median) ${median(behind)}, ` +
    `phrase start +${median(start).toFixed(2)} s, phrase end ${median(end) >= 0 ? '+' : ''}${median(end).toFixed(2)} s, ` +
    `${pieces.length} phrases (${r.truth.length} clips), placed right ${share(placed)}, model restarts ${restarts}, ` +
    `jumps ${marks.filter((m) => m.guess).length} (right ${share(guessesRight)})` +
    (auto ? `, found ${f ? `after ${(f.t - r.truth[0].start).toFixed(1)} s at word ${f.w} (first clip ${r.truth[0].t0}–${r.truth[0].t1})` : 'never'}` : ''))
}
console.log(`ALL: ${audioS.toFixed(0)} s in ${busyS.toFixed(0)} s (${(audioS / busyS).toFixed(1)}x real time), marker right ` +
  `${share(all.right)}, words behind ${median(all.behind)}, phrase start +${median(all.start).toFixed(2)} s, phrase end ` +
  `${median(all.end).toFixed(2)} s, phrases placed right ${share(all.pieces)}, jumps right ${share(all.jumps)}` + (auto ? `, found after (median) ${median(all.found).toFixed(1)} s` : ''))
