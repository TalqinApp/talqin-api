// One recitation session with the server: sends the audio (mic or file), keeps what came back.
import { useCallback, useRef, useState } from 'react'
import { decodeFile, openMic, Recording, SR, stop as stopPlayback } from './audio'
import type { Candidate, Extra, Piece, WordVerdict } from './types'

export type Status = 'idle' | 'mic' | 'file' | 'finishing'

export function useRecitation() {
  const [status, setStatus] = useState<Status>('idle')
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

  const onMessage = useCallback((e: MessageEvent) => {
    const msg = JSON.parse(e.data as string)
    if (msg.type === 'interim') {
      setNext(msg.next ?? null) // a guess at the word being started, or what the model heard, which replaces it
      if (msg.word != null) setCurrent(msg.word)
      if (msg.found) {
        setFound(msg.said[0])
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
      if (msg.candidates) setCandidates(msg.candidates)
    } else if (msg.type === 'piece') {
      const p = msg as Piece
      setNext(null)
      setPieces((ps) => [...ps, p])
      if (p.w0 == null || !p.words) {
        if (p.candidates?.length) setCandidates(p.candidates)
        return
      }
      const words = p.words
      setCandidates([])
      setVerdicts((old) => {
        const m = new Map(old)
        for (const w of p.skipped ?? [])
          if (!m.has(w)) m.set(w, { w, v: 'missing', kind: 'missing', t0: p.t0, t1: p.t0, piece: [p.t0, p.t1] })
        for (const w of words) m.set(w.w, { ...w, piece: [p.t0, p.t1] }) // a repeat replaces the earlier verdict
        return m
      })
      setExtras((xs) => [...xs, ...(p.extras ?? [])])
      setCurrent(p.w1!)
      if (p.found) setFound(p.w0!)
    } else if (msg.type === 'done') {
      setNext(null)
      setStatus('idle')
    } else if (msg.type === 'error') {
      setError(`خطأ في الخادم: ${msg.message}`)
    }
  }, [])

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
          stopMic.current?.()
          stopMic.current = null
          setStatus('idle')
        }
        ws.current = sock
      }),
    [onMessage],
  )

  /** check: judge every word (memorize); false only follows the place, which is faster. */
  const start = useCallback(
    async (word: number | null, check: boolean, file?: File) => {
      setError('')
      try {
        const sock = await connect()
        stopPlayback()
        rec.current = new Recording()
        setVerdicts(new Map())
        setExtras([])
        setCurrent(word != null ? word - 1 : null)
        setNext(null)
        setSaid(new Set())
        setCandidates([])
        setPieces([])
        setFound(null)
        setFileUrl((old) => {
          if (old) URL.revokeObjectURL(old)
          return null
        })
        if (file) {
          setStatus('file')
          const pcm = await decodeFile(file)
          rec.current.push(pcm)
          setFileUrl(URL.createObjectURL(file))
          sock.send(JSON.stringify({ type: 'start', source: 'file', word, check }))
          for (let i = 0; i < pcm.length; i += SR) sock.send(pcm.subarray(i, i + SR))
          sock.send(JSON.stringify({ type: 'stop' }))
        } else {
          sock.send(JSON.stringify({ type: 'start', source: 'mic', word, check }))
          stopMic.current = await openMic((chunk) => {
            rec.current.push(chunk)
            if (sock.readyState === WebSocket.OPEN) sock.send(chunk)
          })
          setStatus('mic')
        }
      } catch (ex) {
        setError(ex instanceof Error ? ex.message : String(ex))
        setStatus('idle')
      }
    },
    [connect],
  )

  const stop = useCallback(() => {
    stopMic.current?.()
    stopMic.current = null
    if (ws.current?.readyState === WebSocket.OPEN) {
      ws.current.send(JSON.stringify({ type: 'stop' }))
      setStatus('finishing')
    } else setStatus('idle')
  }, [])

  /** The reciter is at word w now (picked from the candidates, or a word tapped). */
  const seek = useCallback((w: number) => {
    ws.current?.send(JSON.stringify({ type: 'seek', word: w }))
    setCurrent(w - 1)
    setNext(null)
    setCandidates([])
  }, [])

  /** Seconds t0..t1 of the recording, to play back. */
  const clip = useCallback((t0: number, t1: number) => rec.current.slice(t0, t1), [])

  return { status, verdicts, extras, current, next, said, candidates, pieces, found, error, fileUrl, start, stop, seek, clip }
}
