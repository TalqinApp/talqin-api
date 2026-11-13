// Checks src/edlib.ts against Python's edlib, case by case (cases from edlib_cases.py).
// Run from packages/tracker/:  npm run test:edlib -- /tmp/edlib_cases.json
import { readFileSync } from 'fs'
import { fit, hw, prefix, Query } from '../src/edlib'

const cases = JSON.parse(readFileSync(process.argv[2], 'utf8')) as {
  hw: { q: number[]; t: number[]; d: number; locs: [number, number][] }[]
  nw: { q: number[]; t: number[]; d: number; same: number }[]
  shw: { q: number[]; t: number[]; d: number; used: number }[]
}
let bad = 0
const show = (what: string, c: object, got: unknown) => {
  if (++bad <= 10) console.log(`DIFFERENT ${what}:`, JSON.stringify(c).slice(0, 300), '\n   got', JSON.stringify(got))
}
let t0 = performance.now()
for (const c of cases.hw) {
  const text = Uint8Array.from(c.t)
  const [d, locs] = hw(new Query(Uint8Array.from(c.q)), text, 0, text.length)
  if (d !== c.d || JSON.stringify(locs) !== JSON.stringify(c.locs)) show('HW', c, { d, locs })
}
const hwMs = performance.now() - t0
t0 = performance.now()
for (const c of cases.nw) {
  const [d, s] = fit(Uint8Array.from(c.q), Uint8Array.from(c.t))
  if (d !== c.d || s !== c.same - c.d) show('NW', c, { d, same: s + d })
}
const nwMs = performance.now() - t0
t0 = performance.now()
for (const c of cases.shw) {
  const [d, used] = prefix(Uint8Array.from(c.q), Uint8Array.from(c.t))
  if (d !== c.d || used !== c.used) show('SHW', c, { d, used })
}
const shwMs = performance.now() - t0
console.log(`${cases.hw.length} HW cases (${hwMs.toFixed(0)} ms), ${cases.nw.length} NW cases (${nwMs.toFixed(0)} ms), ` +
  `${cases.shw.length} SHW cases (${shwMs.toFixed(0)} ms): ` + (bad ? `${bad} DIFFERENT` : 'all the same as edlib'))
process.exit(bad ? 1 : 0)
