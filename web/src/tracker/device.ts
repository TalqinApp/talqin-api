// The streaming model on this device (worker.ts): whether it can run here, getting it ready once per visit (the
// model is downloaded once, then kept by the browser), and following one recitation at a time. When it cannot run
// here, or falls behind, the server follows the reciter as before.
import { useEffect, useState } from 'react'
import type { QuranData } from '../types'
import type { Out, TrackOptions } from './tracker'

/** What /api/info says about the server's streaming model (server/stream.py). */
export interface StreamInfo {
  name: string
  version: string
  size: number
  model: string
  tokens: string
}

export type DeviceStatus =
  | { kind: 'off' } // no streaming model on the server, or ?tracker=server
  | { kind: 'unsupported'; why: string } // this browser cannot run it
  | { kind: 'loading'; loaded: number; total: number }
  | { kind: 'ready'; speed: number } // times faster than real time
  | { kind: 'slow'; speed: number } // too slow here: the server follows
  | { kind: 'error'; why: string }

const MIN_SPEED = 1.5 // times real time: below it the device could not keep up with a reciter
// seconds the device may fall behind the microphone before the server takes over (?lag= to try the hand-over)
const MAX_LAG_S = Number(new URLSearchParams(location.search).get('lag')) || 1.5
// A tiny WebAssembly module with one SIMD instruction: the runtime needs SIMD (Chrome 91+, Safari 16.4+, Firefox 89+).
const SIMD = new Uint8Array([0, 97, 115, 109, 1, 0, 0, 0, 1, 5, 1, 96, 0, 1, 123, 3, 2, 1, 0, 10, 10, 1, 8, 0, 65, 0, 253, 15, 253, 98, 11])

function missing(): string | null {
  if (!window.isSecureContext) return 'https' // as the microphone itself
  if (typeof Worker === 'undefined' || typeof WebAssembly !== 'object') return 'WebAssembly'
  try {
    if (!WebAssembly.validate(SIMD)) return 'WebAssembly SIMD'
  } catch {
    return 'WebAssembly SIMD'
  }
  if (typeof AudioWorkletNode === 'undefined') return 'AudioWorklet'
  return null
}

const remembered = (key: string) => {
  try {
    return Number(localStorage.getItem(key)) || 0
  } catch {
    return 0
  }
}

interface Session {
  onOut: (msgs: Out[]) => void
  onDone: () => void
  onLag: () => void
  sentS: number
  heardS: number
}

class Device {
  status: DeviceStatus = { kind: 'off' }
  private worker: Worker | null = null
  private session: Session | null = null
  private listeners = new Set<(s: DeviceStatus) => void>()

  private set(s: DeviceStatus) {
    this.status = s
    this.listeners.forEach((l) => l(s))
  }

  subscribe(l: (s: DeviceStatus) => void) {
    this.listeners.add(l)
    return () => {
      this.listeners.delete(l)
    }
  }

  /** Gets the model ready in the background (once per visit). */
  prepare(stream: StreamInfo | null, quran: QuranData) {
    if (this.worker || !stream || new URLSearchParams(location.search).get('tracker') === 'server') return
    const why = missing()
    if (why) return this.set({ kind: 'unsupported', why })
    const key = `talqinStreamSpeed:${stream.version}`
    const known = remembered(key)
    this.set({ kind: 'loading', loaded: 0, total: stream.size })
    const w = (this.worker = new Worker(new URL('./worker.ts', import.meta.url)))
    w.onmessage = (e) => {
      const m = e.data
      if (m.type === 'progress') this.set({ kind: 'loading', loaded: m.loaded, total: m.total || stream.size })
      else if (m.type === 'ready') {
        const speed = m.speed || known
        try {
          localStorage.setItem(key, String(speed))
        } catch {
          // private window: measured again next time
        }
        this.set(speed >= MIN_SPEED ? { kind: 'ready', speed } : { kind: 'slow', speed })
      } else if (m.type === 'error') {
        console.warn('device tracking off:', m.message)
        this.set({ kind: 'error', why: m.message })
        this.session?.onLag() // hand over to the server
      } else if (m.type === 'out' && this.session) {
        this.session.heardS = m.t
        this.session.onOut(m.msgs)
      } else if (m.type === 'done') this.session?.onDone()
    }
    w.onerror = (e) => {
      console.warn('device tracking off:', e.message)
      this.set({ kind: 'error', why: e.message })
    }
    const sura = Uint8Array.from(quran.words, (x) => x[1])
    const ayah = Uint16Array.from(quran.words, (x) => x[2])
    w.postMessage({ type: 'init', base: '/sherpa-onnx/', model: stream.model, tokens: stream.tokens, sounds: '/api/sounds',
      version: stream.version, sura, ayah, check: !known }, [sura.buffer, ayah.buffer])
  }

  ready(): boolean {
    return this.status.kind === 'ready'
  }

  /** Follows a recitation from word `word` (null: unknown); what it hears goes to onOut. onLag: it cannot keep up. */
  begin(word: number | null, opts: TrackOptions, onOut: Session['onOut'], onDone: Session['onDone'], onLag: Session['onLag']) {
    this.session = { onOut, onDone, onLag, sentS: 0, heardS: 0 }
    this.worker?.postMessage({ type: 'start', word, opts })
  }

  /** 16 kHz audio from the microphone (copied: the caller keeps its own). */
  feed(pcm: Float32Array) {
    const s = this.session
    if (!s || !this.worker) return
    const copy = pcm.slice()
    this.worker.postMessage({ type: 'audio', pcm: copy }, [copy.buffer])
    s.sentS += pcm.length / 16000
    if (s.sentS > 3 && s.sentS - s.heardS > MAX_LAG_S) {
      console.warn(`device tracking: ${(s.sentS - s.heardS).toFixed(1)} s behind, the server takes over`)
      this.session = null
      s.onLag()
    }
  }

  seek(word: number) {
    if (this.session) this.worker?.postMessage({ type: 'seek', word })
  }

  /** The recitation ended: the last phrase is placed, then onDone. */
  finish() {
    if (this.session) this.worker?.postMessage({ type: 'stop' })
  }

  /** Stops listening to this recitation at once. */
  end() {
    this.session = null
  }
}

export const device = new Device()

export function useDevice(): DeviceStatus {
  const [s, setS] = useState(device.status)
  useEffect(() => device.subscribe(setS), [])
  return s
}
