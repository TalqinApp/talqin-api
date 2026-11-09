// What the streaming model hears in each recording of a bundle, 0.1 s at a time, as a phone would hear it (the real
// WebAssembly model under Node), kept in <bundle>/tokens/<name>.json: the tracker's rules can then be tried again and
// again on the same sounds (test/marker_eval.ts) in seconds. The model starts afresh where the tracker (all alone, from
// the first word) lets it.
// Run from packages/tracker/:  npm run test:hearing -- <sherpa-onnx runtime dir> <model dir> <bundle dir> [only these...]
//   (bundle as for test:live: the training repo's scripts/asr/make_tracker_bundle.py makes one)
import { mkdirSync, readFileSync, writeFileSync } from 'fs'
import { createRequire } from 'module'
import { join } from 'path'
import vm from 'vm'
import { Hearing, recognizer, type Runtime } from '../src/hearing'
import { Locator } from '../src/locate'
import { Sounds } from '../src/sounds'
import { ALONE, Tracker } from '../src/tracker'

const [rtDir, modelDir, bundle, ...only] = process.argv.slice(2)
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
const recordings = (JSON.parse(readFileSync(join(bundle, 'recordings.json'), 'utf8')) as { name: string; first: number }[])
  .filter((r) => !only.length || only.includes(r.name))
mkdirSync(join(bundle, 'tokens'), { recursive: true })
for (const r of recordings) {
  const t0 = performance.now()
  const buf = readFileSync(join(bundle, `${r.name}.f32`))
  const audio = new Float32Array(buf.buffer, buf.byteOffset, buf.byteLength / 4)
  hearing.begin()
  tracker.start(r.first, ALONE)
  const steps: { tokens: [number, number][]; heardS: number; restart: boolean }[] = []
  for (let k = 0; k < audio.length; k += 1600) {
    const pcm = audio.slice(k, k + 1600)
    const tokens = hearing.feed(pcm)
    const heardS = hearing.fedS
    tracker.update(pcm, tokens, heardS)
    const restart = tracker.canRestart() && hearing.segmentTokens > 0
    if (restart) hearing.restart()
    steps.push({ tokens: tokens.map((t) => [t.code, t.t]), heardS, restart })
  }
  const tokens = hearing.flush()
  const flush = { tokens: tokens.map((t) => [t.code, t.t]), heardS: hearing.fedS + 0.5 }
  writeFileSync(join(bundle, 'tokens', `${r.name}.json`), JSON.stringify({ steps, flush }))
  console.log(`${r.name}: ${steps.length} steps in ${((performance.now() - t0) / 1000).toFixed(0)} s`)
}
