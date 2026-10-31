// Tap a word: your own recitation of it, and for a mistake what was expected and what was heard.
import { useEffect } from 'react'
import { stop } from './audio'
import { CloseIcon, InfoIcon } from './icons'
import PlayButtons from './PlayButtons'
import type { Extra, Verdict, WordVerdict } from './types'

export type Popup = { kind: 'word'; v: WordVerdict; text: string } | { kind: 'extra'; x: Extra }

const LABEL: Record<Verdict, [string, string]> = {
  ok: ['صحيحة', ''],
  tashkeel: ['خطأ في التشكيل', 'الحروف صحيحة، لكن حركةً أو شدّةً أو مدًّا طبيعيًّا جاء مختلفًا.'],
  letter: ['خطأ في حرف', 'سُمع حرفٌ مختلف، أو نقص حرف، أو زاد.'],
  missing: ['كلمة متروكة', 'لم تُسمع هذه الكلمة في تلاوتك.'],
  unsure: ['غير متأكد', ''],
}

export default function MistakePopup(props: { popup: Popup; clip: (t0: number, t1: number) => Float32Array; onClose: () => void }) {
  const { popup, clip, onClose } = props
  useEffect(() => stop, []) // closing the popup stops what it was playing
  const v = popup.kind === 'word' ? popup.v : null
  const kind = v ? (v.v === 'unsure' ? v.kind ?? 'unsure' : v.v) : null
  const [title, help] = kind ? LABEL[kind] : ['كلمة زائدة', 'سُمع كلامٌ ليس في الآية بين كلمتين.']
  const t0 = v ? v.t0 : popup.kind === 'extra' ? popup.x.t0 : 0
  const t1 = v ? v.t1 : popup.kind === 'extra' ? popup.x.t1 : 0
  const exp = v?.exp || '—'
  const got = (v ? v.got : popup.kind === 'extra' ? popup.x.got : '') || '—'
  const ok = v?.v === 'ok' // nothing to compare: only your recitation
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-gray-900/40 p-4 backdrop-blur-sm" onClick={onClose}>
      <div className="relative max-h-[90vh] w-full max-w-md overflow-y-auto rounded-3xl bg-white p-6 shadow-2xl" dir="rtl" onClick={(e) => e.stopPropagation()}>
        <button onClick={onClose} title="إغلاق" className="absolute left-4 top-4 rounded-full p-1.5 text-gray-400 transition hover:bg-gray-100 hover:text-gray-700">
          <CloseIcon className="h-5 w-5" />
        </button>
        {popup.kind === 'word' && <p className="mb-2 text-center font-quran text-5xl leading-relaxed">{popup.text}</p>}
        <p className="text-center">
          <span className={`inline-block rounded-full px-4 py-1 text-lg font-bold ${
            ok ? 'bg-emerald-50 text-emerald-700' : kind === 'unsure' ? 'bg-amber-50 text-amber-800' : 'bg-red-50 text-red-700'}`}>{title}</span>
          {v?.v === 'unsure' && kind !== 'unsure' && <span className="mr-2 text-sm text-amber-700">(النموذج غير متأكد)</span>}
        </p>
        {v?.why ? (
          <p className="mt-3 flex gap-2 rounded-xl bg-sky-50 p-3 text-sm text-sky-900">
            <InfoIcon className="mt-0.5 h-4 w-4 shrink-0" />
            {v.why}
          </p>
        ) : (
          help && <p className="mt-2 text-center text-sm text-gray-600">{help}</p>
        )}
        {!ok && <div className="mt-5 grid grid-cols-2 gap-3 text-center">
          {popup.kind === 'word' && (
            <div className="rounded-2xl border border-emerald-100 bg-emerald-50 p-3">
              <p className="text-xs font-bold text-emerald-700">الصحيح</p>
              <p className="mt-1 text-2xl text-emerald-900">{exp}</p>
            </div>
          )}
          <div className={'rounded-2xl border border-red-100 bg-red-50 p-3 ' + (popup.kind === 'extra' ? 'col-span-2' : '')}>
            <p className="text-xs font-bold text-red-700">ما سُمع منك</p>
            <p className="mt-1 text-2xl text-red-900">{got}</p>
          </div>
        </div>}
        {v?.ways && v.ways.length > 1 && (
          <div className="mt-4 rounded-2xl border border-emerald-100 p-3">
            <p className="mb-2 text-sm font-bold text-emerald-800">القراءات الصحيحة لهذه الكلمة</p>
            <ul className="space-y-1.5">
              {v.ways.map((x) => (
                <li key={x.got + x.when} className="flex items-baseline justify-between gap-3">
                  <span className="shrink-0 text-xl text-emerald-900">{x.got}</span>
                  <span className="text-xs text-gray-600">{x.when}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
        {v?.conf != null && <p className="mt-3 text-center text-xs text-gray-500">ثقة النموذج: {v.conf}%</p>}
        {!ok && (
          <p className="mt-4 rounded-xl bg-amber-50 p-3 text-center text-sm text-amber-900">
            الكشف بالذكاء الاصطناعي وقد يخطئ: استمع إلى تلاوتك، فإن كنت مصيبًا فلا تعتدّ بهذا التنبيه.
          </p>
        )}
        <div className="mt-4 flex flex-wrap justify-center gap-2">
          {t1 > t0 && <PlayButtons id="popup-word" label="تلاوتك لهذه الكلمة" main clip={() => clip(t0 - 0.15, t1 + 0.1)} />}
          {v?.piece && <PlayButtons id="popup-piece" label="المقطع كاملًا" clip={() => clip(v.piece![0], v.piece![1])} />}
        </div>
      </div>
    </div>
  )
}
