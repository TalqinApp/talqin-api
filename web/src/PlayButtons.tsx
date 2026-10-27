// ▶ for a stretch of the recording; while it plays: ⏸ / ▶ (pause, go on) and ⏹ (stop).
import { pause, play, resume, stop, usePlayback } from './audio'

const BTN = 'rounded-lg px-3 py-2 text-sm'

export default function PlayButtons(props: { id: string; label?: string; clip: () => Float32Array; main?: boolean }) {
  const { id, label, clip, main } = props
  const s = usePlayback()
  const style = main ? `${BTN} bg-emerald-600 text-white hover:bg-emerald-700` : `${BTN} bg-gray-100 hover:bg-gray-200`
  if (s.key !== id)
    return (
      <button onClick={() => play(id, clip())} className={label ? style : 'px-1 text-emerald-700'} title="استمع">
        ▶{label && ` ${label}`}
      </button>
    )
  return (
    <span className="inline-flex gap-1">
      {s.paused ? (
        <button onClick={resume} className={label ? style : 'px-1 text-emerald-700'} title="متابعة">▶{label && ' متابعة'}</button>
      ) : (
        <button onClick={pause} className={label ? style : 'px-1 text-amber-700'} title="إيقاف مؤقت">⏸{label && ' إيقاف مؤقت'}</button>
      )}
      <button onClick={stop} className={label ? `${BTN} bg-red-50 text-red-700 hover:bg-red-100` : 'px-1 text-red-600'} title="إيقاف">
        ⏹{label && ' إيقاف'}
      </button>
    </span>
  )
}
