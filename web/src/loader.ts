// The basmala loader of index.html: fades out once the Quran text has arrived, but not before its pen-stroke
// animation has finished (performance.now() counts from the start of the page load).
let hiding = false

export function hideLoader() {
  const loader = document.getElementById('app-loader')
  if (!loader || hiding) return
  hiding = true
  const minMs = matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 2500
  setTimeout(() => {
    loader.classList.add('is-done')
    loader.addEventListener('transitionend', () => loader.remove(), { once: true })
  }, Math.max(0, minMs - performance.now()))
}
