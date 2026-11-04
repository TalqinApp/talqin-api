/// <reference lib="webworker" />
// The device's tracker, in a background thread so the page never stutters: loads sherpa-onnx's WebAssembly runtime
// (web/public/sherpa-onnx) and the streaming model (cached in the browser after the first download), then hears the
// microphone's audio and sends back what the server used to send for the marker (tracker.ts).
//
// Page -> worker: init {base, model, tokens, sounds, version, sura, ayah, check}, start {word, opts},
//   audio {pcm} (16 kHz, about 0.1 s each), seek {word}, stop.
// Worker -> page: progress {loaded, total}, ready {speed}, error {message}, out {msgs, t} (t: seconds of audio heard
//   so far, for the page to see whether the device keeps up), done.
import { Hearing, recognizer, type Runtime } from './hearing'
import { Locator } from './locate'
import { Sounds } from './sounds'
import { Tracker, type TrackOptions } from './tracker'

declare const self: DedicatedWorkerGlobalScope
const SR = 16000
const CACHE = 'talqin-stream'

let hearing: Hearing | null = null
let tracker: Tracker | null = null
let rt: Runtime | null = null
let waiting: MessageEvent[] = [] // messages that came before the model was ready

const post = (msg: object) => self.postMessage(msg)

/** A file from the server, from the browser's cache when it has it (the address carries the model's version). */
async function cached(url: string, version: string, progress?: (loaded: number, total: number) => void): Promise<Uint8Array> {
  let cache: Cache | null = null
  try {
    cache = await caches.open(CACHE)
  } catch {
    // no Cache Storage (an old browser): the browser's ordinary cache still helps
  }
  const hit = cache ? await cache.match(url) : undefined
  if (hit) return new Uint8Array(await hit.arrayBuffer())
  const res = await fetch(url)
  if (!res.ok || !res.body) throw new Error(`${url}: ${res.status}`)
  const total = Number(res.headers.get('Content-Length')) || 0
  const reader = res.body.getReader()
  const parts: Uint8Array[] = []
  let loaded = 0
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    parts.push(value)
    loaded += value.length
    progress?.(loaded, total)
  }
  const data = new Uint8Array(loaded)
  let at = 0
  for (const p of parts) {
    data.set(p, at)
    at += p.length
  }
  if (cache) {
    try {
      await cache.put(url, new Response(data))
      for (const old of await cache.keys()) if (!old.url.includes(version)) await cache.delete(old) // older models
    } catch {
      // full or private: it will be downloaded again next time
    }
  }
  return data
}

function loadRuntime(base: string): Promise<Runtime> {
  return new Promise((resolve, reject) => {
    const g = self as unknown as Record<string, unknown>
    g.Module = {
      locateFile: (path: string) => base + path,
      print: () => undefined,
      printErr: () => undefined,
      onAbort: (why: unknown) => reject(new Error(`runtime: ${why}`)),
      onRuntimeInitialized: () =>
        resolve({ Module: g.Module, createOnlineRecognizer: g.createOnlineRecognizer as Runtime['createOnlineRecognizer'] }),
    }
    importScripts(base + 'sherpa-onnx-asr.js', base + 'sherpa-onnx-wasm-main-asr.js')
  })
}

/** How many times faster than real time this device hears: 1 s to warm up, then 4 s of quiet noise. */
function speedTest(h: Hearing): number {
  let seed = 1
  const noise = Float32Array.from({ length: 5 * SR }, () => {
    seed = (seed * 16807) % 2147483647
    return (seed / 2147483647 - 0.5) * 0.02
  })
  h.begin()
  for (let k = 0; k < SR; k += SR / 10) h.feed(noise.subarray(k, k + SR / 10))
  const t = performance.now()
  for (let k = SR; k < noise.length; k += SR / 10) h.feed(noise.subarray(k, k + SR / 10))
  const took = (performance.now() - t) / 1000
  h.begin()
  return 4 / Math.max(took, 1e-3)
}

async function init(msg: { base: string; model: string; tokens: string; sounds: string; version: string; sura: Uint8Array; ayah: Uint16Array; check: boolean }) {
  try {
    const [model, tokens, soundsRes] = await Promise.all([
      cached(msg.model, msg.version, (loaded, total) => post({ type: 'progress', loaded, total })),
      cached(msg.tokens, msg.version),
      fetch(msg.sounds).then((r) => {
        if (!r.ok) throw new Error(`${msg.sounds}: ${r.status}`)
        return r.json()
      }),
    ])
    rt = await loadRuntime(msg.base)
    const M = rt.Module as { FS_createDataFile: (...a: unknown[]) => void }
    M.FS_createDataFile('/', 'model.onnx', model, true, true, true)
    M.FS_createDataFile('/', 'tokens.txt', tokens, true, true, true)
    const sounds = new Sounds(soundsRes)
    hearing = new Hearing(recognizer(rt, '/model.onnx', '/tokens.txt'), sounds)
    tracker = new Tracker(sounds, new Locator(sounds), msg.sura, msg.ayah)
    post({ type: 'ready', speed: msg.check ? speedTest(hearing) : 0 })
    const early = waiting
    waiting = []
    for (const e of early) handle(e)
  } catch (ex) {
    post({ type: 'error', message: ex instanceof Error ? ex.message : String(ex) })
  }
}

function handle(e: MessageEvent) {
  const msg = e.data
  if (msg.type === 'init') {
    void init(msg)
    return
  }
  if (!hearing || !tracker) {
    waiting.push(e)
    return
  }
  try {
    if (msg.type === 'start') {
      hearing.begin()
      tracker.start(msg.word, msg.opts as TrackOptions)
    } else if (msg.type === 'audio') {
      const pcm = msg.pcm as Float32Array
      const outs = tracker.update(pcm, hearing.feed(pcm), hearing.fedS)
      if (tracker.canRestart() && hearing.segmentTokens) hearing.restart()
      post({ type: 'out', msgs: outs, t: hearing.fedS })
    } else if (msg.type === 'seek') {
      tracker.at(msg.word)
    } else if (msg.type === 'stop') {
      const outs = tracker.update(new Float32Array(0), hearing.flush(), hearing.fedS + 0.5)
      post({ type: 'out', msgs: [...outs, ...tracker.stop()], t: hearing.fedS })
      post({ type: 'done' })
    }
  } catch (ex) {
    post({ type: 'error', message: ex instanceof Error ? ex.message : String(ex) })
  }
}

self.onmessage = handle
