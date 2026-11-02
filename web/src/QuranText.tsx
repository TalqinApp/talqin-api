// One Mushaf page of text, each word coloured by what was heard.
import { memo, useEffect, useLayoutEffect, useRef, type ReactNode } from 'react'
import type { Extra, Mode, QuranData, Verdict, WordVerdict } from './types'

const STYLE: Record<Verdict, string> = {
  ok: 'text-emerald-700 cursor-pointer hover:bg-emerald-50',
  tashkeel: 'bg-red-100 text-red-700 ring-1 ring-red-300 cursor-pointer',
  letter: 'bg-red-200 text-red-900 ring-1 ring-red-400 cursor-pointer',
  missing: 'bg-gray-200 text-gray-500 line-through decoration-red-500 cursor-pointer',
  unsure: 'bg-amber-100 text-amber-900 underline decoration-dotted decoration-amber-500 cursor-pointer',
}

// The marker: the word being said (follow the recitation) or the next word to say (memorize). Following, as the voice
// comes back after a pause, it moves at once to the word the reciter is probably at, a guess until the model hears it.
const markerOf = (last: number | null, next: number | null, mode: Mode) =>
  next ?? (last == null ? null : mode === 'memorize' ? last + 1 : last)

// A word's own look. The yellow marker is not painted on the word: it is one box behind the text (lookOf) that glides
// from word to word.
function classOf(v: WordVerdict | undefined, here: boolean, mode: Mode, hidden: boolean, said: boolean) {
  if (mode !== 'memorize') return (here ? 'text-gray-900' : v ? 'text-emerald-800 hover:bg-gray-100' : 'text-gray-900 hover:bg-gray-100') + ' cursor-pointer'
  if (v) return STYLE[v.v] + (here ? ' ring-2 ring-amber-400' : '') // said again: the marker on a word already judged
  if (said) return here ? 'text-gray-900' : 'text-gray-800' // heard just now; its verdict comes at the pause
  if (hidden) return here ? 'text-transparent select-none' : 'bg-gray-200 text-transparent select-none'
  return here ? 'text-gray-500' : 'text-gray-400'
}

// The marker box's colour on the word it is on.
function lookOf(v: WordVerdict | undefined, mode: Mode, hidden: boolean, said: boolean, guess: boolean) {
  if (mode !== 'memorize') return guess ? 'bg-amber-100 outline-dashed outline-1 outline-amber-400' : 'bg-amber-200'
  return !v && !said && hidden ? 'bg-amber-200 animate-pulse' : 'bg-amber-100'
}

// The glide: on the same line the edge on the side it moves to goes first and the other follows, so the box stretches
// over the gap and settles on the new word; on a new line or page it grows from the word's start (its right edge).
const GLIDE_MS = 140
const FOLLOW_MS = 70 // the trailing edge starts this much later
const EASE = 'cubic-bezier(0.3, 0.7, 0.4, 1)'
type Box = { w: number; page: number; top: number; height: number; left: number; right: number }

const Word = memo(function Word(props: { w: number; text: string; cls: string; onWord: (w: number) => void }) {
  return (
    <span data-w={props.w} className={'w ' + props.cls} onClick={() => props.onWord(props.w)}>
      {props.text}
    </span>
  )
})

export default function QuranText(props: {
  quran: QuranData
  range: [number, number] // first and last word of the page
  verdicts: Map<number, WordVerdict>
  extras: Extra[]
  current: number | null
  next: number | null // following: the word the reciter is probably at as the voice comes back, until heard
  said: Set<number> // heard live, not judged yet (memorize: shown at once)
  mode: Mode
  hidden: boolean
  basmalaHeard: boolean // said before the place was known, so its words got no verdicts
  fontRem: number
  onWord: (w: number) => void
  onExtra: (x: Extra) => void
}) {
  const { quran, range, verdicts, extras, current, next, said, mode, hidden, basmalaHeard, fontRem, onWord, onExtra } = props
  const at = markerOf(current, next, mode)
  const box = useRef<HTMLDivElement>(null)
  const glider = useRef<HTMLDivElement>(null)
  const shown = useRef<Box | null>(null) // where the marker box was last sent
  const place = useRef(() => {})
  place.current = () => {
    const c = box.current, g = glider.current
    if (!c || !g) return
    const el = at == null ? null : c.querySelector(`[data-w="${at}"]`)
    if (!el) { // no marker, or it is on another page
      g.style.visibility = 'hidden'
      shown.current = null
      return
    }
    const cr = c.getBoundingClientRect(), r = el.getBoundingClientRect()
    const to: Box = { w: at!, page: range[0], top: r.top - cr.top, height: r.height, left: r.left - cr.left, right: cr.right - r.right }
    const from = shown.current
    const near = (a: number, b: number) => Math.abs(a - b) < 0.5
    if (from && near(from.top, to.top) && near(from.left, to.left) && near(from.right, to.right) && near(from.height, to.height)) return
    shown.current = to
    const set = (left: number, transition: string) => {
      g.style.transition = transition
      g.style.top = `${to.top}px`
      g.style.height = `${to.height}px`
      g.style.left = `${left}px`
      g.style.right = `${to.right}px`
      g.style.visibility = 'visible'
    }
    const colour = 'background-color 0.2s'
    // the same word moved (font size, window, a "+" added before it), or the reader asked for less motion: jump
    if ((from && from.w === to.w && from.page === to.page) || matchMedia('(prefers-reduced-motion: reduce)').matches)
      return set(to.left, 'none')
    if (from && from.page === to.page && near(from.top, to.top)) {
      const [lead, tail] = to.left < from.left ? ['left', 'right'] : ['right', 'left']
      return set(to.left, `${lead} ${GLIDE_MS}ms ${EASE}, ${tail} ${GLIDE_MS}ms ${EASE} ${FOLLOW_MS}ms, ${colour}`)
    }
    set(cr.width - to.right, 'none') // a sliver at the word's right edge...
    void g.offsetWidth
    set(to.left, `left ${GLIDE_MS + FOLLOW_MS}ms ${EASE}, ${colour}`) // ...that opens over the word
  }
  // after every render (the marker moved, or words around it changed), and when the text box changes size
  useLayoutEffect(() => place.current())
  useEffect(() => {
    if (!box.current) return
    const watch = new ResizeObserver(() => place.current())
    watch.observe(box.current)
    return () => watch.disconnect()
  }, [])
  // Keep the marker in view: scroll when it leaves the middle of the screen. Also after the page turns or the
  // font size changes (both move every word), not only when the marker moves.
  useEffect(() => {
    if (at == null) return
    const el = document.querySelector(`[data-w="${at}"]`) ??
      (current != null ? document.querySelector(`[data-w="${current}"]`) : null) // the next word may be on the next page
    if (!el) return
    const view = document.fullscreenElement?.getBoundingClientRect() ?? { top: 0, bottom: window.innerHeight }
    const r = el.getBoundingClientRect()
    const h = view.bottom - view.top
    if (r.top < view.top + 0.2 * h || r.bottom > view.bottom - 0.3 * h) el.scrollIntoView({ block: 'center', behavior: 'smooth' })
  }, [at, current, fontRem, range[0]])

  const extrasAfter = new Map<number, Extra[]>()
  if (mode === 'memorize') for (const x of extras) extrasAfter.set(x.after, [...(extrasAfter.get(x.after) ?? []), x])
  // A page may hold the end of one surah and the start of the next: a title where a surah starts, the
  // basmala on its own centred line, then the ayahs.
  const blocks: ReactNode[] = []
  let look = ''
  let line: ReactNode[] = []
  let basmalaLine = false
  const flush = () => {
    if (line.length) blocks.push(<p key={`p${blocks.length}`} className={basmalaLine ? 'text-center' : undefined}>{line}</p>)
    line = []
  }
  for (let w = range[0]; w <= range[1]; w++) {
    const [text, sura, ayah] = quran.words[w]
    if (w === 0 || quran.words[w - 1][1] !== sura) {
      flush()
      blocks.push(
        <h3 key={`h${w}`} className="my-3 rounded-xl bg-emerald-50 py-1 text-center font-sans text-lg font-bold leading-normal text-emerald-800">
          سورة {quran.surahs[sura - 1][1]}
        </h3>,
      )
    }
    if ((ayah === 0) !== basmalaLine) {
      flush()
      basmalaLine = ayah === 0
    }
    const v = verdicts.get(w) ?? (ayah === 0 && basmalaHeard ? { w, v: 'ok' as const, t0: 0, t1: 0 } : undefined)
    // The basmala is never hidden: it is not part of what is memorised.
    const hide = hidden && ayah !== 0
    if (w === at) look = lookOf(v, mode, hide, said.has(w), next != null)
    line.push(<Word key={w} w={w} text={text} cls={classOf(v, w === at, mode, hide, said.has(w))} onWord={onWord} />)
    for (const [i, x] of (extrasAfter.get(w) ?? []).entries())
      line.push(
        <button key={`x${w}-${i}`} onClick={() => onExtra(x)} title="كلمة زائدة"
          className="mx-1 align-middle rounded-full bg-orange-500 px-2 text-base font-sans text-white">+</button>,
      )
    const last = w === range[1] || quran.words[w + 1][2] !== ayah
    if (ayah && last) line.push(<span key={`m${w}`} className="text-emerald-700"> {quran.markers[`${sura}:${ayah}`]} </span>)
    else line.push(' ')
  }
  flush()
  return (
    <div ref={box} className="quran-text relative isolate" dir="rtl" style={{ fontSize: `${fontRem}rem` }}>
      <div ref={glider} aria-hidden className={'pointer-events-none invisible absolute -z-10 rounded-[0.35rem] ' + look} />
      {blocks}
    </div>
  )
}
