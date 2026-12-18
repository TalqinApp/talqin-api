# @talqin/tracker

Follows a Quran recitation on the device (a browser, a phone app): the streaming model's sounds are placed in the
Quran by the same search as the Talqin API's server (`talqin/locate.py`), so the marker moves, the ayah is found and
the phrases are placed without the server. Used by talqin-app in the browser; on phones it uses the Dart copy,
`../tracker_dart`: a change here goes there too (and into the Python), and the tests below show they still agree.

- `edlib.ts`: the three edlib alignments the search uses, giving exactly edlib's answers.
- `locate.ts`: `talqin/locate.py`, line for line (follow, read on, candidates, clear).
- `sounds.ts`: the Quran as sounds, as the server sends it (`GET /v1/riwayat/{id}/sounds`).
- `hearing.ts`: the streaming model through sherpa-onnx's recognizer API: audio in, sounds with their times out.
- `tracker.ts`: the server's live rules (`talqin/session.py`): the marker, the words just said, finding the ayah, the
  jump to the next word after a pause, phrases cut at pauses, a phrase from another surah offered (`elsewhere`).
- `steady.ts`: where the page's marker goes from the tracker's messages (it waits before going back or jumping);
  the same as `../tracker_dart/lib/src/steady.dart`, used in the browser (phones use the Dart one).
- `protocol.ts`: the API's messages and answers (`docs/protocol.md`).

It is TypeScript source, no build step: Vite (the web page) compiles it.

## Use

```ts
import { Hearing, Locator, recognizer, Sounds, Tracker } from '@talqin/tracker'

const sounds = new Sounds(await (await fetch(`${api}/v1/riwayat/warsh/sounds`)).json())
const tracker = new Tracker(sounds, new Locator(sounds), sura, ayah) // sura/ayah of every word, from .../quran
const hearing = new Hearing(recognizer(runtime, '/model.onnx', '/tokens.txt'), sounds)
hearing.begin()
tracker.start(null, { find: true, jumps: true, pieces: true, places: false })
// for every 0.1 s of 16 kHz audio:
for (const msg of tracker.update(pcm, hearing.feed(pcm), hearing.fedS)) show(msg) // interim / piece messages
```

talqin-app runs it in a Web Worker (`web_ear/worker.ts` there), with sherpa-onnx's WebAssembly runtime.

## Tests

From this folder, after `npm install --no-bin-links` (the Python side from the repo root, with its environment):

- `python packages/tracker/test/edlib_cases.py /tmp/cases.json`, then `npm run test:edlib -- /tmp/cases.json`: the
  alignments against Python's edlib, case by case (random and real).
- `npm run test:follow -- sounds.json clips.jsonl out.jsonl`: the search on recorded hearing, clip by clip. The training
  repository's (not public) `scripts/asr/test_following_device.py` prepares the files and compares it with the server's
  search.
- `npm run test:live -- <talqin-app>/web/ear/sherpa-onnx <streaming model folder> <bundle>`: the real WebAssembly model
  and the tracker on whole recordings, as a phone would run them (see the top of `test/replay_live.ts`).
- `npm run test:trace -- <runtime dir> <model dir> <bundle> trace.jsonl`: what this tracker did on whole recordings,
  step by step, and where the page's marker was, for `../tracker_dart/test/replay_trace.dart` to check the Dart copy
  against (see the top of `test/record_trace.ts`).
- `npm run test:hearing -- <runtime dir> <model dir> <bundle>` once, then `npm run test:marker -- <bundle>`: the marker
  as a reader sees it, scored against the true words (right, behind, frozen, jumps back, time to find from a wrong
  place, another surah offered, words left out shown as recited), in seconds for each change to the rules. The training
  repository's (not public) `scripts/asr/make_tracker_bundle.py` makes the bundle (with a surah change and skipped
  phrases).
- `npm run typecheck`.
