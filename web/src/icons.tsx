// Small line icons (24×24, drawn with the current text colour).
import type { ReactNode } from 'react'
import { LOGO_DOTS, LOGO_INNER, LOGO_SWOOSH } from './logoPaths'

function Svg({ children, className = 'h-5 w-5' }: { children: ReactNode; className?: string }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round"
      strokeLinejoin="round" className={className} aria-hidden="true">
      {children}
    </svg>
  )
}

type P = { className?: string }

export const MicIcon = (p: P) => (
  <Svg {...p}><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5 11a7 7 0 0 0 14 0M12 18v3" /></Svg>
)
export const StopIcon = (p: P) => (
  <Svg {...p}><rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor" /></Svg>
)
export const PlayIcon = (p: P) => (
  <Svg {...p}><path d="M8 5.5v13l10.5-6.5z" fill="currentColor" /></Svg>
)
export const PauseIcon = (p: P) => (
  <Svg {...p}><path d="M8 5v14M16 5v14" strokeWidth={3} /></Svg>
)
export const UploadIcon = (p: P) => (
  <Svg {...p}><path d="M12 15V4M7 9l5-5 5 5M5 15v3a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-3" /></Svg>
)
export const NextIcon = (p: P) => ( // points left: the next page in a right-to-left book
  <Svg {...p}><path d="M15 6l-6 6 6 6" /></Svg>
)
export const PrevIcon = (p: P) => (
  <Svg {...p}><path d="M9 6l6 6-6 6" /></Svg>
)
export const ExpandIcon = (p: P) => (
  <Svg {...p}><path d="M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5" /></Svg>
)
export const ShrinkIcon = (p: P) => (
  <Svg {...p}><path d="M9 4v5H4M20 9h-5V4M15 20v-5h5M4 15h5v5" /></Svg>
)
export const EyeIcon = (p: P) => (
  <Svg {...p}><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z" /><circle cx="12" cy="12" r="3" /></Svg>
)
export const EyeOffIcon = (p: P) => (
  <Svg {...p}><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z" /><circle cx="12" cy="12" r="3" /><path d="M3 3l18 18" /></Svg>
)
export const BookIcon = (p: P) => (
  <Svg {...p}><path d="M3 5h6a3 3 0 0 1 3 3v12a2 2 0 0 0-2-2H3zM21 5h-6a3 3 0 0 0-3 3v12a2 2 0 0 1 2-2h7z" /></Svg>
)
export const SearchIcon = (p: P) => (
  <Svg {...p}><circle cx="11" cy="11" r="7" /><path d="M20 20l-4-4" /></Svg>
)
export const CheckIcon = (p: P) => (
  <Svg {...p}><path d="M5 12l5 5L20 7" /></Svg>
)
export const CloseIcon = (p: P) => (
  <Svg {...p}><path d="M6 6l12 12M18 6L6 18" /></Svg>
)
export const InfoIcon = (p: P) => (
  <Svg {...p}><circle cx="12" cy="12" r="9" /><path d="M12 11v5M12 8h.01" /></Svg>
)

/** The Talqin mark. */
export const Logo = ({ className = 'h-6 w-6' }: P) => (
  <svg viewBox="0 0 200 200" fill="currentColor" className={className} aria-hidden="true">
    <path d={LOGO_DOTS + LOGO_INNER} />
    <path d={LOGO_SWOOSH} />
  </svg>
)
