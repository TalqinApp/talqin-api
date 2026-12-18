# The Talqin API

What a client (talqin-app, on phones and at web.talqin.app) sends and receives. FastAPI also shows the plain addresses at `/docs`. The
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
| `GET /v1/files/tafsir/{version}/{tafsir}/{surah}` | The production server: a tafsir's surah, gzipped JSON, the ayahs numbered as Hafs counts them (`talqin/core/tafsir.py`); cache for good |
| `GET /v1/email-domains` | The production server: `{domains}`, the email providers an email account may use (`talqin/core/email_rules.py`) |
| `PUT /v1/devices/{id}` | The production server: what the app says of its device, for statistics (`talqin/core/devices.py`) |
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

## A reader's progress: `/v1/me` (production server)

Each request carries the Firebase ID token of the app's sign-in, with Google or an email (`Authorization: Bearer <token>`); the server
keeps the account's id (uid), name and email. 401: no valid sign-in; 503: this server keeps no accounts. An account may
be open on any number of devices at once. Only mistake detection is counted: an hour a day for each account, as one
computer does it for everyone. `GET /v1/plans`, `POST /v1/me/launch` and `/v1/me/device` only answer older apps.

| Address | Body / answer |
|---|---|
| `POST /v1/me/sessions` | `{sessions: [...]}`: recitations (the app's `activity.dart` lines, `{id, day, at, r, m, s, w}`), each kept once by its `id`; at most 1000 a time |
| `GET /v1/me/sessions?after=N` | `{sessions, after, more}`: the recitations kept after `N` (0: all), `after` to ask from next time |
| `GET /v1/me/docs/{kind}` | `{version, data}` (`kind`: `plans`, `wird` or `bookmarks`; version 0 and data null: none yet) |
| `PUT /v1/me/docs/{kind}` | `{version, data}`: the next version, written only over `version` (the one read); else 409 with `detail: {version, data}`, the newer one to merge |
| `GET /v1/me` | `{sessions, docs}`: how many recitations, which documents |
| `GET /v1/me/plan` | The reader's checking today: `{features, limits: {minutes_day}, used: {minutes_today}, left: {minutes}, resets, checking_now}` (null limits and left: no limit; its other fields are for older apps) |
| `GET /v1/me/mistakes?before=ID` | `{mistakes: [{id, at, riwayah, word, verdict, expected, heard}], more}`, newest first, 100 at a time |
| `GET /v1/me/mistakes/stats` | `{words: [{word, count}], kinds, letters: [{letter, count}], weeks: [{week, mistakes, per_100_words}]}` |
| `DELETE /v1/me/mistakes` | All the saved mistakes |
| `DELETE /v1/me` | Everything kept for the account (the app asks first when the reader deletes it) |

## Shared recordings and reports (production server)

Only with the reader's agreement, asked once in the app. A guest's install sends with its random id instead of a
sign-in. The forms and limits are at the top of each file.

| Address | Body / answer |
|---|---|
| `PUT /v1/me/recordings/{id}` | One recitation, a form: `meta` (JSON) and `audio` (16 kHz mono 16-bit WAV, at most 12 minutes) (`talqin/core/recordings.py`) |
| `PUT /v1/devices/{device}/recordings/{id}` | The same from a guest |
| `PUT /v1/me/publish`, `PUT /v1/devices/{device}/publish` | `{publish}`: whether the recordings may be published in an open dataset |
| `DELETE /v1/me/recordings`, `DELETE /v1/devices/{device}/recordings` | All of them |
| `POST /v1/me/reports` | A word the reader thinks was judged wrong, a form: `data` (JSON) and its `audio` (`talqin/core/reports.py`) |

`/v1/staff/...` answers only the dashboard (its key, from its own address), and `/v1/home/...` only the computer that
keeps the copies (its key): `talqin/core/staff.py`, `recordings.py`, `reports.py`, `devices.py`, `home.py`.

## A recitation: `WS /v1/riwayat/{id}/recite`

The client opens the WebSocket, sends `start`, then the audio as binary frames (16 kHz, mono, float32, any length;
the page sends 0.1 s at a time from the microphone, 1 s at a time from a file), then `stop`. The server answers as it
hears. With `"audio": "int16"` in `start` (to a server whose `RiwayahInfo.audio` has it), the frames are 16-bit
little-endian PCM instead, read as int16 / 32768: half the traffic, the same samples from a 16-bit microphone, so the
same verdicts. Without it, float32 as before (older apps). Each `start` sets the format for the frames after it.

### Client to server

| Message | Meaning |
|---|---|
| `{"type": "start", "source": "mic" \| "file", "word": w \| null, "check": true \| false, "tracker": "device", "audio": "int16", "range": [w0, w1], "near": [w0, w1]}` | A new recitation. `word`: the first word (index in the whole Quran, a basmala word too), or null to find the place. `check`: judge every word (mistake detection); false only follows the place. `tracker`: the device follows the reciter itself (mic only, below). `audio`: the frames are 16-bit PCM (optional; float32 without it). `range`: a lesson's first and last word (optional): only they are searched, so the reciter is never taken elsewhere. `near`: the first and last word of the pages in view (optional), with `word` null: the reciter is looked for there first (from 14 sounds), elsewhere only from 25 sounds and when it fits clearly better. |
| binary frame | Audio (float32, or 16-bit PCM after a start with `"audio": "int16"`) |
| `{"type": "stop"}` | The end: the last phrase is judged, then `done` |
| (in `start`, production server) `"app": "1.3.0", "auth": "<Firebase ID token>"` | With `check`: who recites (an account checks so many minutes a day) and from which app; the judge never sees them |
| `{"type": "seek", "word": w}` | The reciter is about to say word `w` (picked from the candidates, or tapped) |
| `{"type": "place", "t": s, "w0": w, "w1": w, "found": true}` | With `tracker: device`: where the device heard the reciter (words `w0`..`w1`, at second `s` of the audio); `found` when it just found the place |
| `{"type": "tracker", "device": false}` | The judging server only, with `tracker: device`: the device fell behind; the server follows from now on |

### Server to client

| Message | Meaning |
|---|---|
| `{"type": "started"}` | `start` was received |
| `{"type": "interim", ...}` | While the reciter speaks (mic only, and not with `tracker: device`): `word` the last word heard (the marker), `said` [w0, w1] the words just recited (only when the place is sure), `skipped` those of them left out (not recited), `found` true when the place was found just now (also when it was lost: not heard near the reciter for 1.5 s, the whole Quran is searched as they speak), `candidates` the likely places while it is unknown, `next` (following) the word the reciter is probably starting as the voice comes back after a pause, `elsewhere` (a candidate) heard in another surah while still speaking (as the piece's `elsewhere`, without waiting for the pause) |
| `{"type": "piece", ...}` | At each pause, the phrase: `t0`, `t1` (seconds), `heard` (in Arabic letters), and when it was placed `w0`, `w1`, `score`, `words` (a verdict per word: `w`, `v` = ok \| tashkeel \| letter \| missing \| unsure, `t0`, `t1`, and for a flagged word `exp`, `got`, `conf`, `why`, `ways`), `extras` (extra words), `skipped` (words left out: with mistake detection, those jumped over before the phrase; following, those of w0..w1 not heard, which are not in `words`); else `candidates`. `special`: `istiadha` or `basmala`. `found`: placed by searching the whole Quran. `elsewhere` (a candidate): heard in another surah than the reciter's after the recitation's first phrase (a phrase of 20 sounds or more, placed there over 3 words or more); not placed, the client asks the reciter whether to go there (then `seek`). A phrase that starts where the reciter is and goes on with other words (an ayah that begins like another one) is placed only as far as its words fit, and may carry `elsewhere` too: where the rest was said. `again` (judged phrases): [[w0, w1], ...], the words of each pass in the order said, when the reciter went back and read on again inside the phrase; each word's verdict is the last pass's |
| `{"type": "done"}` | After `stop`, once the last phrase is out |
| `{"type": "error", "message": "..."}` | Something went wrong in the server; the recitation goes on. `mistakes-unavailable`: `check: true` on a server without the judging model (`mistakes: false` in `GET /v1/riwayat/{id}`). `device-only`: `check: false` on the production server, which follows no reciter: the device does |
| `{"type": "queue", "position": n, "wait_s": s}` | Production server, `check: true`: waiting for a place at the judge (told again when the position changes). What the reader recites meanwhile is kept (up to 2 minutes) and judged once there is a place; `started` comes then |
| `{"type": "following", "why": "..."}` | Production server: this recitation is not judged, or no longer; the client goes on following on the device. `why`: `busy` (the line is long), `full` (no place now), `down` (the judge stopped answering), `limit` (the day's minutes are used up; `resets`: when they come back), `sign-in`, `elsewhere` (the same account began a checking recitation elsewhere: one at a time per account, the newest) |

Following only (`check: false`), the words of a piece all have `v: ok`.

## Following on the device

When `GET /v1/riwayat/{id}` has a `stream`, a client that can run it (sherpa-onnx, WebAssembly in a browser or native
in an app) follows the reciter itself with `@talqin/tracker`:

1. Download the model files (`stream.model`, `stream.tokens`) and `GET /v1/riwayat/{id}/sounds`, once.
2. Feed the microphone's 16 kHz audio to the model, and its sounds to `Tracker` (the same search and rules as the
   server, checked to give the same answers): it gives the same `interim` messages (and `piece` when following).
3. Following and finding need no server at all. Mistake detection: open the WebSocket with `check: true, tracker:
   "device"`, send the audio, and forward the device's `place` messages: the server only judges the phrases.
4. If the device falls behind, the app stops the recitation and says so: the production server follows no reciter.
   On the judging server, `{"type": "tracker", "device": false}` makes the server follow from there.
