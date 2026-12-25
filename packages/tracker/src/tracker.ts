// The reciter followed on the device: talqin/session.py's live tracking (the marker, the words just said, finding
// the ayah) on the streaming model's sounds, with the same rules and thresholds. Phrases are cut at pauses as
// talqin/vad.py does, with the model's own sounds standing in for silero (not in the browser runtime).
// Plain logic, no browser: the worker runs it live, test/replay_live.ts on recordings.
import { hw, Query } from './edlib'
import type { Token } from './hearing'
import { FWD, Locator, type Place, type Scope } from './locate'
import type { Sounds } from './sounds'

const SR = 16000
const FRAME = 512 // 32 ms, as vad.py
const PAUSE_S = 0.45 // a silence this long ends the phrase (vad.py)
const LOUD_DB = 12 // vad.py's loudness rule: this much over the room's noise floor starts voice...
const KEEP_DB = 8 // ...and voice goes on while this much over it...
const RANGE_DB = 25 // ...if also within this much of the loud parts
const FLOOR_GAP_DB = 20
const LEVELS_S = 15
const SETTLE_S = 0.6 // the model writes a sound up to this long after it is said: later audio may still hide some
const RESTART_S = 1.0 // in a silence this long the model may start afresh (its training pieces start after a pause)
const MAX_S = 25 // longer phrases are cut at their longest gap between sounds (vad.py)
const MIN_S = 0.6 // live: a phrase shorter than this is not looked at yet (session.interim)
const LIVE_S = 4 // live: the last seconds placed near where the reciter was, then TAIL_S if that was not sure
const TAIL_S = 8
const FIND_EVERY_S = 0.6 // live, place unknown (or lost): how often the whole Quran is searched
const READ_ON = 0.5 // live: unsure, or heard too unclearly in the last seconds: the phrase read on from where the
// reciter was, when it fits at least this well (1 - edits per heard sound)
const LOST_S = 1.5 // live: the place not found near the reciter for this long, the whole Quran is searched as they speak
const BACK_S = 0.2 // following: voice back this long after a pause (not a click) moves the marker to the next word
const ELSEWHERE_SOUNDS = 20 // another surah is offered only for a phrase this long...
const ELSEWHERE_WORDS = 3 // ...placed there over this many words (a word or two fit many places)
const NEW_N = 14 // live: the newest sounds of the phrase, this many, are judged on their own...
const NEW_MIN = 8 // ...once the phrase has this many
const BACK_WORDS = 10 // ...against the words up to this many before the marker: said again (the reciter went back),
const BACK_MARGIN = 4 // when they fit there better by this many sounds than where the phrase goes on,
const BACK_MIN = 6 // and at least this well
const HOLD = 0.25 // and the marker stays when under this share of them fits where it would go: other words are said
const FAR = 120 // live: a place more than this many sounds further on than the reciter was (some 15 words)...
const FAR_SOUNDS = 16 // ...is only believed from this many sounds heard: a few sounds fit many places
const TRIM_BELOW = 0.9 // a phrase placed with a fit under this is looked at again: does its end fit the words too?
const TRIM_SOUNDS = 8 // its end, from this many sounds, that does not: other words were said (not placed, not shown)
const TRIM_FIT = 0.6 // ...unless they fit, this well, the words further on in the phrase (words left out between)
const LEAD_IN = 10 // what else was said is searched with this many sounds before it (the words that led there)
const SAID_FIT = 0.25 // the isti'adha or the basmala said: at most this share of their sounds misheard...
const SAID_START = 0.4 // ...or of their start being said (the place known, and the next words fitting it worse)
const TEXT_SLACK = 12 // ...the next words: from at most this many sounds on (a word that was not placed)
const FIRST_SOUNDS = 8 // live: a recitation's first words from this many sounds (it may begin with the isti'adha)
const NEAR_SOUNDS = 14 // the place unknown, the pages in view given: a place on them from this many sounds (two words
// are often on a page twice: وإذا قيل لهم in 2:10 and 2:12)...
const AWAY_SOUNDS = 25 // ...off them only from this many (a few words fit many places in the Quran, and the reader most
// likely recites what they look at), and only when it fits better than the best place on them by
const NEAR_MARGIN = 0.1 // this much (a refrain said on the page: not its look-alike in another surah)
const FIRST_LEAD = 3 // the place unknown: a place only when it fits this many sounds better than the next best (a few
// words can fit two places a sound apart: الٓمٓ ذلك in 2:1 and الٓمٓ اللّه in 3:1)
const AHEAD = 30 // a lesson: a place starts at most this many sounds past the reader's word (some five words the model
// did not hear; a basmala's not counted; reading on from the reader's place catches up after more)
// ...and SPEECH_RATE more for each second of speech heard and not placed since the reader's word last moved (the model
// lost them for a while: they read on meanwhile; a pause adds nothing)
const SPEECH_RATE = 4
const NEAR_BEAT = 2 // ...and a place on the pages in view waits while one elsewhere fits this many sounds better (the
// reader reciting another page)

/** What the device does on its own. In the page the server finds the place and places every phrase (its model hears far
 * better, also in a noisy room), and the device moves the marker between the pauses; the tests run it all alone. */
export interface TrackOptions {
  find: boolean // search the whole Quran while the place is unknown (else wait for the page to give the place)
  jumps: boolean // following: move the marker to the next word as the voice comes back after a pause
  pieces: boolean // send each placed phrase (as the server's "piece" messages)
  places: boolean // send where it heard the reciter ("place" messages, for the server)
}
export const ALONE: TrackOptions = { find: true, jumps: true, pieces: true, places: false }

export interface CandidateOut { w0: number; w1: number; sura: number; ayah: number; ayah_end: number; score: number }
/** What the device tells the page, in the shape of the server's messages (talqin/session.py). */
export type Out =
  | {
      type: 'interim'; word?: number; said?: [number, number] | null; skipped?: number[]; found?: boolean
      candidates?: CandidateOut[]; next?: number
      elsewhere?: CandidateOut // heard in another surah, while still speaking: offered, not taken (the page asks)
    }
  | {
      type: 'piece'; t0: number; t1: number; heard: string; special?: 'istiadha' | 'basmala'; found?: boolean
      w0?: number; w1?: number; score?: number; words?: { w: number; v: 'ok'; t0: number; t1: number }[]; extras?: []
      skipped?: number[] // words of w0..w1 left out (not in words)
      candidates?: CandidateOut[]
      elsewhere?: CandidateOut // heard in another surah than the reciter's: offered, not taken (the page asks)
    }
  | { type: 'place'; t: number; w0: number; w1: number; found?: boolean } // for the server: where the device heard the reciter

/** vad.py's loudness rule over the room's noise floor, frame by frame: when the voice is on, and the pauses (at
 * least PAUSE_S without voice) of the last seconds. */
class Loudness {
  lastVoiceT = -Infinity // end of the last frame that was voice, in seconds of the recording
  backAt = -Infinity // when the voice last came back after a pause
  pauses: [number, number][] = [] // recent pauses (start, end), the last one maybe still going on (end = Infinity)
  private quietRun = 0 // frames without voice just before this one
  private levels: number[] = []
  private rest = new Float32Array(0)
  private speaking = false
  private n = 0

  feed(pcm: Float32Array) {
    const audio = new Float32Array(this.rest.length + pcm.length)
    audio.set(this.rest)
    audio.set(pcm, this.rest.length)
    const whole = audio.length - (audio.length % FRAME)
    this.rest = audio.slice(whole)
    const keep = Math.round((LEVELS_S * SR) / FRAME)
    for (let k = 0; k < whole; k += FRAME) {
      let sum = 0
      for (let i = k; i < k + FRAME; i++) sum += audio[i] * audio[i]
      const db = 10 * Math.log10(sum / FRAME + 1e-10)
      this.levels.push(db)
      if (this.levels.length > keep) this.levels.shift()
      const sorted = [...this.levels].sort((a, b) => a - b)
      const pct = (p: number) => {
        const x = (p / 100) * (sorted.length - 1)
        const lo = Math.floor(x)
        return sorted[lo] + (sorted[Math.min(lo + 1, sorted.length - 1)] - sorted[lo]) * (x - lo)
      }
      const peak = pct(90)
      const floor = Math.min(pct(5), peak - FLOOR_GAP_DB)
      const start = db > Math.max(floor + LOUD_DB, peak - RANGE_DB)
      const goesOn = db > Math.max(floor + KEEP_DB, peak - RANGE_DB)
      this.speaking = start || (this.speaking && goesOn)
      const t = (this.n * FRAME) / SR // this frame's start
      if (this.speaking) {
        if ((this.quietRun * FRAME) / SR >= PAUSE_S) {
          this.backAt = t
          this.pauses[this.pauses.length - 1][1] = t
        }
        this.quietRun = 0
        this.lastVoiceT = t + FRAME / SR
      } else if (++this.quietRun * FRAME >= PAUSE_S * SR && this.quietRun * FRAME < PAUSE_S * SR + FRAME)
        this.pauses.push([t + FRAME / SR - (this.quietRun * FRAME) / SR, Infinity]) // a pause just became long enough
      this.n++
    }
    if (this.pauses.length > 50) this.pauses = this.pauses.slice(-50)
  }

  /** A pause between the sounds heard at seconds a and b: quiet from after a until b? (The model may place a sound a
   * little before or after its loudness ends, hence the slack at a; it often hears a soft first sound, such as ذ,
   * before it is loud, so the quiet ends at b.) */
  pauseBetween(a: number, b: number): boolean {
    return this.pauses.some(([s, e]) => s >= a - 0.25 && s < b && Math.min(e, b + 0.1) - Math.max(s, a - 0.25) >= PAUSE_S)
  }
}

const join = (parts: Uint8Array[]) => {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0))
  let at = 0
  for (const p of parts) {
    out.set(p, at)
    at += p.length
  }
  return out
}

export class Tracker {
  opts: TrackOptions = ALONE
  private pos: number | null = null // sound position where the reciter was (end of the last phrase placed)
  private lastWord: number | null = null // the last word heard (sure)
  private shown: number | null = null // the last word the marker showed
  private unplaced = 0 // seconds of speech heard, not placed, since the reader's word was unplacedAt (inOrder)
  private unplacedAt: number | null = null
  private guessed: number | null = null // following: the word the marker jumped to as the voice came back
  private guessedAt = -Infinity // ...for the voice that came back at this second
  private back: boolean[] = [] // did the reciter go back after each guess?
  private recent: Uint8Array[] = [] // sounds of the last unplaced phrases, searched together with the next one
  private home: number | null = null // the reciter's surah: searched first when the place is lost
  private within: [number, number] | null = null // sounds [lo, hi): a lesson's ayahs, the only ones searched
  private near: [number, number] | null = null // sounds [lo, hi): the pages in view, searched first while unknown
  private settled = false // a phrase was placed (or the place picked): another surah is only offered from now on
  private piece: Token[] = [] // the phrase being said
  private pieceT0 = 0
  private loud = new Loudness()
  private lastTokenT = -Infinity
  private heardS = 0
  private nextFind = 0
  private knownAt = 0 // when the place was last known (heard near the reciter, placed, or given)
  private since = 0 // sounds said before this second are not taken (said before the app sent the reciter on: seek)
  private offered = false // another surah offered in this phrase already
  private sent = '' // the last place sent to the server
  private basmala: Uint8Array // its sounds (the first basmala's)

  constructor(
    readonly s: Sounds,
    readonly loc: Locator,
    private sura: Uint8Array, // of every word
    private ayah: Uint16Array, // of every word, 0 = basmala
  ) {
    const b0 = s.isBasmala.indexOf(1)
    let b1 = b0
    while (b0 >= 0 && b1 + 1 < s.nWords && s.isBasmala[b1 + 1]) b1++
    this.basmala = b0 >= 0 ? s.stream.slice(s.wordStart[b0], s.after(b1)) : new Uint8Array(0)
  }

  /** A new recitation, from word `word` (null: the place is unknown; `near`: the first and last word of the pages in
   * view, where the reciter is looked for first). */
  start(word: number | null, opts: TrackOptions, within: [number, number] | null = null,
    near: [number, number] | null = null) {
    this.opts = opts
    // a lesson: its ayahs (first and last word) are all that is searched, the reciter is taken nowhere else
    this.within = within !== null ? [this.s.wordStart[within[0]], this.s.after(within[1])] : null
    this.near = near !== null && within === null ? [this.s.wordStart[near[0]], this.s.after(near[1])] : null
    if (within !== null && word !== null) word = Math.min(Math.max(word, within[0]), within[1])
    this.piece = []
    this.loud = new Loudness()
    this.lastTokenT = -Infinity
    this.heardS = this.nextFind = this.knownAt = this.since = 0
    this.offered = false
    this.sent = ''
    this.guessedAt = -Infinity
    this.back = []
    this.at(word)
    this.settled = false // each recitation's first phrase may be anywhere in the Quran
  }

  /** The reciter is about to say word w (picked on the page, or found). */
  at(w: number | null) {
    if (w !== null) w = Math.min(Math.max(w, 0), this.s.nWords - 1)
    this.pos = w !== null ? this.s.wordStart[w] : null
    this.lastWord = this.shown = w !== null ? w - 1 : null
    this.unplaced = 0
    this.unplacedAt = null
    this.recent = []
    this.guessed = null
    this.home = w !== null ? this.sura[w] : null
    this.settled = w !== null
    this.knownAt = this.heardS
  }

  /** The app sends the reciter to word w as they recite (a lesson's pass again from its first word, another surah
   * taken): what they said before it (the phrase being said, and its sounds the model writes only after now) is not
   * heard again as said from there. */
  seek(w: number) {
    this.at(w)
    this.piece = []
    this.since = this.heardS
  }

  /** New audio, and the sounds the model wrote meanwhile; `heardS`: seconds of audio given to the model so far.
   * A phrase ends at a pause: two sounds (or the last sound and what the model has surely written up to now) at
   * least PAUSE_S apart with that much quiet between them (a long madd is loud, so it does not end a phrase). */
  update(pcm: Float32Array, tokens: Token[], heardS: number): Out[] {
    this.heardS = heardS
    this.loud.feed(pcm)
    const out: Out[] = this.voiceBack()
    for (const tok of tokens) {
      if (tok.t < this.since) continue // said before the reciter was sent on (seek)
      const last = this.piece[this.piece.length - 1]
      if (last && this.loud.pauseBetween(last.t, tok.t)) out.push(...this.finish(this.piece.length))
      if (!this.piece.length) this.pieceT0 = Math.max(0, tok.t - 0.3)
      this.piece.push(tok)
      this.lastTokenT = tok.t
    }
    if (!this.piece.length) return out
    const last = this.piece[this.piece.length - 1]
    const settled = heardS - SETTLE_S // every sound said before this is written by now
    if (settled - last.t >= PAUSE_S && this.loud.pauseBetween(last.t, settled)) return [...out, ...this.finish(this.piece.length)]
    if (last.t - this.pieceT0 > MAX_S) out.push(...this.finish(this.longestGap()))
    if (tokens.length && this.piece.length) out.push(...this.live())
    return out
  }

  /** session.voice_back: following, once the voice has been back for BACK_S after a pause, the reciter is most likely
   * at the word after the last one said (92.5% of pauses in the training recitations), so the marker goes there at
   * once, shown as a guess until the model hears it. Not for a reciter who went back after 2 of their last 4 pauses. */
  private voiceBack(): Out[] {
    const at = this.loud.backAt
    if (!this.opts.jumps || at <= this.guessedAt || this.heardS - at < BACK_S) return []
    this.guessedAt = at
    const w = this.shown ?? this.lastWord // the phrase before the pause is often placed only after this
    if (w === null || w + 1 >= this.s.nWords || this.back.slice(-4).filter(Boolean).length >= 2) return []
    if (this.within !== null && this.s.wordStart[w + 1] >= this.within[1]) return [] // the lesson's end
    this.guessed = w + 1
    return [{ type: 'interim', next: w + 1 }]
  }

  /** The recitation ended (after the model's last sounds were given to update). */
  stop(): Out[] {
    return this.piece.length ? this.finish(this.piece.length) : []
  }

  /** Can the model start afresh now? Nothing pending, and a long silence up to the very last audio. */
  canRestart(): boolean {
    return !this.piece.length && this.heardS - this.loud.lastVoiceT >= RESTART_S && this.heardS - SETTLE_S - this.lastTokenT >= RESTART_S
  }

  private codes(toks: Token[]): Uint8Array {
    return Uint8Array.from(toks, (t) => t.code)
  }

  /** Where to cut a phrase longer than MAX_S: at the longest gap between two sounds in its second half. */
  private longestGap(): number {
    const p = this.piece
    let best = p.length
    let gap = -1
    for (let i = Math.max(1, p.length >> 1); i < p.length; i++)
      if (p[i].t - p[i - 1].t > gap) {
        gap = p[i].t - p[i - 1].t
        best = i
      }
    return best
  }

  private candidate(p: Place): CandidateOut {
    return { w0: p.w0, w1: p.w1, sura: this.sura[p.w0], ayah: this.ayah[p.w0], ayah_end: this.ayah[p.w1], score: p.score }
  }

  /** For the server (memorize): where the device heard the reciter, when it changed. */
  private place(w0: number, w1: number, found = false): Out[] {
    if (!this.opts.places || (!found && this.sent === `${w0}-${w1}`)) return []
    this.sent = `${w0}-${w1}`
    return [{ type: 'place', t: Math.round(this.heardS * 1000) / 1000, w0, w1, ...(found ? { found } : {}) }]
  }

  /** session.interim: the marker while the reciter speaks, or the likely ayahs while the place is unknown; the place
   * not found near the reciter for LOST_S (another surah, or a wrong place picked), the whole Quran is searched. When
   * the place near the reciter is unsure, or their last seconds were heard too unclearly (a room's echo, noise), the
   * whole phrase is read on from where they were (Locator.readOn), so the marker goes on with them. */
  private live(): Out[] {
    const now = this.heardS
    if (now - this.pieceT0 < MIN_S) return []
    if (this.pos !== null) {
      // the isti'adha and the basmala said before the words: not followed (their words are also the Quran's)
      const [k] = this.before(this.codes(this.piece), true)
      if (k < 0) {
        this.knownAt = now // being said: the place is not lost
        return []
      }
      const piece = this.piece.slice(k)
      if (!this.settled && piece.length < FIRST_SOUNDS) return []
      let p: Place | null = null
      let q: Uint8Array = new Uint8Array(0)
      for (const secs of [LIVE_S, TAIL_S]) {
        const tail = piece.filter((t) => t.t >= now - secs)
        q = this.codes(tail)
        p = q.length >= 4 ? this.loc.follow(q, this.pos, this.within ?? undefined) : null
        if (p !== null && !this.inOrder(p)) p = null // a lesson: not past the next ayah
        if ((p !== null && p.score >= 0.55 && !p.maybe.length) || tail.length === piece.length) break
      }
      if (p === null || p.score < 0.55 || p.maybe.length) {
        const all = this.codes(piece)
        const r = all.length >= 4 ? this.loc.readOn(all, this.pos, this.within ?? undefined) : null
        if (r !== null && r.score >= READ_ON && this.inOrder(r)) {
          const fresh = this.newest(piece, r.w1)
          if (fresh === 'other') return now - this.knownAt >= LOST_S ? this.search(now) : []
          this.knownAt = now
          if (fresh !== null) return this.wentBack(fresh)
          if (this.basmalaAside(r)) return []
          this.shown = this.lastWord = r.w1
          const skipped = this.loc.skipped(all, r.w0, r.w1)
          return [{ type: 'interim', word: r.w1, said: [r.w0, r.w1], ...(skipped.length ? { skipped } : {}) }, ...this.place(r.w0, r.w1)]
        }
      }
      if (p === null || p.score < 0.55) return now - this.knownAt >= LOST_S ? this.search(now) : []
      if (q.length < FAR_SOUNDS && this.s.wordStart[p.w0] - this.pos > FAR) return [] // a few sounds, far on: not yet
      const fresh = this.newest(piece, p.w1)
      if (fresh === 'other') return now - this.knownAt >= LOST_S ? this.search(now) : []
      this.knownAt = now
      if (fresh !== null) return this.wentBack(fresh)
      if (this.basmalaAside(p)) return []
      this.shown = p.w1
      // "said": the words just recited, shown at once in memorize mode; only when the place is sure
      if (p.maybe.length) return [{ type: 'interim', word: p.w1, said: null }]
      const skipped = this.loc.skipped(q, p.w0, p.w1)
      this.lastWord = p.w1
      return [{ type: 'interim', word: p.w1, said: [p.w0, p.w1], ...(skipped.length ? { skipped } : {}) }, ...this.place(p.w0, p.w1)]
    }
    return this.search(now)
  }

  /** The phrase's newest sounds judged on their own, the marker about to go to word w1 (where the last seconds as a
   * whole fit). null: they are w1's words (or too few to tell). A word: the one they end in, before w1: the reciter
   * went back and says words again; the last seconds still fit further on as a whole, by what was said before going
   * back. 'other': they fit neither: other words are being said (an ayah that goes on otherwise than this one), the
   * marker stays. */
  private newest(piece: Token[], w1: number): number | 'other' | null {
    if (piece.length < NEW_MIN) return null
    const s = this.s
    const q = this.codes(piece.slice(-NEW_N))
    const [first, last] = this.within ? [s.tokWord[this.within[0]], s.tokWord[this.within[1] - 1]] : [0, s.nWords - 1]
    const lo = s.wordStart[Math.max(first, w1 - BACK_WORDS)]
    const mid = s.wordStart[w1]
    const hi = s.after(Math.min(last, w1 + 1))
    const fit = this.loc.ends(q, lo, hi)
    let here = 0 // ending in word w1, or in the one after it
    for (let j = mid - lo + 1; j < fit.length; j++) if (fit[j] > here) here = fit[j]
    let back = 0 // ending before w1: the nearest of the best
    let at = 0
    for (let j = 1; j < mid - lo + 1; j++)
      if (fit[j] >= back) {
        back = fit[j]
        at = j
      }
    if (back >= BACK_MIN && back >= here + BACK_MARGIN) return s.tokWord[lo + at - 1]
    return here < HOLD * q.length ? 'other' : null
  }

  /** The reciter went back and is saying word w again: the marker is there. */
  private wentBack(w: number): Out[] {
    this.shown = this.lastWord = w
    return [{ type: 'interim', word: w, said: [w, w] }, ...this.place(w, w)]
  }

  /** The end of a phrase that is not the words it was placed on, though its start is: other words were said from there
   * (an ayah that begins like this one and goes on otherwise). [The last word that is, the sounds of q up to there];
   * null when the whole phrase is these words, or when its end is the words further on in them (words left out
   * between: skipped, not other words). */
  private unfitEnd(q: Uint8Array, place: Place): [number, number] | null {
    const s = this.s
    const [i, j] = this.loc.fitsUntil(q, place.w0, place.w1)
    if (q.length - i < TRIM_SOUNDS || !j) return null
    const at = s.wordStart[place.w0] + j // the first sound of the stream not said
    let w = s.tokWord[at - 1]
    if (2 * (at - s.wordStart[w]) < s.wordLen[w]) w-- // less than half of it said
    if (w < place.w0 || w >= place.w1) return null
    const rest = q.subarray(i)
    const lo = s.wordStart[w + 1]
    const hi = s.after(place.w1)
    if (hi - lo >= rest.length >> 1 && 1 - this.loc.distance(rest, lo, hi) / rest.length >= TRIM_FIT) return null
    return [w, i]
  }

  /** The whole Quran searched as the reciter speaks: the place unknown, or lost (not heard near the reciter). Found in
   * the reciter's surah (or before any phrase was placed): there at once, the marker follows from now on, no pause
   * needed; in another surah: offered (once a phrase). */
  private search(now: number): Out[] {
    if (!this.opts.find || now < this.nextFind) return []
    this.nextFind = now + FIND_EVERY_S
    let q = this.codes(this.piece.filter((t) => t.t >= now - TAIL_S))
    if (q.length < 10) return []
    const [k] = this.before(q, true)
    if (k < 0) return [] // the isti'adha (or the basmala) being said
    q = q.slice(k)
    if (q.length < 10) return []
    const home = this.pos !== null ? this.home : null
    let [found, cands]: [Place | null, Place[]] = home !== null ? this.find(q, { only: home }) : [null, []]
    if (found && !this.hasAyah(found)) found = null // a basmala: tells nothing about the place
    if (found === null) {
      const [far, others] = home !== null ? this.find(q, { skip: home }) : this.findFirst(q)
      found = far && this.hasAyah(far) ? far : null
      cands = [...cands, ...others].sort((x, y) => y.score - x.score).slice(0, 5)
    }
    if (found === null) return this.pos === null ? [{ type: 'interim', candidates: cands.map((c) => this.candidate(c)) }] : []
    if (!this.inOrder(found)) return [] // a lesson: not past the next ayah
    if (this.settled && this.sura[found.w0] !== home) {
      if (this.offered || q.length < ELSEWHERE_SOUNDS || found.w1 - found.w0 + 1 < ELSEWHERE_WORDS) return []
      this.offered = true
      return [{ type: 'interim', elsewhere: this.candidate(found) }]
    }
    if (this.settled && this.pos !== null && Math.abs(this.s.wordStart[found.w0] - this.pos) <= FWD) {
      // where the reciter was all along (heard unclearly for a moment): no news
      this.knownAt = now
      this.lastWord = this.shown = found.w1
      return [{ type: 'interim', word: found.w1, said: [found.w0, found.w1] }, ...this.place(found.w0, found.w1)]
    }
    this.at(found.w0)
    this.lastWord = this.shown = found.w1
    return [{ type: 'interim', word: found.w1, said: [found.w0, found.w1], found: true }, ...this.place(found.w0, found.w1, true)]
  }

  /** session.find: a clear place in the whole Quran (or in the scope's surahs), else with the phrases just before it. */
  /** findIn, and again without a و and its vowel at the start of the phrase when that fits better: the model often
   * writes one that was not said as a phrase begins (يا أيها heard as wa-ya ayyuha). */
  private find(q: Uint8Array, by: Scope = {}, min = 0, lead = 0): [Place | null, Place[]] {
    const full = this.findIn(q, by, min, lead)
    if (full[0] !== null || !this.leadW(q)) return full
    const rest = this.findIn(q.subarray(2), by, min, lead)
    const better = rest[1].length > 0 && (full[1].length === 0 || rest[1][0].score > full[1][0].score)
    return rest[0] !== null || better ? rest : full
  }

  /** The phrase starts with a و and a short vowel, and goes on past them. */
  private leadW(q: Uint8Array): boolean {
    const s = this.s
    return q.length > 6 && q[0] === s.codeOf('w') && ['a', 'i', 'u'].some((v) => q[1] === s.codeOf(v))
  }

  /** ...from `min` sounds heard, fitting `lead` sounds better than the next best place (with the phrases just before
   * it, when they are searched with it). */
  private findIn(q: Uint8Array, by: Scope = {}, min = 0, lead = 0): [Place | null, Place[]] {
    const scope: Scope = this.within !== null ? { ...by, within: this.within } : by
    const cands = this.loc.candidates(q, 5, scope)
    if (q.length >= min && this.clearBy(cands, q.length, lead)) return [cands[0], cands]
    if (this.recent.length) {
      const ctx = join([...this.recent, q])
      const wide = this.loc.candidates(ctx, 5, scope)
      if (ctx.length >= min && this.clearBy(wide, ctx.length, lead)) {
        return [this.loc.follow(q, this.s.wordStart[wide[0].w0], scope.within), wide]
      }
    }
    return [null, cands]
  }

  /** Locator.clear, and the best place fits `lead` sounds better than the next (the candidates come best first). */
  private clearBy(cands: Place[], n: number, lead: number): boolean {
    return this.loc.clear(cands, n) && (cands.length < 2 || (cands[0].score - cands[1].score) * n >= lead - 0.05)
  }

  /** The place unknown: a place that fits FIRST_LEAD sounds better than any other; the pages in view first (from
   * NEAR_SOUNDS, unless a place elsewhere fits NEAR_BEAT sounds better); elsewhere in the Quran only from AWAY_SOUNDS,
   * and when it fits clearly better than the best place on them. No pages given: the whole Quran. */
  private findFirst(q: Uint8Array): [Place | null, Place[]] {
    if (this.near === null) return this.find(q, {}, 0, FIRST_LEAD)
    const [here, mine] = this.find(q, { within: this.near }, NEAR_SOUNDS, FIRST_LEAD)
    if (here !== null && !this.betterElsewhere(q, here)) return [here, mine]
    let [far, others] = this.find(q, {}, AWAY_SOUNDS, FIRST_LEAD)
    if (far !== null && mine.length && mine[0].score > far.score - NEAR_MARGIN) far = null
    const both = [...mine, ...others.filter((o) => !mine.some((m) => m.w0 <= o.w1 && o.w0 <= m.w1))]
    return [far, both.sort((x, y) => y.score - x.score)]
  }

  /** A place off `here` fits the phrase NEAR_BEAT sounds better. */
  private betterElsewhere(q: Uint8Array, here: Place): boolean {
    const other = this.loc.candidates(q, 5, this.within !== null ? { within: this.within } : {})
      .find((o) => o.w1 < here.w0 || o.w0 > here.w1)
    return other !== undefined && (other.score - here.score) * q.length >= NEAR_BEAT - 0.05
  }

  /** How many of the phrase's first sounds are the isti'adha, the basmala, or both, said before the words the reciter
   * is about to say, and which came first; -1 (`going`: the phrase still being said): it may be one of them, its start
   * heard so far. The place unknown: the isti'adha only (a basmala then tells where the reciter starts). */
  private before(q: Uint8Array, going: boolean): [number, 'istiadha' | 'basmala' | null] {
    const ist = this.said(q, 0, this.s.istiadha, going)
    if (ist < 0) return [-1, 'istiadha']
    if (this.pos === null) return [ist, ist ? 'istiadha' : null]
    const bas = this.said(q, ist, this.basmala, going)
    if (bas < 0) return [-1, ist ? 'istiadha' : 'basmala']
    return bas ? [bas, ist ? 'istiadha' : 'basmala'] : [ist, ist ? 'istiadha' : null]
  }

  /** The sounds of q from `from` on as `said` (the isti'adha, or the basmala): said whole, where it ends in q; only its
   * start so far (`going`): -1; else 0. Not when the words the reciter is about to say fit them as well (أعوذ بالله in
   * 2:66, فاستعذ بالله in 16:98, the basmala in 27:30 or at the start of a surah). */
  private said(q: Uint8Array, from: number, said: Uint8Array, going: boolean): number {
    const rest = q.subarray(from)
    if (!said.length || !rest.length) return 0
    if (rest.length >= 0.7 * said.length) {
      const text = rest.subarray(0, said.length + 6)
      const [d, locs] = hw(new Query(said), text, 0, text.length)
      const [a, b] = locs[0]
      if (d <= SAID_FIT * said.length && a <= 3) return this.isText(rest.subarray(a, b + 1), d) ? 0 : from + b + 1
    }
    if (!going) return 0
    // its start: also without a و (and its vowel) first, the model often hears one as a phrase begins
    const lead = rest[0] !== this.s.codeOf('w') ? 0 : ['a', 'i', 'u'].some((v) => rest[1] === this.s.codeOf(v)) ? 2 : 1
    const parts = lead && rest.length > lead ? [rest, rest.subarray(lead)] : [rest]
    const fit = this.pos === null ? SAID_FIT : SAID_START
    for (const part of parts) {
      const [d, locs] = hw(new Query(part), said, 0, said.length)
      if (d <= fit * part.length && locs[0][0] <= 3 && !this.isText(part, d)) return -1
    }
    return 0
  }

  /** Do the words the reciter is about to say fit these sounds as well (at most d edits), from their first sounds? */
  private isText(part: Uint8Array, d: number): boolean {
    if (this.pos === null) return false
    const slack = Math.min(TEXT_SLACK, part.length)
    const hi = Math.min(this.s.stream.length, this.pos + part.length + slack)
    if (hi <= this.pos) return false
    const [dt, locs] = hw(new Query(part), this.s.stream, this.pos, hi)
    return dt <= d && locs[0][0] <= this.pos + slack
  }

  /** A phrase ended (session.final + judge, placing only: the server judges the words). */
  private finish(upTo: number): Out[] {
    const toks = this.piece.slice(0, upTo)
    this.piece = this.piece.slice(upTo)
    this.offered = false
    const t0 = this.pieceT0
    const t1 = toks[toks.length - 1].t + 0.3
    if (this.piece.length) this.pieceT0 = Math.max(t1, this.piece[0].t - 0.3)
    let heard = this.codes(toks)
    const r3 = (x: number) => Math.round(x * 1000) / 1000
    const msg: Extract<Out, { type: 'piece' }> = { type: 'piece', t0: r3(t0), t1: r3(t1), heard: this.s.toArabic(heard) }
    // the isti'adha and the basmala said before the words: not placed (only the words after them)
    const [k, special] = this.before(heard, false)
    if (special) msg.special = special
    heard = heard.slice(k)
    const out: Out[] = []
    if (heard.length >= 4) {
      const p = this.judge(heard, msg)
      if (p) out.push(...this.place(p.w0, p.w1))
      else if (!special) {
        // speech not placed: the reader may have read on (inOrder)
        const w = Math.max(this.lastWord ?? -1, this.shown ?? -1)
        if (this.unplacedAt !== w) [this.unplaced, this.unplacedAt] = [0, w]
        this.unplaced += t1 - t0
      }
    }
    return this.opts.pieces ? [msg, ...out] : out
  }

  private judge(q: Uint8Array, msg: Extract<Out, { type: 'piece' }>): Place | null {
    let place: Place | null = this.pos !== null ? this.loc.follow(q, this.pos, this.within ?? undefined) : null
    if (place !== null && !this.inOrder(place)) {
      // a lesson, placed past the next ayah: the phrase read on from where the reader was, else not placed
      const r = this.loc.readOn(q, this.pos!, this.within ?? undefined)
      place = r !== null && this.inOrder(r) ? r : null
    }
    if ((place === null || place.score < 0.6) && !this.opts.find) {
      if (place !== null && (place.score < 0.45 || q.length < 12)) place = null // the page will give the place
    } else if (place === null || place.score < 0.6) {
      // unknown or lost: the rest of the reciter's surah, then the rest of the Quran
      const home = this.home
      let [found, cands]: [Place | null, Place[]] = home !== null ? this.find(q, { only: home }) : [null, []]
      if (found && !this.hasAyah(found)) found = null // a basmala: tells nothing about the place
      if (found === null) {
        const [far, others] = home !== null ? this.find(q, { skip: home }) : this.findFirst(q)
        found = far
        cands = [...cands, ...others].sort((x, y) => y.score - x.score).slice(0, 5)
      }
      if (found && !this.inOrder(found)) found = null // a lesson: not past the next ayah
      msg.candidates = cands.map((c) => this.candidate(c))
      if (found && (place === null || found.score >= place.score + 0.15)) {
        if (this.settled && this.sura[found.w0] !== home) {
          // another surah: the reader is asked before going there (for a phrase long enough to tell)
          if (q.length >= ELSEWHERE_SOUNDS && found.w1 - found.w0 + 1 >= ELSEWHERE_WORDS) msg.elsewhere = this.candidate(found)
          place = null
        } else {
          place = found
          msg.found = true
        }
      } else if (cands.length && cands[0].score >= 0.7 && !this.hasAyah(cands[0])) {
        place = null // said before any surah: tells nothing about the place
        msg.special = 'basmala'
      } else if (place !== null && (place.score < 0.45 || q.length < 12)) {
        place = null // a short piece that fits this badly is noise (humming, a cough), not recitation
      }
    }
    if (place !== null && this.basmalaAside(place)) {
      place = null
      msg.special = 'basmala'
    }
    if (place !== null && place.score < TRIM_BELOW) {
      const cut = this.unfitEnd(q, place)
      if (cut) {
        // the phrase ends in other words: they are not placed; where they are said is offered to the reader
        // (searched with the words that led there, which both places share)
        const whole = place
        place = { ...place, w1: cut[0] }
        const other = q.subarray(Math.max(0, cut[1] - LEAD_IN))
        if (this.opts.find && other.length >= ELSEWHERE_SOUNDS && msg.elsewhere === undefined) {
          const found = this.find(other)[0]
          if (found && this.hasAyah(found) && found.w1 - found.w0 + 1 >= ELSEWHERE_WORDS &&
              (found.w1 < whole.w0 || (found.w0 > whole.w1 + BACK_WORDS && this.inOrder(found)))) msg.elsewhere = this.candidate(found)
        }
      }
    }
    if (place === null) {
      if (msg.special !== 'basmala' || this.pos === null) this.recent = [...this.recent, q].slice(-2)
      return null
    }
    this.recent = []
    const { w0, w1 } = place
    if (this.guessed !== null && msg.t0 >= this.guessedAt - 0.5) {
      // the marker jumped ahead as this phrase started: did the reciter go back instead? (The phrase before the
      // pause is often placed only just after the jump: it does not count.)
      this.back.push(w0 < this.guessed)
      this.guessed = null
    }
    // When each word was said, spread over the phrase by its sounds (only shown, never judged).
    const first = this.s.wordStart[w0]
    const total = this.s.after(w1) - first
    const at = (k: number) => Math.round((msg.t0 + ((msg.t1 - msg.t0) * (k - first)) / total) * 1000) / 1000
    const skipped = this.loc.skipped(q, w0, w1)
    msg.words = []
    for (let w = w0; w <= w1; w++)
      if (!skipped.includes(w)) msg.words.push({ w, v: 'ok', t0: at(this.s.wordStart[w]), t1: at(this.s.after(w)) })
    Object.assign(msg, { w0, w1, score: place.score, extras: [] })
    if (skipped.length) msg.skipped = skipped
    this.pos = this.s.after(w1)
    this.lastWord = w1
    this.knownAt = this.heardS
    this.home = this.sura[w1]
    this.settled = true
    if (this.shown === null || this.shown < w1 || this.shown > w1 + 40) this.shown = w1
    return place
  }

  /** A lesson (its ayahs given) is recited in order: a place starts at most AHEAD sounds past the reader's word (more
   * after speech not placed: SPEECH_RATE), and no further on than the ayah after the one they are in. An ayah left out
   * is a mistake, not a place to go to: the marker waits, and an ayah further on that begins like the next one is not
   * taken for it. Going back is always followed. */
  private inOrder(p: Place): boolean {
    if (this.within === null) return true
    const w = Math.max(this.lastWord ?? -1, this.shown ?? -1)
    if (this.lastWord === null && this.shown === null) return true
    const { sura, ayah } = this
    const n = this.s.nWords
    let e = w
    if (e >= 0) while (e + 1 < n && sura[e + 1] === sura[e] && ayah[e + 1] === ayah[e]) e++ // the rest of the ayah
    // the next ayah (a basmala: with the surah's first ayah)
    for (let k = 0; k < 2 && e + 1 < n; k++) {
      const s0 = sura[e + 1]
      const a0 = ayah[e + 1]
      while (e + 1 < n && sura[e + 1] === s0 && ayah[e + 1] === a0) e++
      if (a0 !== 0) break
    }
    if (p.w0 > e) return false
    const room = AHEAD + (this.unplacedAt === w ? SPEECH_RATE * this.unplaced : 0)
    let ahead = 0 // the sounds of the words between (a basmala's not: it is never shown said)
    for (let x = w + 1; x < p.w0 && ahead <= room; x++) if (!this.s.isBasmala[x]) ahead += this.s.wordLen[x]
    return ahead <= room
  }

  private hasAyah(p: Place): boolean {
    for (let w = p.w0; w <= p.w1; w++) if (!this.s.isBasmala[w]) return true
    return false
  }

  /** Basmala words only, away from where the reciter is (neither the next words to say nor just before them): the
   * basmala said, by habit, before reciting from inside a surah. It places nothing and the marker stays, rather than
   * going to the next surah's basmala (at the end of a surah) or back to this one's. The basmala of a surah the
   * reciter starts, or reads on into from the end of the one before, is where they are: followed as any words. */
  private basmalaAside(p: Place): boolean {
    if (this.hasAyah(p)) return false
    const pos = this.pos
    if (pos === null || pos >= this.s.stream.length) return true
    const w = this.s.tokWord[pos]
    return p.w0 !== w && p.w1 + 1 !== w
  }
}
