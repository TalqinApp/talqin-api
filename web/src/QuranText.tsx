// One Mushaf page of text, each word coloured by what was heard.
import { memo, useEffect, type ReactNode } from 'react'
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

function classOf(v: WordVerdict | undefined, here: boolean, mode: Mode, hidden: boolean, said: boolean, guess: boolean) {
  if (mode !== 'memorize') {
    const marker = guess ? 'bg-amber-100 text-gray-900 outline-dashed outline-1 outline-amber-400' : 'bg-amber-200 text-gray-900'
    return (here ? marker : v ? 'text-emerald-800 hover:bg-gray-100' : 'text-gray-900 hover:bg-gray-100') + ' cursor-pointer'
  }
  if (v) return STYLE[v.v] + (here ? ' ring-2 ring-amber-400' : '') // said again: the marker on a word already judged
  if (said) return here ? 'bg-amber-100 text-gray-900' : 'text-gray-800' // heard just now; its verdict comes at the pause
  if (hidden) return here ? 'bg-amber-200 text-transparent animate-pulse select-none' : 'bg-gray-200 text-transparent select-none'
  return here ? 'bg-amber-100 text-gray-500' : 'text-gray-400'
}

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
    line.push(<Word key={w} w={w} text={text} cls={classOf(v, w === at, mode, hidden && ayah !== 0, said.has(w), next != null)} onWord={onWord} />)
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
    <div className="quran-text" dir="rtl" style={{ fontSize: `${fontRem}rem` }}>
      {blocks}
    </div>
  )
}
