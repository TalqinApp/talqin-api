// Audio in and out: the microphone and audio files as 16 kHz float32 (what the model hears), and playback
// of a stretch of the recording (to hear your own word next to the correct one).
import { useEffect, useState } from 'react'

export const SR = 16000

/** Starts the microphone; every 100 ms of audio goes to onChunk. Returns the function that stops it. */
export async function openMic(onChunk: (pcm: Float32Array) => void): Promise<() => void> {
  const stream = await navigator.mediaDevices.getUserMedia({
    // Noise suppression and echo cancellation eat long madd vowels; level control helps a far mic.
    audio: { channelCount: 1, echoCancellation: false, noiseSuppression: false, autoGainControl: true },
  })
  let ctx = new AudioContext({ sampleRate: SR }) // the browser resamples the mic with a proper filter
  let src: MediaStreamAudioSourceNode
  try {
    src = ctx.createMediaStreamSource(stream)
  } catch {
    void ctx.close() // some browsers cannot mix rates: the worklet resamples instead
    ctx = new AudioContext()
    src = ctx.createMediaStreamSource(stream)
  }
  await ctx.audioWorklet.addModule('/pcm-worklet.js')
  const node = new AudioWorkletNode(ctx, 'pcm-16k')
  node.port.onmessage = (e) => onChunk(e.data as Float32Array)
  const mute = ctx.createGain()
  mute.gain.value = 0
  src.connect(node).connect(mute).connect(ctx.destination) // keeps the worklet running, silently
  return () => {
    stream.getTracks().forEach((t) => t.stop())
    void ctx.close()
  }
}

/** 16 kHz audio as a WAV file (16-bit), to save a recitation (?debug: to send it to whoever looks into a problem). */
export function wavFile(pcm: Float32Array): Blob {
  const out = new DataView(new ArrayBuffer(44 + pcm.length * 2))
  const text = (at: number, s: string) => [...s].forEach((c, i) => out.setUint8(at + i, c.charCodeAt(0)))
  text(0, 'RIFF')
  out.setUint32(4, 36 + pcm.length * 2, true)
  text(8, 'WAVEfmt ')
  out.setUint32(16, 16, true)
  out.setUint16(20, 1, true) // PCM
  out.setUint16(22, 1, true) // mono
  out.setUint32(24, SR, true)
  out.setUint32(28, SR * 2, true)
  out.setUint16(32, 2, true)
  out.setUint16(34, 16, true)
  text(36, 'data')
  out.setUint32(40, pcm.length * 2, true)
  pcm.forEach((v, i) => out.setInt16(44 + i * 2, Math.max(-1, Math.min(1, v)) * 0x7fff, true))
  return new Blob([out], { type: 'audio/wav' })
}

/** Any audio file the browser can play (mp3, m4a, wav, ogg...) as 16 kHz mono. */
export async function decodeFile(file: File): Promise<Float32Array> {
  const ctx = new AudioContext()
  const audio = await ctx.decodeAudioData(await file.arrayBuffer())
  void ctx.close()
  const off = new OfflineAudioContext(1, Math.ceil(audio.duration * SR), SR)
  const src = off.createBufferSource()
  src.buffer = audio
  src.connect(off.destination)
  src.start()
  return (await off.startRendering()).getChannelData(0)
}

/** Everything recorded or loaded in this session, to play back any stretch of it. */
export class Recording {
  private chunks: Float32Array[] = []
  private joined: Float32Array | null = null

  push(chunk: Float32Array) {
    this.chunks.push(chunk)
    this.joined = null
  }

  private all(): Float32Array {
    if (!this.joined) {
      const out = new Float32Array(this.chunks.reduce((n, c) => n + c.length, 0))
      let at = 0
      for (const c of this.chunks) {
        out.set(c, at)
        at += c.length
      }
      this.chunks = [out]
      this.joined = out
    }
    return this.joined
  }

  slice(t0: number, t1: number): Float32Array {
    const pcm = this.all()
    return pcm.slice(Math.max(0, Math.floor(t0 * SR)), Math.min(pcm.length, Math.ceil(t1 * SR)))
  }
}

// One clip plays at a time; `key` says which button started it, so that button shows pause / stop.
export interface Playback {
  key: string | null
  paused: boolean
}

let player: AudioContext | null = null
let source: AudioBufferSourceNode | null = null
let state: Playback = { key: null, paused: false }
const listeners = new Set<(s: Playback) => void>()

function set(s: Playback) {
  state = s
  listeners.forEach((l) => l(s))
}

export function play(key: string, pcm: Float32Array) {
  stop()
  if (!pcm.length) return
  player ??= new AudioContext()
  void player.resume()
  const buf = player.createBuffer(1, pcm.length, SR)
  buf.getChannelData(0).set(pcm)
  const src = player.createBufferSource()
  src.buffer = buf
  src.connect(player.destination)
  src.onended = () => {
    if (source === src) {
      source = null
      set({ key: null, paused: false })
    }
  }
  src.start()
  source = src
  set({ key, paused: false })
}

export function pause() {
  if (!source || !player) return
  void player.suspend() // pauses the clip where it is
  set({ ...state, paused: true })
}

export function resume() {
  if (!source || !player) return
  void player.resume()
  set({ ...state, paused: false })
}

export function stop() {
  const src = source
  source = null
  if (src) {
    src.onended = null
    src.stop()
  }
  void player?.resume()
  if (state.key) set({ key: null, paused: false })
}

export function usePlayback(): Playback {
  const [s, setS] = useState(state)
  useEffect(() => {
    listeners.add(setS)
    return () => {
      listeners.delete(setS)
    }
  }, [])
  return s
}
