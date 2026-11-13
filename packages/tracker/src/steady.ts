// The marker held steady (the same in packages/tracker_dart/lib/src/steady.dart, for the mobile app). The tracker (on
// the device or on the server) says several times a second where the reciter is, and is not always right at first:
// alike ayahs start the same, and the end of a word is sometimes heard again. Shown as it comes, the marker jumps to
// the alike place and back, and the page with it. So the marker steps on at once, but goes back or jumps only when the
// tracker says so twice, and far ahead only once the next phrase reads on from there. On 8 recorded recitations it went
// back 321 times; now 25, each where the reciter went back to repeat (where the words said are known). Words heard
// that read on from the marker are never a jump, however many: the marker catches up at once (it had fallen behind,
// the place unsure for a while), rather than waiting for the next phrase.

/** Where the marker is: the last word heard (`current`), a guess at the word being started as the voice comes back
 * (`next`), and whether the reciter is about to say current + 1 (`before`: at the start, after a tap). */
export interface Marker {
  current: number | null
  next: number | null
  before: boolean
}

/** The word the marker is on without the guess: the last word heard, or the next one before any. */
export const markerLast = (m: Marker): number | null => (m.current === null ? null : m.before ? m.current + 1 : m.current)

/** The word the marker is on (following). */
export const markerOn = (m: Marker): number | null => m.next ?? markerLast(m)

/** A message from the tracker, as the device's tracker or the server sends it (only what moves the marker). */
export interface MarkerMessage {
  type: string
  word?: number
  said?: [number, number] | null
  skipped?: number[]
  found?: boolean
  next?: number
  w0?: number
  w1?: number
  words?: unknown[]
}

const ON = 4 // a step on of up to this many words is shown at once
const BACK = 2 // a step back of up to this many words is not shown
const NEAR = 2 // a second update agrees with the first when this close to it, or a few words on
const FAR = 12 // this far past the furthest word reached: a jump that also needs the next phrase
const PAST = 30 // a phrase placed while the marker is up to this far past its end leaves the marker there
const READ_ON = 4 // a jump far ahead said four times, its words this many on from the first: the reciter reads on
// there (alike ayahs start alike for a few words, then part)

interface Jump {
  w: number // where the marker would go
  first: number // ...where it was first said
  n: number // updates that said so
  said: [number, number][] // their words said, shown once the marker goes there
  far: boolean
  since: number // phrases ended when it was first said
}

/** Where the marker goes, from what the tracker says. A word here is the one the marker is on: the last word said,
 * or the next one when the reciter is about to say it (at the start, after a tap, after a guess). */
export class Steady {
  private top: number | null = null // the furthest word the marker reached
  // the reciter's place heard for sure since the start, a word tapped or another surah gone to: two words or more said
  // together where the marker went, or a phrase placed (one word may be the model's و as the voice starts, alike the
  // first word of where the marker waits)
  private sure = false
  private jump: Jump | null = null // a move the tracker said once
  private far: { w0: number; w1: number; since: number } | null = null // a phrase placed far ahead, until the next reads on
  private last: [number, number] | null = null // the last phrase placed: its first and last word
  private phrases = 0 // phrases ended so far

  /** A new recitation, or the reciter tapped a word. */
  reset() {
    this.sure = false
    this.top = null
    this.jump = null
    this.far = null
    this.last = null
    this.phrases = 0
  }

  /** The marker moved to word w (here, or from outside: the server's phrase far from the device's marker). */
  moved(w: number) {
    this.jump = null
    this.far = null
    this.top = Math.max(this.top ?? w, w)
  }

  /** A phrase ended without moving the marker. */
  ended() {
    this.phrases++
  }

  /** What `msg`, from the tracker following the reciter, does to marker `m`: the marker after it (the same one when
   * it stays), and the words said that can be shown now. */
  take(msg: MarkerMessage, m: Marker): [Marker, [number, number][]] {
    if (msg.type === 'interim' && msg.word != null) {
      const [to, said] = this.live(markerOn(m), msg.word, msg.said ?? null, msg.found === true)
      return [to !== null ? { current: to, next: null, before: false } : m, said]
    }
    if (msg.type === 'interim' && msg.next != null) {
      // a guess as the voice comes back: shown only when it is the word after the marker (from further away it
      // comes from a place the marker did not take)
      const last = markerLast(m)
      const shown = last !== null && msg.next - last > 0 && msg.next - last <= 2
      return [shown ? { current: m.current, next: msg.next, before: m.before } : m, []]
    }
    if (msg.type === 'piece' && msg.w1 != null && msg.w0 != null && msg.words != null) {
      const to = this.placed(markerOn(m), msg.w0, msg.w1, msg.found === true)
      return [to !== null ? { current: to, next: null, before: false } : m, []]
    }
    if (msg.type === 'piece') {
      this.ended()
      return [m, []]
    }
    if (msg.type === 'done') return [m.next !== null ? { current: m.current, next: null, before: m.before } : m, []]
    return [m, []]
  }

  /** The tracker heard the reciter up to `word`, with the marker on word `at`; `said` is the words just said, null
   * when the tracker is not sure of the place. Returns the word the marker goes to (null: it stays), and the words
   * said that can be shown now. */
  private live(at: number | null, word: number, said: [number, number] | null, found: boolean): [number | null, [number, number][]] {
    const now: [number, number][] = said !== null ? [said] : []
    const two = said !== null && said[1] > said[0]
    if (at === null || found) {
      if (found || two) this.sure = true
      this.moved(word)
      return [word, now]
    }
    const d = word - at
    if (d === 0 || (d > 0 && d <= ON)) {
      if (two) this.sure = true
      this.moved(word)
      return [word, now]
    }
    if (d < 0 && d >= -BACK) {
      this.jump = null
      return [null, now]
    }
    // the words just said read on from the marker (it had fallen behind): there at once, however far
    if (said !== null && said[0] <= at + 1 && word > at) {
      if (two) this.sure = true
      this.moved(word)
      return [word, now]
    }
    // ...or, in the next phrase, from a phrase placed far ahead: the reciter is there
    const f = this.far
    if (said !== null && f !== null && this.phrases > f.since && said[0] >= f.w0 - NEAR && said[0] <= f.w1 + 1 && word >= f.w1) {
      this.sure = true
      this.moved(word)
      return [word, now]
    }
    // said again from the start of the phrase just placed (going over it once more, the most common way back): there
    // at once, the reciter sees it follows them
    const lp = this.last
    if (said !== null && lp !== null && word < at && said[0] >= lp[0] - 1 && said[0] <= lp[0] + 1 && word <= lp[1]) {
      this.moved(word)
      return [word, now]
    }
    if (said === null) {
      // not sure, but back where the marker had already got to (it went back for an alike phrase): there again
      const top = this.top
      if (top !== null && at < top - BACK && word >= top - BACK && word <= top + ON) {
        this.moved(word)
        return [word, []]
      }
      return [null, []]
    }
    // the place not heard for sure yet: where the marker is was only a guess at where the reciter would begin (the
    // start, a word tapped, another surah gone to), the first words heard for sure are where they did, however far
    if (two && !this.sure) {
      this.sure = true
      this.moved(word)
      return [word, now]
    }
    const j = this.jump
    if (j !== null && this.agrees(word)) {
      j.w = word
      j.n++
      j.said.push(said)
      // far: once the next phrase reads on from there, or the reciter clearly reads on there in this one
      if (j.n >= 2 && (!j.far || this.phrases > j.since || (j.n >= 4 && j.w - j.first >= READ_ON))) {
        this.sure = true
        this.moved(word)
        return [word, j.said]
      }
      return [null, []]
    }
    this.jump = { w: word, first: word, n: 1, said: [said], far: this.isFar(at, word), since: this.phrases }
    return [null, []]
  }

  /** A phrase ended, placed at words `w0`..`w1`, with the marker on word `at`. Returns the word the marker goes to
   * (null: it stays). The phrase is placed after the voice comes back, a long one later still: a marker already a little
   * past its end stays there. One that reads on from the marker is not a jump: the marker goes to its end. */
  private placed(at: number | null, w0: number, w1: number, found: boolean): number | null {
    this.ended()
    this.last = [w0, w1]
    const sure = this.sure
    this.sure = true // a phrase placed: the place is heard for sure
    if (at === null || found || at === w1) {
      this.moved(w1)
      return w1
    }
    if (at - w1 > 0 && at - w1 <= PAST) {
      this.jump = null
      return null
    }
    if (w0 <= at + 1 && w1 > at) {
      this.moved(w1)
      return w1
    }
    if (sure && this.isFar(at, w1)) {
      this.jump = { w: w1, first: w1, n: 1, said: [], far: true, since: this.phrases - 1 } // the next phrase must read on from it
      this.far = { w0, w1, since: this.phrases - 1 }
      return null
    }
    this.moved(w1)
    return w1
  }

  private isFar(at: number, w: number): boolean {
    return w - Math.max(at, this.top ?? at) > FAR
  }

  private agrees(w: number): boolean {
    const j = this.jump
    // after a phrase placed far, the first words heard of the next one may already be a few on
    return j !== null && w - j.w >= -NEAR && w - j.w <= (j.said.length ? ON : 2 * ON)
  }
}
