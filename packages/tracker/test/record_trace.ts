// What the tracker did on whole recordings, step by step, for checking another copy of it (the Dart one,
// packages/tracker_dart/test/replay_trace.dart): the real WebAssembly model hears 0.1 s pieces of audio, and for each
// piece the trace keeps the sounds the model wrote, the seconds heard, what the tracker answered and whether it let
// the model start afresh. The other copy then gets the same sounds and must answer the same, piece by piece.
// Run from packages/tracker/:  npm run test:trace -- <sherpa-onnx runtime dir> <model dir> <bundle dir> <trace.jsonl>
//   (runtime and model as for test:live; bundle: sounds.json, words.json, recordings.json ([{name, first}]) and
//   <name>.f32 for each). Each recording is followed four ways: alone with the place unknown, alone from its first
//   word, as with mistake detection (the server judging), as a lesson of its first 60 words (only they are
//   searched; the recording goes on past them), and as a lesson's pass repeated: its first 20 words, the reciter sent
//   back to the first one (seek) once the marker gets to the last, as the lesson's repeat step does (what they said
//   before it is not heard again from there), and as a review of the whole recording (a lesson of all its words, to
//   its last reviewed word when recordings.json gives `truth`: recited in order, an ayah left out not followed).
//   After each piece of audio the trace also keeps where
//   the page's marker is (steady.ts, fed the tracker's messages as the page feeds them) and the words said it shows.
import { readFileSync, writeFileSync } from 'fs'
import { createRequire } from 'module'
import { join } from 'path'
import vm from 'vm'
import { Hearing, recognizer, type Runtime } from '../src/hearing'
import { Locator } from '../src/locate'
import { Sounds } from '../src/sounds'
import { Steady, type Marker, type MarkerMessage } from '../src/steady'
import { ALONE, Tracker, type Out, type TrackOptions } from '../src/tracker'

const [rtDir, modelDir, bundle, outPath] = process.argv.slice(2)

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

const rt = await loadRuntime()
const M = rt.Module as { FS_createDataFile: (...a: unknown[]) => void }
M.FS_createDataFile('/', 'model.onnx', readFileSync(join(modelDir, 'model.int8.onnx')), true, true, true)
M.FS_createDataFile('/', 'tokens.txt', readFileSync(join(modelDir, 'tokens.txt')), true, true, true)
const sounds = new Sounds(JSON.parse(readFileSync(join(bundle, 'sounds.json'), 'utf8')))
const words = JSON.parse(readFileSync(join(bundle, 'words.json'), 'utf8')) as { sura: number[]; ayah: number[] }
const tracker = new Tracker(sounds, new Locator(sounds), Uint8Array.from(words.sura), Uint16Array.from(words.ayah))
const hearing = new Hearing(recognizer(rt, '/model.onnx', '/tokens.txt'), sounds)
const recordings = JSON.parse(readFileSync(join(bundle, 'recordings.json'), 'utf8')) as
  { name: string; first: number; truth?: { t1: number }[] }[]
const MEMORIZE: TrackOptions = { find: true, jumps: false, pieces: false, places: true }

const lines: string[] = []
for (const r of recordings) {
  const buf = readFileSync(join(bundle, `${r.name}.f32`))
  const audio = new Float32Array(buf.buffer, buf.byteOffset, buf.byteLength / 4)
  // ...and as a lesson: only its first 60 words searched (the recording goes on past them)
  const lesson: [number, number] = [r.first, r.first + 59]
  const pass: [number, number] = [r.first, r.first + 19]
  const whole: [number, number] = [r.first, r.truth?.length ? Math.max(...r.truth.map((c) => c.t1)) : r.first + 299]
  const runs = [['auto', null, ALONE, null], ['given', r.first, ALONE, null], ['memorize', null, MEMORIZE, null],
    ['lesson', r.first, ALONE, lesson], ['again', r.first, ALONE, pass], ['review', r.first, ALONE, whole]] as const
  for (const [how, word, opts, within] of runs) {
    hearing.begin()
    tracker.start(word, opts, within)
    lines.push(JSON.stringify({ rec: r.name, how, word, opts, ...(within ? { within } : {}) }))
    // the page's marker, as it starts a recitation from word (or with the place unknown)
    const steady = new Steady()
    let marker: Marker = { current: word !== null ? word - 1 : null, next: null, before: true }
    const show = (msgs: (Out | { type: 'done' })[]) => {
      const said: [number, number][] = []
      for (const m of msgs) {
        if (m.type === 'place') continue
        const [to, s] = steady.take(m as MarkerMessage, marker)
        marker = to
        said.push(...s)
      }
      return { marker: [marker.current, marker.next, marker.before], ...(said.length ? { said } : {}) }
    }
    let outs = 0
    let sought = false // again: sent back once
    for (let k = 0; k < audio.length; k += 1600) {
      const pcm = audio.slice(k, k + 1600)
      const tokens = hearing.feed(pcm)
      const heardS = hearing.fedS
      const out = tracker.update(pcm, tokens, heardS)
      const can = tracker.canRestart()
      if (can && hearing.segmentTokens) hearing.restart()
      outs += out.length
      lines.push(JSON.stringify({ k, tokens: tokens.map((t) => [t.code, t.t]), heardS, out, can, ...show(out) }))
      if (how === 'again' && !sought && marker.current !== null && marker.current >= pass[1]) {
        // the pass done: back to its first word, as the app does (the page's marker too)
        sought = true
        tracker.seek(pass[0])
        steady.reset()
        marker = { current: pass[0] - 1, next: null, before: true }
        lines.push(JSON.stringify({ k: 'seek', word: pass[0], out: [], marker: [marker.current, marker.next, marker.before] }))
      }
    }
    const tokens = hearing.flush()
    const heardS = hearing.fedS + 0.5
    const flushed = tracker.update(new Float32Array(0), tokens, heardS)
    lines.push(JSON.stringify({ k: 'flush', tokens: tokens.map((t) => [t.code, t.t]), heardS, out: flushed, ...show(flushed) }))
    const stopped = tracker.stop()
    lines.push(JSON.stringify({ k: 'stop', out: stopped, ...show([...stopped, { type: 'done' }]) }))
    console.log(`${r.name} ${how}: ${outs} messages`)
  }
}
writeFileSync(outPath, lines.join('\n') + '\n')
