// One recitation session with the server: sends the audio (mic or file), keeps what came back.
// From the mic, when this device can run the streaming model (tracker/device.ts), the device itself follows the
// reciter: the marker, the words just said, finding the ayah. Following and finding then need no server at all;
// reciting from memory sends the audio only for the verdicts, which the server gives at each pause. Files, and devices
// that cannot run the model (or fall behind), go to the server as before.
import { useCallback, useRef, useState } from 'react'
import { decodeFile, openMic, Recording, SR, stop as stopPlayback } from './audio'
import { device } from './tracker/device'
import type { Out } from './tracker/tracker'
import type { Candidate, Extra, Piece, WordVerdict } from './types'

export type Status = 'idle' | 'mic' | 'file' | 'finishing'
export type Tracking = 'device' | 'server' | null // who follows the reciter in this recitation

// ?debug: what came in, with when, kept in window.__talqin (for testing the page in a browser).
const debug = typeof location !== 'undefined' && new URLSearchParams(location.search).has('debug')
const trace = (from: string, msg: unknown) => {
  if (!debug) return
  const w = window as unknown as { __talqin?: { t: number; from: string; msg: unknown }[] }
  ;(w.__talqin ??= []).push({ t: performance.now(), from, msg })
}

export function useRecitation() {
  const [status, setStatus] = useState<Status>('idle')
  const [tracking, setTracking] = useState<Tracking>(null)
  const [verdicts, setVerdicts] = useState<Map<number, WordVerdict>>(() => new Map())
  const [extras, setExtras] = useState<Extra[]>([])
  const [current, setCurrent] = useState<number | null>(null) // last word heard
  const [next, setNext] = useState<number | null>(null) // following: where the reciter probably is as the voice comes back
  const [said, setSaid] = useState<Set<number>>(() => new Set()) // words heard live, before their verdicts
  const [candidates, setCandidates] = useState<Candidate[]>([])
  const [pieces, setPieces] = useState<Piece[]>([])
  const [found, setFound] = useState<number | null>(null) // the word where the place was recognised
  const [error, setError] = useState('')
  const [fileUrl, setFileUrl] = useState<string | null>(null)
  const rec = useRef(new Recording())
  const ws = useRef<WebSocket | null>(null)
  const stopMic = useRef<(() => void) | null>(null)
  const onDevice = useRef(false) // the device follows this recitation (the marker is its, not the server's)
  const toServer = useRef(false) // the mic's audio goes to the server
  const currentNow = useRef<number | null>(null)

  const moveTo = (w: number) => {
    setCurrent(w)
    currentNow.current = w
  }

  const take = useCallback((msg: Record<string, unknown>, from: 'server' | 'device') => {
    trace(from, msg)
    if (msg.type === 'interim') {
      if (from === 'server' && onDevice.current) return
      setNext((msg.next as number | undefined) ?? null) // a guess at the word being started, or what was heard, which replaces it
      if (msg.word != null) moveTo(msg.word as number)
      if (msg.found) {
        setFound((msg.said as [number, number])[0])
        setCandidates([])
      }
      if (msg.said) {
        const [w0, w1] = msg.said as [number, number]
        setSaid((old) => {
          const s = new Set(old)
          for (let w = w0; w <= w1; w++) s.add(w)
          return s
        })
      }
      if (msg.candidates) setCandidates(msg.candidates as Candidate[])
    } else if (msg.type === 'piece') {
      const p = msg as unknown as Piece
      const judged = onDevice.current && from === 'server' // reciting from memory: verdicts, the device has the marker
      if (!judged) setNext(null)
      setPieces((ps) => [...ps, p])
      if (p.w0 == null || !p.words) {
        if (p.candidates?.length && !judged) setCandidates(p.candidates)
        return
      }
      const words = p.words
      if (!judged) setCandidates([])
      setVerdicts((old) => {
        const m = new Map(old)
        for (const w of p.skipped ?? [])
          if (!m.has(w)) m.set(w, { w, v: 'missing', kind: 'missing', t0: p.t0, t1: p.t0, piece: [p.t0, p.t1] })
        for (const w of words) m.set(w.w, { ...w, piece: [p.t0, p.t1] }) // a repeat replaces the earlier verdict
        return m
      })
      setExtras((xs) => [...xs, ...(p.extras ?? [])])
      if (p.found) setFound(p.w0!)
      if (!judged) return moveTo(p.w1!)
      // The server heard this phrase anyway to judge it. If the device's marker is somewhere else entirely (no place
      // yet, or a wrong one), it moves to the phrase, and the device follows on from there; nothing else changes.
      const at = currentNow.current
      if (at === null || at < p.w0! - 2 || at > p.w1! + 20) {
        device.seek(p.w1! + 1)
        moveTo(p.w1!)
      }
    } else if (msg.type === 'done') {
      setNext(null)
      setStatus('idle')
    } else if (msg.type === 'error') {
      setError(`خطأ في الخادم: ${msg.message}`)
    }
  }, [])

  const onMessage = useCallback((e: MessageEvent) => take(JSON.parse(e.data as string), 'server'), [take])

  const connect = useCallback(
    () =>
      new Promise<WebSocket>((resolve, reject) => {
        if (ws.current?.readyState === WebSocket.OPEN) return resolve(ws.current)
        const sock = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/api/ws`)
        sock.binaryType = 'arraybuffer'
        sock.onmessage = onMessage
        sock.onopen = () => resolve(sock)
        sock.onerror = () => reject(new Error('تعذّر الاتصال بالخادم: هل ما زال ./run.sh يعمل؟'))
        sock.onclose = () => {
          if (ws.current === sock) ws.current = null
          if (toServer.current) {
            stopMic.current?.()
            stopMic.current = null
            onDevice.current = false
            device.end()
            setStatus('idle')
          }
        }
        ws.current = sock
      }),
    [onMessage],
  )

  /** The device fell behind (or failed): the server follows the reciter for the rest of this recitation. */
  const handOver = useCallback(
    async (check: boolean) => {
      if (!onDevice.current) return
      onDevice.current = false
      device.end()
      setTracking('server')
      try {
        const sock = await connect()
        if (check) sock.send(JSON.stringify({ type: 'tracker', device: false }))
        else {
          const w = currentNow.current
          sock.send(JSON.stringify({ type: 'start', source: 'mic', word: w != null ? w + 1 : null, check: false }))
        }
        toServer.current = true
      } catch (ex) {
        setError(ex instanceof Error ? ex.message : String(ex))
      }
    },
    [connect],
  )

  /** check: judge every word (memorize); false only follows the place, which is faster. */
  const start = useCallback(
    async (word: number | null, check: boolean, file?: File) => {
      setError('')
      try {
        const local = !file && device.ready()
        // following or finding on the device needs no server at all; reciting from memory sends it the audio to judge
        const sock = local && !check ? null : await connect()
        stopPlayback()
        rec.current = new Recording()
        setVerdicts(new Map())
        setExtras([])
        setCurrent(word != null ? word - 1 : null)
        currentNow.current = word != null ? word - 1 : null
        setNext(null)
        setSaid(new Set())
        setCandidates([])
        setPieces([])
        setFound(null)
        setFileUrl((old) => {
          if (old) URL.revokeObjectURL(old)
          return null
        })
        onDevice.current = local
        toServer.current = !!sock
        setTracking(file ? null : local ? 'device' : 'server')
        if (file && sock) {
          setStatus('file')
          const pcm = await decodeFile(file)
          rec.current.push(pcm)
          setFileUrl(URL.createObjectURL(file))
          sock.send(JSON.stringify({ type: 'start', source: 'file', word, check }))
          for (let i = 0; i < pcm.length; i += SR) sock.send(pcm.subarray(i, i + SR))
          sock.send(JSON.stringify({ type: 'stop' }))
          return
        }
        if (local) {
          device.begin(
            word,
            // memorize: the server judges each phrase (and is told where the device heard the reciter);
            // following: the device also places the phrases and jumps to the next word after a pause
            check
              ? { find: true, jumps: false, pieces: false, places: true }
              : { find: true, jumps: true, pieces: true, places: false },
            (msgs: Out[]) => {
              for (const m of msgs) {
                if (m.type !== 'place') take(m as unknown as Record<string, unknown>, 'device')
                else if (ws.current?.readyState === WebSocket.OPEN) ws.current.send(JSON.stringify(m)) // where the device heard the reciter
              }
            },
            () => {
              if (!check) take({ type: 'done' }, 'device')
            },
            () => void handOver(check),
          )
        }
        sock?.send(JSON.stringify({ type: 'start', source: 'mic', word, check, ...(local ? { tracker: 'device' } : {}) }))
        stopMic.current = await openMic((chunk) => {
          rec.current.push(chunk)
          if (onDevice.current) device.feed(chunk)
          const s = ws.current
          if (toServer.current && s?.readyState === WebSocket.OPEN) s.send(chunk)
        })
        trace('page', { type: 'mic' })
        setStatus('mic')
      } catch (ex) {
        setError(ex instanceof Error ? ex.message : String(ex))
        setStatus('idle')
      }
    },
    [connect, take, handOver],
  )

  const stop = useCallback(() => {
    stopMic.current?.()
    stopMic.current = null
    if (toServer.current && ws.current?.readyState === WebSocket.OPEN) {
      if (onDevice.current) device.end() // the server sends the last verdicts and "done"
      onDevice.current = false
      ws.current.send(JSON.stringify({ type: 'stop' }))
      setStatus('finishing')
    } else if (onDevice.current) {
      device.finish() // the device places the last phrase, then "done"
      setStatus('finishing')
    } else setStatus('idle')
  }, [])

  /** The reciter is at word w now (picked from the candidates, or a word tapped). */
  const seek = useCallback((w: number) => {
    if (ws.current?.readyState === WebSocket.OPEN) ws.current.send(JSON.stringify({ type: 'seek', word: w }))
    if (onDevice.current) device.seek(w)
    moveTo(w - 1)
    setNext(null)
    setCandidates([])
  }, [])

  /** Seconds t0..t1 of the recording, to play back. */
  const clip = useCallback((t0: number, t1: number) => rec.current.slice(t0, t1), [])

  return { status, tracking, verdicts, extras, current, next, said, candidates, pieces, found, error, fileUrl, start, stop, seek, clip }
}
