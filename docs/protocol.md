# The Talqin API

What a client (talqin-mobile, on phones and at web.talqin.app) sends and receives. FastAPI also shows the plain addresses at `/docs`. The
TypeScript types of all of it are in `packages/tracker/src/protocol.ts` (`@talqin/tracker`).

A riwayah is named by its id: `warsh` for now (see `talqin/riwayat/`).

## Addresses

| Address | Answer |
|---|---|
| `GET /v1/riwayat` | The riwayat this server has: a list of `RiwayahInfo` (below), the default one first |
| `GET /v1/riwayat/{id}` | One `RiwayahInfo` |
| `GET /v1/riwayat/{id}/quran` | The text to show (`QuranData`): surahs, ayah markers, Mushaf page and juz of every ayah, every word |
| `GET /v1/riwayat/{id}/sounds` | The Quran as sounds, for following on the device (404 when the riwayah has no streaming model) |
| `GET /v1/files/stream/{version}/{name}` | The streaming model's files (`model.int8.onnx`, `tokens.txt`); a version never changes, so cache them for good |
| `WS /v1/riwayat/{id}/recite` | One recitation (below) |
| `GET /v1/config` | The production server (`talqin.core`): `{website, min_app}`, the oldest app version it still serves |
| `.../v1/me/...` | The production server: each signed-in reader's progress (below) |

- `quran` and `sounds` are sent gzipped with an ETag: a client that has them already gets "304 not modified".
- `RiwayahInfo`: `{id, name, short, model: {name, device, int8}, mistakes, stream, audio}`. `stream` is null without a
  streaming model, else `{name, version, size, model, tokens}`, `model` and `tokens` being the paths of its two files
  on this server. `mistakes`: whether this server can check mistakes (missing from older servers, which always can).
  The production server says true only to apps from 1.3.0 on (their requests carry `X-Talqin-App: <version>`), and
  only while its judge answers. `audio`: the formats a recitation's audio may come
  in, `["float32", "int16"]` (missing from older servers, which read float32 only).
- Web pages at other addresses may call the API when they are listed in `TALQIN_ORIGINS` (CORS, and the same check for
  the WebSocket). A page at the API's own address (behind the same proxy) is always allowed, and so is an app (it
  sends no `Origin`).
- The addresses from before `/v1` (`/api/quran`, `/api/info`, `/api/sounds`, `/api/stream/...`, `/api/ws`) still
  answer for the default riwayah, for pages built before. They will go.

## A reader's progress: `/v1/me` (production server)

Each request carries the Firebase ID token of the app's Google sign-in (`Authorization: Bearer <token>`); the server
keeps only the account's id (uid). 401: no valid sign-in; 503: this server keeps no accounts. 403 `plan`: the
reader's plan does not open it (for apps from 1.3.0 on: `sessions` need statistics, the `plans` document
memorization, the `wird` document streaks; `bookmarks` are for everyone). `GET /v1/plans` (no sign-in): the plans,
what each opens, how much, and their prices.

| Address | Body / answer |
|---|---|
| `POST /v1/me/sessions` | `{sessions: [...]}`: recitations (the app's `activity.dart` lines, `{id, day, at, r, m, s, w}`), each kept once by its `id`; at most 1000 a time |
| `GET /v1/me/sessions?after=N` | `{sessions, after, more}`: the recitations kept after `N` (0: all), `after` to ask from next time |
| `GET /v1/me/docs/{kind}` | `{version, data}` (`kind`: `plans`, `wird` or `bookmarks`; version 0 and data null: none yet) |
| `PUT /v1/me/docs/{kind}` | `{version, data}`: the next version, written only over `version` (the one read); else 409 with `detail: {version, data}`, the newer one to merge |
| `GET /v1/me` | `{sessions, docs}`: how many recitations, which documents |
| `GET /v1/me/plan` | The reader's plan: `{plan, ends, trial: {available, ends, days_left}, features, limits: {words_day, hours_week}, used: {words_today, hours_week}, left: {words, hours}, resets, checking_now}` (`plan`: free, trial, basic, medium, pro; null limits and left: not counted) |
| `GET /v1/me/mistakes?before=ID` | Pro: `{mistakes: [{id, at, riwayah, word, verdict, expected, heard}], more}`, newest first, 100 at a time |
| `GET /v1/me/mistakes/{id}.flac` | Pro: one mistake's clip |
| `GET /v1/me/mistakes/stats` | Pro: `{words: [{word, count}], kinds, letters: [{letter, count}], weeks: [{week, mistakes, per_100_words}]}` |
| `DELETE /v1/me/mistakes` | All the saved mistakes |
| `DELETE /v1/me` | Everything kept for the account (the app asks first when the reader deletes it) |

## A recitation: `WS /v1/riwayat/{id}/recite`

The client opens the WebSocket, sends `start`, then the audio as binary frames (16 kHz, mono, float32, any length;
the page sends 0.1 s at a time from the microphone, 1 s at a time from a file), then `stop`. The server answers as it
hears. With `"audio": "int16"` in `start` (to a server whose `RiwayahInfo.audio` has it), the frames are 16-bit
little-endian PCM instead, read as int16 / 32768: half the traffic, the same samples from a 16-bit microphone, so the
same verdicts. Without it, float32 as before (older apps). Each `start` sets the format for the frames after it.

### Client to server

| Message | Meaning |
|---|---|
| `{"type": "start", "source": "mic" \| "file", "word": w \| null, "check": true \| false, "tracker": "device", "audio": "int16", "range": [w0, w1], "near": [w0, w1]}` | A new recitation. `word`: the first word (index in the whole Quran, a basmala word too), or null to find the place. `check`: judge every word (reciting from memory); false only follows the place. `tracker`: the device follows the reciter itself (mic only, below). `audio`: the frames are 16-bit PCM (optional; float32 without it). `range`: a lesson's first and last word (optional; the production server): only they are searched, so the reciter is never taken elsewhere. `near`: the first and last word of the pages in view (optional; the production server), with `word` null: the reciter is looked for there first (from 14 sounds), elsewhere only from 25 sounds and when it fits clearly better. |
| binary frame | Audio (float32, or 16-bit PCM after a start with `"audio": "int16"`) |
| `{"type": "stop"}` | The end: the last phrase is judged, then `done` |
| (in `start`, production server) `"app": "1.3.0", "auth": "<Firebase ID token>", "phone": "<id>"` | With `check`: who recites (their plan decides whether, and how much, they check) and from which app; the judge never sees them |
| `{"type": "seek", "word": w}` | The reciter is about to say word `w` (picked from the candidates, or tapped) |
| `{"type": "place", "t": s, "w0": w, "w1": w, "found": true}` | With `tracker: device`: where the device heard the reciter (words `w0`..`w1`, at second `s` of the audio); `found` when it just found the place |
| `{"type": "tracker", "device": false}` | With `tracker: device`: the device fell behind; the server follows from now on |

### Server to client

| Message | Meaning |
|---|---|
| `{"type": "started"}` | `start` was received |
| `{"type": "interim", ...}` | While the reciter speaks (mic only, and not with `tracker: device`): `word` the last word heard (the marker), `said` [w0, w1] the words just recited (only when the place is sure), `skipped` those of them left out (not recited), `found` true when the place was found just now (also when it was lost: not heard near the reciter for 1.5 s, the whole Quran is searched as they speak), `candidates` the likely places while it is unknown, `next` (following) the word the reciter is probably starting as the voice comes back after a pause, `elsewhere` (a candidate) heard in another surah while still speaking (as the piece's `elsewhere`, without waiting for the pause) |
| `{"type": "piece", ...}` | At each pause, the phrase: `t0`, `t1` (seconds), `heard` (in Arabic letters), and when it was placed `w0`, `w1`, `score`, `words` (a verdict per word: `w`, `v` = ok \| tashkeel \| letter \| missing \| unsure, `t0`, `t1`, and for a flagged word `exp`, `got`, `conf`, `why`, `ways`), `extras` (extra words), `skipped` (words left out: reciting from memory, those jumped over before the phrase; following, those of w0..w1 not heard, which are not in `words`); else `candidates`. `special`: `istiadha` or `basmala`. `found`: placed by searching the whole Quran. `elsewhere` (a candidate): heard in another surah than the reciter's after the recitation's first phrase (a phrase of 20 sounds or more, placed there over 3 words or more); not placed, the client asks the reciter whether to go there (then `seek`). A phrase that starts where the reciter is and goes on with other words (an ayah that begins like another one) is placed only as far as its words fit, and may carry `elsewhere` too: where the rest was said. `again` (judged phrases): [[w0, w1], ...], the words of each pass in the order said, when the reciter went back and read on again inside the phrase; each word's verdict is the last pass's |
| `{"type": "done"}` | After `stop`, once the last phrase is out |
| `{"type": "error", "message": "..."}` | Something went wrong in the server; the recitation goes on. `mistakes-unavailable`: `check: true` on a server without the judging model (`mistakes: false` in `GET /v1/riwayat/{id}`) |
| `{"type": "queue", "position": n, "wait_s": s}` | Production server, `check: true`: waiting for a place at the judge (told again when the position changes). What the reader recites meanwhile is kept (up to 2 minutes) and judged once there is a place; `started` comes then |
| `{"type": "following", "why": "..."}` | Production server: this recitation is not judged, or no longer; the client goes on following (on the device, or with a new `start` with `check: false`). `why`: `busy` (the line is long), `full` (no place now), `down` (the judge stopped answering), `limit` (the plan's words or hours are used up; `resets`: when they come back), `plan` (the reader's plan has no checking), `sign-in`, `elsewhere` (the same account began a checking recitation elsewhere: one at a time per account, the newest) |

Following only (`check: false`), the words of a piece all have `v: ok`.

## Following on the device

When `GET /v1/riwayat/{id}` has a `stream`, a client that can run it (sherpa-onnx, WebAssembly in a browser or native
in an app) follows the reciter itself with `@talqin/tracker`:

1. Download the model files (`stream.model`, `stream.tokens`) and `GET /v1/riwayat/{id}/sounds`, once.
2. Feed the microphone's 16 kHz audio to the model, and its sounds to `Tracker` (the same search and rules as the
   server, checked to give the same answers): it gives the same `interim` messages (and `piece` when following).
3. Following and finding need no server at all. Reciting from memory: open the WebSocket with `check: true, tracker:
   "device"`, send the audio, and forward the device's `place` messages: the server only judges the phrases.
4. If the device falls behind, send `{"type": "tracker", "device": false}` (or start a server recitation): the
   server follows the reciter as without the device.
