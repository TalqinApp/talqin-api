// Tap a coloured word: what was expected, what was heard, and your own recitation of it.
import { useEffect } from 'react'
import { stop } from './audio'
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
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" onClick={onClose}>
      <div className="w-full max-w-md rounded-2xl bg-white p-6 shadow-xl" dir="rtl" onClick={(e) => e.stopPropagation()}>
        {popup.kind === 'word' && <p className="mb-2 text-center font-quran text-5xl leading-relaxed">{popup.text}</p>}
        <p className="text-center text-lg font-bold text-red-700">
          {title}
          {v?.v === 'unsure' && <span className="mr-2 text-sm font-normal text-amber-700">(النموذج غير متأكد)</span>}
        </p>
        {v?.why ? (
          <p className="mt-2 rounded-lg bg-sky-50 p-2 text-center text-sm text-sky-900">💡 {v.why}</p>
        ) : (
          help && <p className="mt-1 text-center text-sm text-gray-600">{help}</p>
        )}
        <div className="mt-5 grid grid-cols-2 gap-3 text-center">
          {popup.kind === 'word' && (
            <div className="rounded-xl bg-emerald-50 p-3">
              <p className="text-xs text-emerald-700">الصحيح</p>
              <p className="mt-1 text-2xl text-emerald-900">{exp}</p>
            </div>
          )}
          <div className={'rounded-xl bg-red-50 p-3 ' + (popup.kind === 'extra' ? 'col-span-2' : '')}>
            <p className="text-xs text-red-700">ما سُمع منك</p>
            <p className="mt-1 text-2xl text-red-900">{got}</p>
          </div>
        </div>
        {v?.conf != null && <p className="mt-3 text-center text-xs text-gray-500">ثقة النموذج: {v.conf}%</p>}
        <div className="mt-5 flex flex-wrap justify-center gap-2">
          {t1 > t0 && <PlayButtons id="popup-word" label="تلاوتك لهذه الكلمة" main clip={() => clip(t0 - 0.15, t1 + 0.1)} />}
          {v?.piece && <PlayButtons id="popup-piece" label="المقطع كاملًا" clip={() => clip(v.piece![0], v.piece![1])} />}
          <button onClick={onClose} className="rounded-lg bg-gray-100 px-3 py-2 text-sm hover:bg-gray-200">إغلاق</button>
        </div>
      </div>
    </div>
  )
}
