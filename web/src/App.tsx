// The page: follow a recitation, find an ayah by reciting it, or recite from memory with mistakes shown.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import MistakePopup, { type Popup } from './MistakePopup'
import PlayButtons from './PlayButtons'
import QuranText from './QuranText'
import type { Extra, Mode, QuranData, Verdict, WordVerdict } from './types'
import { useRecitation } from './useRecitation'

const TABS: [Mode, string, string][] = [
  ['track', 'تتبّع التلاوة', 'اتلُ من أي موضع (أو ارفع ملفًا) وسيتبعك النص كلمةً كلمة.'],
  ['find', 'ابحث عن آية', 'اتلُ آيةً أو بضع كلمات، ويُحدَّد موضعها من المصحف.'],
  ['memorize', 'التسميع وكشف الأخطاء', 'النص مخفي؛ تظهر كل كلمة عند تلاوتها، ملوّنةً إن كان فيها خطأ.'],
]
const COUNTS: [Verdict, string, string][] = [
  ['ok', 'صحيحة', 'bg-emerald-100 text-emerald-800'],
  ['tashkeel', 'تشكيل', 'bg-red-100 text-red-700'],
  ['letter', 'حرف', 'bg-red-200 text-red-900'],
  ['missing', 'متروكة', 'bg-gray-200 text-gray-600'],
  ['unsure', 'غير متأكد', 'bg-amber-100 text-amber-900'],
]

export default function App() {
  const [quran, setQuran] = useState<QuranData | null>(null)
  const [info, setInfo] = useState<{ model: string; device: string } | null>(null)
  const [mode, setMode] = useState<Mode>('track')
  const [sura, setSura] = useState(0) // 0: found from the recitation
  const [ayah, setAyah] = useState(1)
  const [showText, setShowText] = useState(false)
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

  useEffect(() => {
    fetch('/api/quran').then((res) => res.json()).then(setQuran)
    fetch('/api/info').then((res) => res.json()).then(setInfo)
  }, [])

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
  const where = shown.current ?? r.found ?? (sura ? index.first.get(`${sura}:${ayah}`) : undefined) ?? guess?.w0
  const followPage = where != null && quran ? index.pageOf(where)[0] : null // the page turns as you recite
  useEffect(() => setManualPage(null), [followPage])
  const page = manualPage ?? followPage
  /** Show the page of a chosen start (the selectors only change while nothing is being recited). */
  const goTo = (s: number, a: number) => {
    const w = s ? index.first.get(`${s}:${a}`) : undefined
    if (w != null) setManualPage(index.pageOf(w)[0])
  }
  const place = shown.current != null && quran ? quran.words[shown.current] : null

  // Stable click handlers, so the thousands of words of a long surah do not all re-render on every update.
  const verdictsNow = useRef(shown.verdicts)
  verdictsNow.current = shown.verdicts
  const { seek } = r
  const onWord = useCallback(
    (w: number) => {
      if (!quran) return
      if (mode !== 'memorize') return seek(w) // "I am here": follow on from this word
      const v = verdictsNow.current.get(w)
      if (v && v.v !== 'ok') setPopup({ kind: 'word', v, text: quran.words[w][0] })
    },
    [quran, mode, seek],
  )
  const onExtra = useCallback((x: Extra) => setPopup({ kind: 'extra', x }), [])

  if (!quran) return <p className="p-10 text-center text-gray-500">جارٍ تحميل المصحف…</p>
  const name = (s: number) => quran.surahs[s - 1][1]
  const busy = r.status !== 'idle'
  const counts = new Map<Verdict, number>()
  for (const v of shown.verdicts.values()) counts.set(v.v, (counts.get(v.v) ?? 0) + 1)

  return (
    <div className="min-h-screen" dir="rtl">
      <header className="border-b bg-white">
        <div className="mx-auto flex max-w-5xl items-center justify-between px-4 py-3">
          <h1 className="text-xl font-bold text-emerald-800">تلقين · مختبر التلاوة</h1>
          {info && (
            <span className="rounded-full bg-gray-100 px-3 py-1 text-xs text-gray-600" dir="ltr">
              {info.model} · {info.device === 'cuda' ? 'GPU' : 'CPU'}
            </span>
          )}
        </div>
      </header>

      <main className="mx-auto max-w-5xl space-y-4 p-4">
        <nav className="grid grid-cols-3 gap-2">
          {TABS.map(([m, label]) => (
            <button key={m} onClick={() => setMode(m)}
              className={`rounded-xl px-3 py-3 text-sm font-bold sm:text-base ${mode === m ? 'bg-emerald-700 text-white' : 'bg-white text-gray-700 hover:bg-emerald-50'}`}>
              {label}
            </button>
          ))}
        </nav>

        <section className="space-y-3 rounded-2xl bg-white p-4 shadow-sm">
          <p className="text-sm text-gray-600">{TABS.find(([m]) => m === mode)![2]}</p>
          {mode !== 'find' && (
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <label className="text-gray-600">البداية:</label>
              <select value={sura} onChange={(e) => { setSura(Number(e.target.value)); setAyah(1); goTo(Number(e.target.value), 1) }} disabled={busy}
                className="rounded-lg border px-2 py-1.5">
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
                    className="w-20 rounded-lg border px-2 py-1.5" />
                </>
              )}
              {mode === 'memorize' && (
                <label className="mr-auto flex items-center gap-1.5 text-gray-600">
                  <input type="checkbox" checked={showText} onChange={(e) => setShowText(e.target.checked)} /> إظهار النص
                </label>
              )}
            </div>
          )}
          <div className="flex flex-wrap items-center gap-2">
            {r.status === 'mic' ? (
              <button onClick={r.stop} className="rounded-xl bg-red-600 px-5 py-2.5 font-bold text-white hover:bg-red-700">⏹ إيقاف</button>
            ) : (
              <button onClick={() => r.start(startWord())} disabled={busy}
                className="rounded-xl bg-emerald-600 px-5 py-2.5 font-bold text-white hover:bg-emerald-700 disabled:opacity-50">
                🎙️ ابدأ التلاوة
              </button>
            )}
            <label className={`cursor-pointer rounded-xl bg-gray-100 px-5 py-2.5 font-bold text-gray-700 hover:bg-gray-200 ${busy ? 'pointer-events-none opacity-50' : ''}`}>
              📁 ملف صوتي
              <input type="file" accept="audio/*" className="hidden"
                onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ''; if (f) void r.start(startWord(), f) }} />
            </label>
            <span className="mr-2 text-sm text-gray-600">
              {r.status === 'mic' && <span className="ml-1 inline-block h-2.5 w-2.5 animate-pulse rounded-full bg-red-500" />}
              {{ idle: 'جاهز', mic: 'يستمع…', file: 'يحلّل الملف…', finishing: 'ينهي آخر مقطع…' }[r.status]}
              {place && ` · سورة ${name(place[1])}${place[2] ? ` · الآية ${place[2]}` : ' · البسملة'} · صفحة ${index.pageOf(shown.current!)[0]}`}
            </span>
          </div>
          {r.fileUrl && (
            <div className="flex flex-wrap items-center gap-2">
              <audio ref={audio} src={r.fileUrl} controls className="h-10 flex-1" />
              {clock !== Infinity && !showAll && (
                <button onClick={() => { audio.current?.pause(); setShowAll(true) }} className="rounded-lg bg-gray-100 px-3 py-2 text-sm hover:bg-gray-200">
                  عرض كل النتائج
                </button>
              )}
            </div>
          )}
          {r.error && <p className="rounded-lg bg-red-50 p-2 text-sm text-red-700">{r.error}</p>}
        </section>

        {mode === 'find' ? (
          <section className="space-y-3 rounded-2xl bg-white p-4 shadow-sm">
            {r.candidates.length === 0 ? (
              <p className="py-10 text-center text-gray-500">{busy ? 'اتلُ بضع كلمات…' : 'اضغط «ابدأ التلاوة» ثم اتلُ آية أو بضع كلمات.'}</p>
            ) : (
              <>
                <p className="text-sm text-gray-600">المواضع المحتملة (اضغط على الموضع الصحيح لمتابعة التلاوة منه):</p>
                {r.candidates.map((c) => (
                  <button key={`${c.w0}-${c.w1}`} onClick={() => { r.seek(c.w1 + 1); setMode('track') }}
                    className="block w-full rounded-xl border p-3 text-right hover:bg-emerald-50">
                    <div className="flex items-center justify-between text-sm">
                      <span className="font-bold text-emerald-800">
                        سورة {name(c.sura)} · {c.ayah ? `الآية ${c.ayah}${c.ayah_end !== c.ayah ? `–${c.ayah_end}` : ''}` : 'البسملة'}
                      </span>
                      <span className="text-gray-500">{Math.round(c.score * 100)}%</span>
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
          <section ref={textBox} className={`space-y-3 bg-white p-4 shadow-sm ${fullscreen ? 'overflow-y-auto' : 'rounded-2xl'}`}>
            {popup && <MistakePopup popup={popup} clip={r.clip} onClose={() => setPopup(null)} />}
            {r.found != null && (
              <p className="rounded-lg bg-emerald-50 p-2 text-sm text-emerald-800">
                ✓ تعرّفنا على الموضع: سورة {name(quran.words[r.found][1])} · الآية {quran.words[r.found][2] || 1}
              </p>
            )}
            {guess && (
              <p className="rounded-lg bg-amber-50 p-2 text-sm text-amber-800">
                الموضع المحتمل: سورة {name(guess.sura)} · {guess.ayah ? `الآية ${guess.ayah}` : 'البسملة'} ({Math.round(guess.score * 100)}%)،
                لم يتأكد بعد، استمر في التلاوة…
              </p>
            )}
            {r.pieces.some((p) => p.special) && (
              <div className="flex gap-2 text-sm">
                {r.pieces.some((p) => p.special === 'istiadha') && <span className="rounded-full bg-emerald-50 px-3 py-1 text-emerald-800">✓ الاستعاذة</span>}
                {r.pieces.some((p) => p.special === 'basmala') && <span className="rounded-full bg-emerald-50 px-3 py-1 text-emerald-800">✓ البسملة</span>}
              </div>
            )}
            {mode === 'memorize' && (
              <div className="flex flex-wrap gap-2 text-sm">
                {COUNTS.map(([v, label, cls]) => (
                  <span key={v} className={`rounded-full px-3 py-1 ${cls}`}>{label}: {counts.get(v) ?? 0}</span>
                ))}
                <span className="rounded-full bg-orange-100 px-3 py-1 text-orange-800">زائدة: {shown.extras.length}</span>
                <span className="mr-auto self-center text-xs text-gray-500">اضغط على كلمة ملوّنة لترى التفاصيل وتسمع تلاوتك</span>
              </div>
            )}
            {page ? (
              <>
                <div className="flex flex-wrap items-center justify-between gap-2 border-b pb-2 text-sm">
                  <button onClick={() => setManualPage(Math.max(1, page - 1))} disabled={page === 1}
                    className="rounded-lg bg-gray-100 px-3 py-1.5 hover:bg-gray-200 disabled:opacity-40">→ السابقة</button>
                  <span className="font-bold text-emerald-800">
                    صفحة {page} · الجزء {index.pageOf(index.page.get(page)![0])[1]} · سورة {name(quran.words[index.page.get(page)![0]][1])}
                  </span>
                  <span className="flex items-center gap-1">
                    {fullscreen && (r.status === 'mic' ? (
                      <button onClick={r.stop} className="ml-2 rounded-lg bg-red-600 px-3 py-1.5 font-bold text-white hover:bg-red-700">⏹ إيقاف</button>
                    ) : (
                      <button onClick={() => r.start(startWord())} disabled={busy}
                        className="ml-2 rounded-lg bg-emerald-600 px-3 py-1.5 font-bold text-white hover:bg-emerald-700 disabled:opacity-50">🎙️ ابدأ</button>
                    ))}
                    {fullscreen && mode === 'memorize' && (
                      <button onClick={() => setShowText((s) => !s)} className="ml-2 rounded-lg bg-gray-100 px-3 py-1.5 hover:bg-gray-200">
                        {showText ? 'إخفاء النص' : 'إظهار النص'}
                      </button>
                    )}
                    <button onClick={() => setFontRem((f) => Math.max(1.25, f - 0.25))} title="تصغير الخط"
                      className="rounded-lg bg-gray-100 px-3 py-1.5 hover:bg-gray-200">A−</button>
                    <button onClick={() => setFontRem((f) => Math.min(4, f + 0.25))} title="تكبير الخط"
                      className="rounded-lg bg-gray-100 px-3 py-1.5 text-base font-bold hover:bg-gray-200">A+</button>
                    <button onClick={() => (fullscreen ? document.exitFullscreen() : textBox.current?.requestFullscreen())}
                      title={fullscreen ? 'الخروج من ملء الشاشة' : 'ملء الشاشة'}
                      className="rounded-lg bg-gray-100 px-3 py-1.5 hover:bg-gray-200">{fullscreen ? '⤡' : '⛶'}</button>
                    <button onClick={() => setManualPage(Math.min(604, page + 1))} disabled={page === 604}
                      className="mr-2 rounded-lg bg-gray-100 px-3 py-1.5 hover:bg-gray-200 disabled:opacity-40">التالية ←</button>
                  </span>
                </div>
                {manualPage != null && followPage != null && manualPage !== followPage && (
                  <button onClick={() => setManualPage(null)} className="w-full rounded-lg bg-amber-50 py-1.5 text-sm text-amber-800 hover:bg-amber-100">
                    العودة إلى موضع التلاوة (صفحة {followPage})
                  </button>
                )}
                <QuranText quran={quran} range={index.page.get(page)!} verdicts={shown.verdicts} extras={shown.extras}
                  current={shown.current} said={r.said} mode={mode} hidden={mode === 'memorize' && !showText}
                  basmalaHeard={r.pieces.some((p) => p.special === 'basmala' && (showAll || p.t0 <= clock))}
                  fontRem={fontRem} onWord={onWord} onExtra={onExtra} />
              </>
            ) : (
              <p className="py-10 text-center text-gray-500">
                {r.candidates.length ? 'لم يتحدد الموضع بعد، استمر في التلاوة…' : 'ابدأ التلاوة وسيظهر النص هنا.'}
              </p>
            )}
          </section>
        )}

        {r.pieces.length > 0 && (
          <details className="rounded-2xl bg-white p-4 text-sm shadow-sm">
            <summary className="cursor-pointer text-gray-600">ما سمعه النموذج في كل مقطع ({r.pieces.length})</summary>
            <ul className="mt-2 space-y-1">
              {r.pieces.map((p, i) => (
                <li key={i} className="flex gap-3">
                  <span className="w-14 shrink-0"><PlayButtons id={`piece-${i}`} clip={() => r.clip(p.t0, p.t1)} /></span>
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
        )}
      </main>
    </div>
  )
}
