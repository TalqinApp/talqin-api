// Play for a stretch of the recording; while it plays: pause / go on, and stop.
import { pause, play, resume, stop, usePlayback } from './audio'
import { PauseIcon, PlayIcon, StopIcon } from './icons'

const ICON = 'h-4 w-4'
const SMALL = 'inline-flex rounded-md p-1 transition hover:bg-gray-100'

export default function PlayButtons(props: { id: string; label?: string; clip: () => Float32Array; main?: boolean }) {
  const { id, label, clip, main } = props
  const s = usePlayback()
  const style = main ? 'btn-primary' : 'btn-soft'
  if (s.key !== id)
    return (
      <button onClick={() => play(id, clip())} className={label ? style : `${SMALL} text-emerald-700`} title="استمع">
        <PlayIcon className={ICON} />
        {label}
      </button>
    )
  return (
    <span className="inline-flex gap-1">
      {s.paused ? (
        <button onClick={resume} className={label ? style : `${SMALL} text-emerald-700`} title="متابعة">
          <PlayIcon className={ICON} />
          {label && 'متابعة'}
        </button>
      ) : (
        <button onClick={pause} className={label ? style : `${SMALL} text-amber-700`} title="إيقاف مؤقت">
          <PauseIcon className={ICON} />
          {label && 'إيقاف مؤقت'}
        </button>
      )}
      <button onClick={stop} className={label ? 'btn bg-red-50 text-red-700 hover:bg-red-100' : `${SMALL} text-red-600`} title="إيقاف">
        <StopIcon className={ICON} />
        {label && 'إيقاف'}
      </button>
    </span>
  )
}
