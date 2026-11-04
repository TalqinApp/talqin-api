// The page: recite from memory with mistakes shown, follow a recitation, or find an ayah by reciting it.
import { memo, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import {
  BookIcon, CheckIcon, ExpandIcon, EyeOffIcon, InfoIcon, Logo, MicIcon, NextIcon, PrevIcon,
  SearchIcon, ShrinkIcon, StopIcon, UploadIcon,
} from './icons'
import { wavFile } from './audio'
import { hideLoader } from './loader'
import MistakePopup, { type Popup } from './MistakePopup'
import PlayButtons from './PlayButtons'
import QuranText from './QuranText'
import { device, useDevice, type StreamInfo } from './tracker/device'
import type { Extra, Mode, Piece, QuranData, Verdict, WordVerdict } from './types'
import { useRecitation } from './useRecitation'

// Only memorize checks mistakes; the other two only follow the place, which is faster.
const TABS: { mode: Mode; label: string; short: string; help: string; note: string; Icon: (p: { className?: string }) => JSX.Element }[] = [
  { mode: 'memorize', label: 'التسميع وكشف الأخطاء', short: 'التسميع', help: 'اتلُ من حفظك: تظهر كل كلمة عند تلاوتها، ملوّنةً إن كان فيها خطأ.',
    note: 'يكشف الأخطاء في الحروف والتشكيل، والكلمات المتروكة والزائدة.', Icon: EyeOffIcon },
  { mode: 'track', label: 'تتبّع التلاوة', short: 'تتبّع', help: 'اتلُ من أي موضع (أو ارفع ملفًا) وسيتبعك النص كلمةً كلمة.',
    note: 'تتبّع فقط، دون كشف الأخطاء، لذا هو أسرع.', Icon: BookIcon },
  { mode: 'find', label: 'ابحث عن آية', short: 'ابحث', help: 'اتلُ آيةً أو بضع كلمات، ويُحدَّد موضعها من المصحف ثم يتبعك النص منه.',
    note: 'دون كشف الأخطاء.', Icon: SearchIcon },
]
const COUNTS: [Verdict, string, string][] = [
  ['ok', 'صحيحة', 'bg-emerald-50 text-emerald-800 ring-emerald-200'],
  ['tashkeel', 'تشكيل', 'bg-red-50 text-red-700 ring-red-200'],
  ['letter', 'حرف', 'bg-red-100 text-red-900 ring-red-300'],
  ['missing', 'متروكة', 'bg-gray-100 text-gray-600 ring-gray-200'],
  ['unsure', 'غير متأكد', 'bg-amber-50 text-amber-900 ring-amber-200'],
]
const STATUS = {
  idle: ['جاهز', 'bg-gray-400'],
  mic: ['يستمع…', 'bg-red-500 animate-pulse'],
  file: ['يحلّل الملف…', 'bg-amber-500 animate-pulse'],
  finishing: ['ينهي آخر مقطع…', 'bg-amber-500 animate-pulse'],
}
const debugPage = new URLSearchParams(location.search).has('debug') // ?debug: tools for looking into a problem
const TOOL = 'inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm transition hover:bg-white disabled:opacity-40'

function Empty({ icon, text }: { icon: ReactNode; text: string }) {
  return (
    <div className="flex flex-col items-center gap-3 py-12 text-center">
      <span className="flex h-14 w-14 items-center justify-center rounded-2xl bg-emerald-50 text-emerald-700">{icon}</span>
      <p className="text-gray-500">{text}</p>
    </div>
  )
}

// What the model heard in each piece. Drawn again only when a piece comes in, not on every update of the page
// (a long recitation has hundreds of pieces, and the page updates ten times a second while a file plays).
const PieceList = memo(function PieceList(props: { pieces: Piece[]; quran: QuranData; clip: (t0: number, t1: number) => Float32Array }) {
  const { pieces, quran, clip } = props
  const name = (s: number) => quran.surahs[s - 1][1]
  return (
    <details className="card group p-4 text-sm sm:p-5">
      <summary className="flex cursor-pointer list-none items-center justify-between font-bold text-gray-700">
        <span>ما سمعه النموذج في كل مقطع <span className="font-normal text-gray-400">({pieces.length})</span></span>
        <NextIcon className="h-4 w-4 text-gray-400 transition group-open:-rotate-90" />
      </summary>
      <ul className="mt-3 divide-y divide-gray-100">
        {pieces.map((p, i) => (
          <li key={i} className="flex items-center gap-3 py-2">
            <span className="w-14 shrink-0"><PlayButtons id={`piece-${i}`} clip={() => clip(p.t0, p.t1)} /></span>
            <span className="w-24 shrink-0 text-gray-400" dir="ltr">{p.t0.toFixed(1)}–{p.t1.toFixed(1)}s</span>
            <span className="w-40 shrink-0 text-gray-600">
              {p.special === 'istiadha' ? 'استعاذة' : p.special === 'basmala' ? 'بسملة' : ''}
              {p.w0 != null ? ` ${name(quran.words[p.w0][1])} ${quran.words[p.w0][2]}–${quran.words[p.w1!][2]}` : p.special ? '' : ' ؟'}
            </span>
            <span className="text-gray-800">{p.heard}</span>
          </li>
        ))}
      </ul>
    </details>
  )
})

export default function App() {
  const [quran, setQuran] = useState<QuranData | null>(null)
  const [info, setInfo] = useState<{ model: string; device: string; int8: boolean; stream: StreamInfo | null } | null>(null)
  const [mode, setMode] = useState<Mode>('memorize')
  const [sura, setSura] = useState(0) // 0: found from the recitation
  const [ayah, setAyah] = useState(1)
  const [hideText, setHideText] = useState(false)
  const [popup, setPopup] = useState<Popup | null>(null)
  const [clock, setClock] = useState(Infinity) // file playback position: results show as the audio reaches them
  const [showAll, setShowAll] = useState(false) // file: show every result now, wherever the audio is
  const [manualPage, setManualPage] = useState<number | null>(null) // a page turned by hand
  const [fontRem, setFontRem] = useState(() => {
    try {
      return Number(localStorage.getItem('quranFont')) || 2
    } catch {
      return 2
    }
  })
  const audio = useRef<HTMLAudioElement>(null)
  // The text section goes full screen; the mistake popup is drawn inside it so it still shows there.
  const textBox = useRef<HTMLElement>(null)
  const [fullscreen, setFullscreen] = useState(false)
  useEffect(() => {
    const onChange = () => setFullscreen(!!document.fullscreenElement)
    document.addEventListener('fullscreenchange', onChange)
    return () => document.removeEventListener('fullscreenchange', onChange)
  }, [])
  const r = useRecitation()
  const local = useDevice() // the streaming model on this device: following the reciter here instead of on the server

  useEffect(() => {
    fetch('/api/quran').then((res) => res.json()).then(setQuran)
    fetch('/api/info').then((res) => res.json()).then(setInfo)
  }, [])
  useEffect(() => {
    if (quran) hideLoader()
  }, [quran])
  // Once the page is up: get the device's model ready in the background (downloaded once, then kept by the browser).
  useEffect(() => {
    if (info && quran) device.prepare(info.stream, quran)
  }, [info, quran])

  useEffect(() => {
    try {
      localStorage.setItem('quranFont', String(fontRem))
    } catch {
      // private window: the size just is not remembered
    }
  }, [fontRem])

  const index = useMemo(() => {
    const first = new Map<string, number>()
    const page = new Map<number, [number, number]>() // Mushaf page -> its first and last word
    const pageOf = (s: number, a: number) => quran!.pages[`${s}:${a || 1}`] // a basmala is on its surah's page
    quran?.words.forEach(([, s, a], w) => {
      if (!first.has(`${s}:${a}`)) first.set(`${s}:${a}`, w)
      const p = pageOf(s, a)[0]
      page.set(p, [page.get(p)?.[0] ?? w, w])
    })
    return { first, page, pageOf: (w: number) => pageOf(quran!.words[w][1], quran!.words[w][2]) }
  }, [quran])

  // Found by reciting (find tab): follow on from there.
  useEffect(() => {
    if (r.found != null && mode === 'find') setMode('track')
  }, [r.found]) // eslint-disable-line react-hooks/exhaustive-deps

  // A file plays while its results come in; words show when the audio reaches them.
  useEffect(() => {
    const a = audio.current
    setShowAll(false)
    if (!r.fileUrl || !a) {
      setClock(Infinity)
      return
    }
    setClock(0)
    let raf = 0
    const tick = () => {
      setClock(Math.floor(a.currentTime * 10) / 10)
      raf = requestAnimationFrame(tick)
    }
    const onPlay = () => (raf = requestAnimationFrame(tick))
    const onStop = () => {
      cancelAnimationFrame(raf)
      setClock(a.ended ? Infinity : a.currentTime)
    }
    a.addEventListener('play', onPlay)
    a.addEventListener('pause', onStop)
    a.addEventListener('seeked', onStop)
    a.addEventListener('ended', onStop)
    void a.play().catch(() => undefined)
    return () => {
      cancelAnimationFrame(raf)
      a.removeEventListener('play', onPlay)
      a.removeEventListener('pause', onStop)
      a.removeEventListener('seeked', onStop)
      a.removeEventListener('ended', onStop)
    }
  }, [r.fileUrl])

  const shown = useMemo(() => {
    if (clock === Infinity || showAll) return { verdicts: r.verdicts, extras: r.extras, current: r.current }
    const verdicts = new Map<number, WordVerdict>()
    let current: number | null = null
    for (const [w, v] of r.verdicts)
      if (v.t0 <= clock) {
        verdicts.set(w, v)
        if (v.v !== 'missing' && (current == null || v.t0 >= r.verdicts.get(current)!.t0)) current = w
      }
    return { verdicts, extras: r.extras.filter((x) => x.t0 <= clock), current }
  }, [clock, showAll, r.verdicts, r.extras, r.current])

  const startWord = () => {
    if (mode === 'find' || !sura) return null
    const basmala = ayah === 1 ? index.first.get(`${sura}:0`) : undefined
    return basmala ?? index.first.get(`${sura}:${ayah}`) ?? null
  }

  // Not placed yet and no start chosen: show the most likely place meanwhile (marked as a guess).
  const guess = shown.current == null && r.found == null && !sura ? r.candidates[0] ?? null : null
  // Where the reciter is. Before a word is heard, `current` is the word before the chosen start (on the page
  // before it, or -1 at the first word of the Quran), so the start itself is where they are. Following, as the
  // voice comes back after a pause, the word they are probably starting (`next`) until the model hears it.
  const heard = (w: number) => shown.verdicts.has(w) || r.said.has(w)
  const at = r.next != null ? r.next : shown.current == null || !quran ? null
    : heard(shown.current) ? shown.current : Math.min(shown.current + 1, quran.words.length - 1)
  const where = at ?? r.found ?? (sura ? index.first.get(`${sura}:${ayah}`) : undefined) ?? guess?.w0
  const followPage = where != null && quran ? index.pageOf(where)[0] : null // the page turns as you recite
  useEffect(() => setManualPage(null), [followPage])
  const page = manualPage ?? followPage
  /** Show the page of a chosen start (the selectors only change while nothing is being recited). */
  const goTo = (s: number, a: number) => {
    const w = s ? index.first.get(`${s}:${a}`) : undefined
    if (w != null) setManualPage(index.pageOf(w)[0])
  }
  const place = at != null && quran ? quran.words[at] : null

  // Stable click handlers, so the thousands of words of a long surah do not all re-render on every update.
  const verdictsNow = useRef(shown.verdicts)
  verdictsNow.current = shown.verdicts
  const { seek } = r
  const onWord = useCallback(
    (w: number) => {
      if (!quran) return
      if (mode !== 'memorize') return seek(w) // "I am here": follow on from this word
      const v = verdictsNow.current.get(w)
      if (v) setPopup({ kind: 'word', v, text: quran.words[w][0] }) // correct words too: to hear how you said them
    },
    [quran, mode, seek],
  )
  const onExtra = useCallback((x: Extra) => setPopup({ kind: 'extra', x }), [])

  if (!quran) return null // the logo loader covers the page meanwhile
  const name = (s: number) => quran.surahs[s - 1][1]
  const busy = r.status !== 'idle'
  const counts = new Map<Verdict, number>()
  for (const v of shown.verdicts.values()) counts.set(v.v, (counts.get(v.v) ?? 0) + 1)
  const tab = TABS.find((t) => t.mode === mode)!
  const [statusText, statusDot] = STATUS[r.status]
  const startButton = (size: string) =>
    r.status === 'mic' ? (
      <button onClick={r.stop} className={`btn-danger ${size}`}><StopIcon className="h-4 w-4" /> إيقاف</button>
    ) : (
      <button onClick={() => r.start(startWord(), mode === 'memorize')} disabled={busy} className={`btn-primary ${size}`}><MicIcon /> ابدأ التلاوة</button>
    )
  // Shown in the record bar at the bottom, and again in the bar of the full-screen text (where the rest is hidden).
  const pills = (
    <>
      <span className="inline-flex items-center gap-2 rounded-full bg-gray-100 px-3 py-1.5 text-gray-700">
        <span className={`h-2 w-2 rounded-full ${statusDot}`} />
        {statusText}
      </span>
      {busy && r.tracking && (
        <span className="rounded-full bg-gray-100 px-3 py-1.5 text-gray-600"
          title={r.tracking === 'device' ? 'يتابع جهازك موضع التلاوة بنفسه' : 'يتابع الخادم موضع التلاوة'}>
          التتبّع: {r.tracking === 'device' ? 'جهازك' : 'الخادم'}
        </span>
      )}
      {place && (
        <span className="rounded-full bg-emerald-50 px-3 py-1.5 font-bold text-emerald-800">
          سورة {name(place[1])} · {place[2] ? `الآية ${place[2]}` : 'البسملة'} · صفحة {index.pageOf(at!)[0]}
        </span>
      )}
    </>
  )
  const error = r.error && (
    <p className="flex items-center gap-2 rounded-xl bg-red-50 p-3 text-sm text-red-700">
      <InfoIcon className="h-4 w-4 shrink-0" />
      {r.error}
    </p>
  )
  const canFullscreen = document.fullscreenEnabled // not on iPhones
  const toggleFullscreen = () => (fullscreen ? document.exitFullscreen() : textBox.current?.requestFullscreen())

  return (
    <div className="min-h-screen" dir="rtl">
      <header className="border-b border-emerald-100/60 bg-white/85 backdrop-blur-xl">
        <div className="mx-auto flex h-16 max-w-5xl items-center justify-between gap-3 px-4">
          <div className="flex items-center gap-2.5">
            <span className="flex h-10 w-10 items-center justify-center rounded-2xl bg-emerald-700 text-white shadow-lg shadow-emerald-900/15 ring-1 ring-emerald-500/20">
              <Logo className="h-6 w-6" />
            </span>
            <div className="leading-tight">
              <p className="text-xl font-bold tracking-tight text-emerald-700">تلقين</p>
              <p className="text-xs text-gray-500">مختبر التلاوة · رواية ورش</p>
            </div>
          </div>
          {info && (
            <span className="flex items-center gap-2 rounded-full border border-emerald-100 bg-emerald-50/60 px-3 py-1.5 text-xs text-emerald-900"
              dir="ltr" title="يعمل النموذج على جهازك">
              <span className="h-2 w-2 rounded-full bg-emerald-500" />
              <span className="hidden sm:inline">{info.model}</span>
              <span className="rounded-full bg-white px-1.5 py-0.5 font-bold text-emerald-700">{info.device === 'cuda' ? 'GPU' : info.int8 ? 'CPU · int8' : 'CPU'}</span>
              {local.kind === 'loading' && (
                <span className="rounded-full bg-white px-1.5 py-0.5 text-emerald-700" dir="rtl" title="نموذج صغير يتابع التلاوة على جهازك، يُنزَّل مرة واحدة">
                  تجهيز التتبّع على جهازك {Math.round((100 * local.loaded) / Math.max(local.total, 1))}%
                </span>
              )}
              {local.kind === 'ready' && (
                <span className="rounded-full bg-white px-1.5 py-0.5 text-emerald-700" dir="rtl"
                  title={`يتابع جهازك موضع التلاوة بنفسه (${local.speed.toFixed(1)}× أسرع من التلاوة)`}>
                  التتبّع على جهازك
                </span>
              )}
            </span>
          )}
        </div>
      </header>

      <main className="mx-auto max-w-5xl space-y-4 p-4">
        <nav className="card grid grid-cols-3 gap-1 p-1.5">
          {TABS.map((t) => (
            // Locked while reciting: the server was told at the start whether to check mistakes.
            <button key={t.mode} onClick={() => setMode(t.mode)} disabled={busy && mode !== t.mode}
              className={`flex items-center justify-center gap-2 rounded-xl px-2 py-2.5 text-sm font-bold transition disabled:cursor-not-allowed disabled:opacity-40 sm:text-base ${
                mode === t.mode
                  ? 'bg-emerald-700 text-white shadow-[0_8px_16px_-10px_rgba(4,120,87,0.9)]'
                  : 'text-gray-600 hover:bg-emerald-50 hover:text-emerald-800'
              }`}>
              <t.Icon className="hidden h-5 w-5 sm:block" />
              <span className="sm:hidden">{t.short}</span>
              <span className="hidden sm:inline">{t.label}</span>
            </button>
          ))}
        </nav>

        <section className="card space-y-4 p-4 sm:p-5">
          <p className="flex items-start gap-2 text-sm text-gray-600">
            <InfoIcon className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
            <span>{tab.help} <b className="text-gray-800">{tab.note}</b></span>
          </p>
          <div className="flex gap-3 rounded-2xl border border-amber-200 bg-amber-50 p-3 text-sm leading-relaxed text-amber-900 sm:p-4">
            <InfoIcon className="mt-1 h-5 w-5 shrink-0 text-amber-600" />
            <div className="space-y-1">
              <p className="text-base font-bold">
                هذا التطبيق يعمل بالذكاء الاصطناعي وما زال في إصداراته الأولى وقد يخطئ، وهو للإعانة فقط ولا يجب الاعتماد عليه 100%
                أو تقديمه بديلاً عن معلّم متقن ومجاز.
              </p>
              {mode === 'memorize' && (
                <p>اضغط على الكلمة واستمع إلى تلاوتك لتتأكّد بنفسك.</p>
              )}
            </div>
          </div>
          {mode !== 'find' && (
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <label className="font-bold text-gray-700">البداية</label>
              <select value={sura} onChange={(e) => { setSura(Number(e.target.value)); setAyah(1); goTo(Number(e.target.value), 1) }} disabled={busy}
                className="rounded-xl border border-gray-200 bg-white px-3 py-2 focus:border-emerald-400 disabled:opacity-60">
                <option value={0}>تُحدَّد تلقائيًا من تلاوتك</option>
                {quran.surahs.map(([n, nm]) => <option key={n} value={n}>{n}. {nm}</option>)}
              </select>
              {sura > 0 && (
                <>
                  <label className="text-gray-600">الآية</label>
                  <input type="number" min={1} max={quran.surahs[sura - 1][2]} value={ayah} disabled={busy}
                    onChange={(e) => {
                      const a = Math.min(Math.max(1, Number(e.target.value) || 1), quran.surahs[sura - 1][2])
                      setAyah(a)
                      goTo(sura, a)
                    }}
                    className="w-20 rounded-xl border border-gray-200 px-3 py-2 focus:border-emerald-400 disabled:opacity-60" />
                </>
              )}
            </div>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <label className={`btn-soft cursor-pointer px-5 py-2.5 text-base ${busy ? 'pointer-events-none opacity-40' : ''}`}>
              <UploadIcon /> ملف صوتي
              <input type="file" accept="audio/*" className="hidden"
                onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ''; if (f) void r.start(startWord(), mode === 'memorize', f) }} />
            </label>
            {mode !== 'find' && canFullscreen && (
              <button onClick={toggleFullscreen} className="btn-soft px-5 py-2.5 text-base"><ExpandIcon className="h-4 w-4" /> ملء الشاشة</button>
            )}
          </div>
          {r.fileUrl && (
            <div className="flex flex-wrap items-center gap-2">
              <audio ref={audio} src={r.fileUrl} controls className="h-10 flex-1" />
              {clock !== Infinity && !showAll && (
                <button onClick={() => { audio.current?.pause(); setShowAll(true) }} className="btn-soft">عرض كل النتائج</button>
              )}
            </div>
          )}
        </section>

        {mode === 'find' ? (
          <section className="card space-y-3 p-4 sm:p-5">
            {r.candidates.length === 0 ? (
              <Empty icon={<SearchIcon className="h-7 w-7" />}
                text={busy ? 'اتلُ بضع كلمات…' : 'اضغط «ابدأ التلاوة» ثم اتلُ آية أو بضع كلمات.'} />
            ) : (
              <>
                <p className="text-sm text-gray-600">المواضع المحتملة (اضغط على الموضع الصحيح لمتابعة التلاوة منه):</p>
                {r.candidates.map((c) => (
                  <button key={`${c.w0}-${c.w1}`} onClick={() => { r.seek(c.w1 + 1); setMode('track') }}
                    className="block w-full rounded-2xl border border-gray-200 p-4 text-right transition hover:border-emerald-300 hover:bg-emerald-50/50">
                    <div className="flex items-center justify-between text-sm">
                      <span className="font-bold text-emerald-800">
                        سورة {name(c.sura)} · {c.ayah ? `الآية ${c.ayah}${c.ayah_end !== c.ayah ? `–${c.ayah_end}` : ''}` : 'البسملة'}
                      </span>
                      <span className="rounded-full bg-gray-100 px-2 py-0.5 text-xs text-gray-600">{Math.round(c.score * 100)}%</span>
                    </div>
                    <p className="mt-1 font-quran text-2xl leading-loose">
                      {quran.words.slice(c.w0, Math.min(c.w1, c.w0 + 14) + 1).map((x) => x[0]).join(' ')}
                    </p>
                  </button>
                ))}
              </>
            )}
          </section>
        ) : (
          <section ref={textBox} className={`card space-y-3 p-4 sm:p-5 ${fullscreen ? 'overflow-y-auto rounded-none' : ''}`}>
            {/* Full screen: the bar stays at the top, over the section's padding too, while the text scrolls. */}
            <div className={`flex flex-wrap items-center gap-2 ${fullscreen ? 'sticky -top-4 z-10 -mx-4 -mt-4 border-b border-gray-100 bg-white/95 px-4 pb-3 pt-4 backdrop-blur sm:-top-5 sm:-mx-5 sm:-mt-5 sm:px-5 sm:pt-5' : ''}`}>
              {fullscreen && startButton('px-4 py-2')}
              {fullscreen && <span className="flex flex-wrap items-center gap-2 text-sm">{pills}</span>}
              {mode === 'memorize' && (
                <label className="flex cursor-pointer select-none items-center gap-2.5 rounded-xl bg-emerald-50 px-3 py-2 text-base font-bold text-emerald-900 ring-1 ring-emerald-100">
                  <input type="checkbox" checked={hideText} onChange={(e) => setHideText(e.target.checked)} className="peer sr-only" />
                  <span className="relative h-6 w-11 shrink-0 rounded-full bg-gray-300 transition after:absolute after:right-0.5 after:top-0.5 after:h-5 after:w-5 after:rounded-full after:bg-white after:shadow after:transition peer-checked:bg-emerald-600 peer-checked:after:-translate-x-5 peer-focus-visible:ring-2 peer-focus-visible:ring-emerald-400" />
                  إخفاء النص
                </label>
              )}
              <span className="mr-auto inline-flex items-center rounded-xl bg-gray-100 p-0.5">
                <button onClick={() => setFontRem((f) => Math.max(1.25, f - 0.25))} title="تصغير الخط" className={TOOL}>A−</button>
                <button onClick={() => setFontRem((f) => Math.min(4, f + 0.25))} title="تكبير الخط" className={`${TOOL} font-bold`}>A+</button>
                {canFullscreen && (
                  <button onClick={toggleFullscreen} title={fullscreen ? 'الخروج من ملء الشاشة' : 'ملء الشاشة'} className={TOOL}>
                    {fullscreen ? <ShrinkIcon className="h-4 w-4" /> : <ExpandIcon className="h-4 w-4" />}
                    <span className="hidden sm:inline">{fullscreen ? 'خروج' : 'ملء الشاشة'}</span>
                  </button>
                )}
              </span>
              {fullscreen && error && <div className="w-full">{error}</div>}
            </div>
            {popup && <MistakePopup popup={popup} clip={r.clip} onClose={() => setPopup(null)} />}
            {r.found != null && (
              <p className="flex items-center gap-2 rounded-xl bg-emerald-50 p-3 text-sm text-emerald-800">
                <CheckIcon className="h-4 w-4 shrink-0" />
                تعرّفنا على الموضع: سورة {name(quran.words[r.found][1])} · الآية {quran.words[r.found][2] || 1}
              </p>
            )}
            {guess && (
              <p className="flex items-center gap-2 rounded-xl bg-amber-50 p-3 text-sm text-amber-800">
                <SearchIcon className="h-4 w-4 shrink-0" />
                <span>
                  الموضع المحتمل: سورة {name(guess.sura)} · {guess.ayah ? `الآية ${guess.ayah}` : 'البسملة'} ({Math.round(guess.score * 100)}%)،
                  لم يتأكد بعد، استمر في التلاوة…
                </span>
              </p>
            )}
            {r.pieces.some((p) => p.special) && (
              <div className="flex gap-2 text-sm">
                {r.pieces.some((p) => p.special === 'istiadha') && (
                  <span className="inline-flex items-center gap-1.5 rounded-full bg-emerald-50 px-3 py-1 text-emerald-800"><CheckIcon className="h-3.5 w-3.5" /> الاستعاذة</span>
                )}
                {r.pieces.some((p) => p.special === 'basmala') && (
                  <span className="inline-flex items-center gap-1.5 rounded-full bg-emerald-50 px-3 py-1 text-emerald-800"><CheckIcon className="h-3.5 w-3.5" /> البسملة</span>
                )}
              </div>
            )}
            {mode === 'memorize' && (
              <div className="flex flex-wrap items-center gap-2 text-sm">
                {COUNTS.map(([v, label, cls]) => (
                  <span key={v} className={`rounded-full px-3 py-1 ring-1 ${cls}`}>{label} <b>{counts.get(v) ?? 0}</b></span>
                ))}
                <span className="rounded-full bg-orange-50 px-3 py-1 text-orange-800 ring-1 ring-orange-200">زائدة <b>{shown.extras.length}</b></span>
                <span className="mr-auto text-xs text-gray-500">اضغط على كلمة لتسمع تلاوتك لها، وعلى الملوّنة لترى تفاصيل الخطأ</span>
              </div>
            )}
            {page ? (
              <>
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-gray-100 pb-3 text-sm">
                  <button onClick={() => setManualPage(Math.max(1, page - 1))} disabled={page === 1} className="btn-soft">
                    <PrevIcon className="h-4 w-4" /> السابقة
                  </button>
                  <span className="flex-1 text-center font-bold text-emerald-800">
                    صفحة {page}
                    <span className="font-normal text-gray-500">
                      {' '}· الجزء {index.pageOf(index.page.get(page)![0])[1]} · سورة {name(quran.words[index.page.get(page)![0]][1])}
                    </span>
                  </span>
                  <button onClick={() => setManualPage(Math.min(604, page + 1))} disabled={page === 604} className="btn-soft">
                    التالية <NextIcon className="h-4 w-4" />
                  </button>
                </div>
                {manualPage != null && followPage != null && manualPage !== followPage && (
                  <button onClick={() => setManualPage(null)} className="w-full rounded-xl bg-amber-50 py-2 text-sm text-amber-800 transition hover:bg-amber-100">
                    العودة إلى موضع التلاوة (صفحة {followPage})
                  </button>
                )}
                <QuranText quran={quran} range={index.page.get(page)!} verdicts={shown.verdicts} extras={shown.extras}
                  current={shown.current} next={r.next} said={r.said} mode={mode} hidden={mode === 'memorize' && hideText}
                  basmalaHeard={r.pieces.some((p) => p.special === 'basmala' && (showAll || p.t0 <= clock))}
                  fontRem={fontRem} onWord={onWord} onExtra={onExtra} />
              </>
            ) : (
              <Empty icon={<BookIcon className="h-7 w-7" />}
                text={r.candidates.length ? 'لم يتحدد الموضع بعد، استمر في التلاوة…' : 'ابدأ التلاوة وسيظهر النص هنا.'} />
            )}
          </section>
        )}

        {r.pieces.length > 0 && <PieceList pieces={r.pieces} quran={quran} clip={r.clip} />}
      </main>

      <footer className="px-4 pb-36 pt-2 text-center text-xs text-gray-400">
        يعمل كل شيء على جهازك: لا يُرسَل صوتك إلى أي خادم خارجي.
      </footer>

      {/* Record / stop, always at hand at the bottom of the screen; the page ends with room for it, so it never
          hides the last lines. In full screen the text's own top bar has them instead. */}
      <div className="pointer-events-none fixed inset-x-0 bottom-0 z-40 px-4 pb-4">
        {error && <div className="pointer-events-auto mx-auto mb-2 w-fit max-w-full">{error}</div>}
        <div className="pointer-events-auto mx-auto flex w-fit max-w-full flex-wrap items-center justify-center gap-2 rounded-2xl border border-emerald-100 bg-white/90 p-2 shadow-xl shadow-emerald-900/10 backdrop-blur">
          {startButton('px-6 py-3 text-base')}
          {debugPage && !busy && r.pieces.length > 0 && (
            <button className="btn-soft px-4 py-3 text-sm" title="للتجربة: تسجيل آخر تلاوة بصيغة WAV"
              onClick={() => {
                const a = document.createElement('a')
                a.href = URL.createObjectURL(wavFile(r.clip(0, 1e9)))
                a.download = `talqin-${new Date().toISOString().slice(0, 19).replace(/:/g, '-')}.wav`
                a.click()
              }}>
              حفظ التسجيل
            </button>
          )}
          <span className="flex flex-wrap items-center justify-center gap-2 text-sm">{pills}</span>
        </div>
      </div>
    </div>
  )
}
