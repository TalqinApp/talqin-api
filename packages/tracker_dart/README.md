# talqin_tracker (Dart)

Follows a Quran recitation on a phone: the Dart copy of `@talqin/tracker` (`../tracker`, TypeScript) for talqin-app.
It gives exactly the same answers as the TypeScript copy and the server's own search (`talqin/locate.py`), checked
case by case and clip by clip (below). Plain Dart, no Flutter: its tests run with `dart`.

- `lib/src/edlib.dart`: the three edlib alignments the search uses (64-bit blocks, as edlib itself).
- `lib/src/locate.dart`: `talqin/locate.py` (follow, read on, candidates, clear).
- `lib/src/sounds.dart`: the Quran as sounds, as the server sends it (`GET /v1/riwayat/{id}/sounds`).
- `lib/src/hearing.dart`: the streaming model through a recognizer the app gives (sherpa-onnx's, in talqin-app).
- `lib/src/tracker.dart`: the server's live rules (`talqin/session.py`): the marker, the words just said, finding the
  ayah, the jump to the next word after a pause, phrases cut at pauses, a phrase from another surah offered
  (`elsewhere`).
- `lib/src/steady.dart`: where the app's marker goes from the tracker's messages (it waits before going back or
  jumping), the same as `../tracker/src/steady.ts`.
- `lib/src/protocol.dart`: the API's messages and answers (`docs/protocol.md`).

Native only (phones, computers): it uses Dart's 64-bit integers.

## Keep it the same as the other two

A change here goes into `../tracker` (TypeScript) and the Python the same way (and the other way round). Then, from
this folder, after `dart pub get` once:

- `dart run test/edlib_parity.dart cases.json`: the alignments against Python's edlib (cases from
  `../tracker/test/edlib_cases.py`): "all the same as edlib".
- `dart run test/replay_follow.dart sounds.json clips.jsonl out.jsonl`: the search on recorded hearing, clip by clip.
  [talqin-asr](https://github.com/TalqinApp/talqin-asr)'s `scripts/asr/test_following_device.py` prepares the files and compares Python,
  TypeScript and Dart: 0 clips decided differently.
- `dart run test/replay_trace.dart <bundle> trace.jsonl`: the live rules and the marker step by step against the
  TypeScript copy on whole recordings (the trace from `npm run test:trace` in `../tracker`): "all the same as the
  TypeScript tracker (messages and marker)".
- `dart analyze`.
