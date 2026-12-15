# Talqin API

AI Quran recitation recognition and mistake detection: the engine and the API that the Talqin web page and app talk to.

It runs the Talqin models and adds what is needed around them: pause detection, finding the place in the Quran, the mistake checker, and the API. The riwayah is a setting (`talqin/riwayat/`): Warsh, Azraq path, for now.

Talqin is three repos:

- **talqin-api** (this one): the engine and the API, in Python, plus the on-device following: `@talqin/tracker` (`packages/tracker`, TypeScript, for the web page) and its Dart copy `talqin_tracker` (`packages/tracker_dart`, for the app).
- **talqin-mobile**: the app, on phones and at web.talqin.app; it calls this API.
- **talqin-mobile**: the phone app.

## Two servers

- **The production API** (`talqin/core`, at `core.talqin.app`, on a CPU server): the Quran's text and sounds, the
  streaming model's files; each device follows its reciter itself. No big model and no PyTorch
  (`requirements-core.txt`); it runs in Docker (`deploy/README.md`).
- **The judging server** (`talqin/api`, what `./run.sh` starts, on a GPU): the big model, which checks mistakes. The
  production server relays each checking recitation to it, through a waiting line, an hour a day for each account
  (`talqin/core/line.py`, `judge.py`, `plans.py`); it can be another computer, reached through a private tunnel.

## What it does

- Check a recitation from memory: every word gets a verdict (correct, tashkeel mistake, letter mistake, missing, unsure), and extra words are marked. A marked word comes with every correct way of saying it.
- Follow a recitation, from the microphone or an audio file, word by word (faster: no mistake checking).
- Find an ayah from a few recited words.
- With the optional streaming model, the reciter's own phone or computer follows them and finds the ayah: the server only judges the phrases (see "Following on the device" below).

## Requirements

- Linux (tested) or Windows (not tested yet, see below)
- Python 3.11
- Node.js 18 or newer and Dart 3.5 or newer, only for the trackers' tests (`packages/tracker`, `packages/tracker_dart`)
- About 3 GB of free RAM
- Optional: an NVIDIA GPU with about 2 GB of free memory

## Installation on Linux

1. Get the code:

   ```
   git clone https://github.com/TalqinCore/talqin-api.git
   cd talqin-api
   ```

2. Create a Python environment and activate it:

   ```
   python3 -m venv .venv
   source .venv/bin/activate
   ```

3. Install PyTorch, the build for your machine:

   ```
   # CPU only
   pip install torch==2.6.0 torchaudio==2.6.0 --index-url https://download.pytorch.org/whl/cpu

   # NVIDIA GPU (CUDA 12.4, driver 525 or newer)
   pip install torch==2.6.0 torchaudio==2.6.0 --index-url https://download.pytorch.org/whl/cu124
   ```

4. Install the rest:

   ```
   pip install -r requirements.txt
   ```

5. Download the Talqin Warsh model (link coming soon) into `models/talqin_model_v1_0/` (this is the first version). The folder needs four files: `config.json`, `model.safetensors`, `vocab_beta.json` and `preprocessor_config.json`.

   Optional: the Talqin Warsh streaming model (link coming soon) into `models/talqin_stream_v1_0/`, with its two files `model.int8.onnx` and `tokens.txt`. With it, the web page and the app follow the reciter on their own device (see "Following on the device" below). Without it, everything works as before.

6. Start it, with the environment still active:

   ```
   ./run.sh
   ```

   The API answers at http://localhost:8000, and lists its addresses at http://localhost:8000/docs. For the app, run talqin-mobile with this address (see its README).

The first start takes a few minutes: it builds the Quran index (`data/warsh/index.json`). Later starts take a few seconds.

Options:

```
./run.sh                            the default model
./run.sh /path/to/model             another model folder
./run.sh --int8                     the model compressed to 8 bits (see "Slow computers" below)
./run.sh --int8 /path/to/model      both
./run.sh --network                  also open to other devices, at this computer's IP (see below)
./run.sh --stream /path/to/model    another streaming model folder (default models/talqin_stream_v1_0)
```

## Installation on Windows (not tested)

The setup has not been tested on Windows yet. The steps below should work; if something fails, please open an issue.

1. Install these first:
   - Python 3.11 from https://www.python.org (tick "Add python.exe to PATH")
   - Node.js 18 or newer from https://nodejs.org (only for the tracker's tests)
   - Git from https://git-scm.com
   - Microsoft C++ Build Tools from https://visualstudio.microsoft.com/visual-cpp-build-tools/ (choose "Desktop development with C++"). One of the packages, edlib, has no ready-made Windows build, so pip builds it with these tools.

2. Get the code, in PowerShell:

   ```
   git clone https://github.com/TalqinCore/talqin-api.git
   cd talqin-api
   ```

3. Create a Python environment and activate it:

   ```
   py -3.11 -m venv .venv
   .venv\Scripts\Activate.ps1
   ```

   If PowerShell refuses to run the activation script, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, then try again.

4. Install PyTorch and the rest, with the same commands as on Linux (steps 3 and 4 above).

5. Download the Talqin Warsh model into `models\talqin_model_v1_0\`, as on Linux (step 5 above), and optionally the streaming model into `models\talqin_stream_v1_0\`.

6. Start it, with the environment still active:

   ```
   python -m uvicorn talqin.api.app:app --host 127.0.0.1 --port 8000
   ```

   The API answers at http://localhost:8000 (its addresses at http://localhost:8000/docs). The first start builds the Quran index, which takes a few minutes.

To run another model folder, or the model compressed to 8 bits, set these before the start command:

```
$env:MODEL_DIR = "C:\path\to\model"
$env:INT8 = "1"
$env:STREAM_MODEL_DIR = "C:\path\to\streaming\model"
```

To open it to other devices (see below), start it with `--host 0.0.0.0` instead of `--host 127.0.0.1`.

## Settings

`./run.sh` sets most of them. All are environment variables:

| Setting                                     | What it does                                                                                                                                                                                                                                                     |
| ------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `MODEL_DIR`                                 | The judging model's folder (default `models/talqin_model_v1_0`)                                                                                                                                                                                                  |
| `STREAM_MODEL_DIR`                          | The streaming model's folder (default `models/talqin_stream_v1_0`); without one, the server follows the reciter                                                                                                                                                  |
| `INT8=1`                                    | The judging model compressed to 8 bits, on the CPU                                                                                                                                                                                                               |
| `TALQIN_RIWAYAT`                            | The riwayat to load, the first being the default (`warsh`)                                                                                                                                                                                                       |
| `WARSH_MODEL_DIR`, `WARSH_STREAM_MODEL_DIR` | A riwayah's own model folders (`<ID>_...`), when several are loaded                                                                                                                                                                                              |
| `TALQIN_ORIGINS`                            | Web pages at other addresses allowed to call the API, comma-separated (`https://talqin.app`), or `*` for any. Default: talqin-web's `npm run dev` on this computer. A page at the API's own address (behind the same proxy) is always allowed, and so is an app. |

## The API

```
GET /v1/riwayat                          the riwayat this server has, with their models
GET /v1/riwayat/{id}                     one of them
GET /v1/riwayat/{id}/quran               the text to show: surahs, ayah markers, Mushaf pages, every word
GET /v1/riwayat/{id}/sounds              the Quran as sounds, for following on the device
GET /v1/files/stream/{version}/{name}    the streaming model's files
WS  /v1/riwayat/{id}/recite              one recitation: audio in, the place and the verdicts out
```

Every message is described in `docs/protocol.md`, and FastAPI shows the addresses at http://localhost:8000/docs. The TypeScript types are in `packages/tracker/src/protocol.ts`.

## Using it from another device

By default only the computer that runs it can reach the API. Start it with `./run.sh --network` to open it to the other devices on your network too. It prints its address there, like http://192.168.1.100:8000.

- The firewall must let port 8000 in. With ufw on Linux: `sudo ufw allow 8000/tcp`.
- The app on another device needs the API's address (talqin-mobile: `--dart-define=TALQIN_API=...`), and a web page at another address needs `TALQIN_ORIGINS` here.
- Browsers allow the microphone only on https, or on the computer itself (localhost). For the microphone on other devices, put the page and the API behind a reverse proxy that serves them over https (for example Nginx Proxy Manager or Caddy), with WebSocket support turned on.
- There is no login: anyone who can reach this computer on port 8000 can use the API. Use it on a network you trust, or through a VPN.

## Speed

Tested on two machines, timing how long the model takes to hear a stretch of recitation:

- NVIDIA GTX 1050 Ti (4 GB): 10 seconds of audio in 0.66 s, 20 seconds in 1.5 s. It uses 1.6 GB of GPU memory and 1.1 GB of RAM.
- AMD Ryzen 5 3600 (6 cores, CPU only): 10 seconds of audio in 2.0 s, 20 seconds in 4.4 s. It uses 2.9 GB of RAM.

With the GPU, verdicts come about a second after each pause. With the CPU only, they come a few seconds after, and the live "you are here" marker moves less smoothly (when the server follows the reciter). Newer GPUs and CPUs are faster.

### Slow computers

`./run.sh --int8` compresses the model to 8 bits when it loads. It always runs on the CPU, even when there is a GPU, because 8-bit models only run on the CPU.

- The API uses about 1.7 GB of RAM instead of about 3 GB. While the model loads, it briefly needs about 3.6 GB.
- In a first test with 2 CPU threads, it was about 1.2 times faster (a 10.5 second clip in 4.0 s instead of 5.0 s).
- Its accuracy is still being measured on the test reciters, so it may flag a few more words than the full model.

`GET /v1/riwayat/{id}` says `"int8": true` then.

## Following on the device

With the streaming model installed, the page (or the app) runs a small model (22 million parameters, 25 MB) on the reciter's own phone or computer: in a browser, in a background thread with sherpa-onnx's WebAssembly runtime. It hears the microphone in slices of 0.32 s, writes each sound about 0.4 s after it is said, and `@talqin/tracker` runs the same search as the server on it (`talqin/locate.py`, ported to TypeScript and checked to give the same answers). So:

- The marker follows the reciter smoothly, about 0.3 s at a time, with no waiting on the network, and moves to the next word as the voice comes back after a pause.
- Following and finding an ayah run entirely on the device: the voice is not even sent to the server.
- Reciting from memory, the server only judges each phrase at the pause, with the main model; it no longer re-hears the reciter live. If a judged phrase is somewhere else entirely than the device's marker, the marker moves there (free: the server heard that phrase anyway).

The model was trained with noise, a phone's sound range and other room effects, so it also follows in an ordinary room, not only on studio recordings.

The model is downloaded once (25 MB, plus 3.4 MB for the runtime) and kept by the browser. A new model gets a new address, so it is downloaded once again.

It is used only where it can keep up. The browser must support WebAssembly SIMD (Chrome 91, Safari 16.4, Firefox 89 or newer), and a short speed test on first use must show at least 1.5 times faster than real time. Measured: iPhone 13 15x, Ryzen 5 3600 13.8x, Core i5-4210U laptop 7.5x, Realme 11 3.5x; a phone with Chrome 79 cannot run it. If the device falls more than 1.5 s behind during a recitation, the server takes over for the rest of it. Audio files are always heard on the server.

The streaming model hears less exactly than the main model, so the verdicts always come from the main model.

## How it works

1. Pause detection (`talqin/vad.py`): the audio is cut at the reciter's pauses, because the model works on pause-to-pause pieces. It uses Silero VAD plus a loudness check, because long madd vowels and melodic voices fool the voice detector: once a stretch of voice has started, it goes on until the sound drops back to the room's silence.
2. Hearing (`talqin/asr.py`): the model writes down the sounds it heard in each piece (60 sounds: letters, doubled letters, short and long vowels), each with a confidence and a time.
3. Finding the place (`talqin/locate.py`): the whole Quran is kept as one long string of sounds, and what was heard is searched in it with edlib. While the reciter goes on, the search starts from where they were and prefers reading on. When a phrase does not fit there, the rest of the reciter's surah is searched, then the rest of the Quran. A recitation's first phrase may be anywhere; after that, a phrase from another surah is not followed but offered (the piece's `elsewhere`: the page asks the reciter whether to go there).
4. Checking (`talqin/checker.py`, only when reciting from memory): every word gets a verdict: correct, tashkeel mistake, letter mistake, missing, or unsure (a difference heard with under 80% confidence, or a word that is right only with a stop at a Mushaf stop sign where no pause was heard). Extra words between words are marked too. A marked word comes with every correct way of saying it, with when each applies (reading on, after a stop, stopping on it).
5. Correct readings (`talqin/quran.py`, `talqin/labels.py`): a word counts as correct if it matches any correct way of reading it: waqf or wasl at the reciter's stops, the basmala joined to the surah, and the riwayah's khilaf options. These come from the Quranic Phonemizer.
6. The riwayah (`talqin/riwayat/`): its Mushaf text, phonemizer settings, khilaf, stop signs, basmala, istiʿādha, labels and models, in one file per riwayah.
7. Live results (`talqin/session.py`, `talqin/api/`): a client sends the audio over a WebSocket and gets back the current place while the reciter speaks, and the verdicts at each pause. When following, as the voice comes back after a pause the marker moves at once to the next word (a guess until the model hears it), unless the reciter often goes back to repeat.
8. Following on the device (`packages/tracker`, `talqin/stream.py`): the same live results, from the streaming model on the device (see above). The server sends its Quran index as sounds (`/v1/riwayat/{id}/sounds`) so that both search exactly the same thing. The packages also hold the marker the pages show (`steady.ts`, `steady.dart`): it steps on at once, but goes back or jumps only when the tracker says so twice, so it does not jump to a look-alike ayah and back.

## Adding a riwayah

1. A file in `talqin/riwayat/` like `warsh.py`, added to `ALL` in `talqin/riwayat/__init__.py`.
2. Its Mushaf text (the King Fahd Complex's JSON) in `data/<id>/`.
3. Its models, in `models/` (or `<ID>_MODEL_DIR` and `<ID>_STREAM_MODEL_DIR`).
4. `TALQIN_RIWAYAT=warsh,<id>`. Its index is built at the first start (`python -m talqin.quran <id>` builds it by hand).

## Tests

To check the engine on a recording without a browser, run `python -m talqin.check recitation.flac`, or add `--from 2:1` to check it as recited from memory from that ayah. It prints where each piece was found and the words it flagged. With no recording, it runs its checks with no audio (look-alike ayahs followed in order, a stop missed at a Mushaf stop sign).

The on-device trackers' tests (they must give exactly the server's answers) are described in `packages/tracker/README.md` and `packages/tracker_dart/README.md`.

## The model

This API uses the Talqin Warsh model. How the model was built and trained, and its test results, are in its own repo (link coming soon).

## AI, not a teacher

Mistake detection is an artificial intelligence model that may make mistakes. It is for assistance only and must not be
relied upon. It is not a replacement for a proficient, authorized teacher, because the Quran is only received through
oral transmission (mushafahah).

## Limits

- Verdicts come at each pause, not word by word.
- Madd lengths and tajweed rules (tafkhim, imala, ghunna, qalqala) are not judged yet.
- Only the Warsh reading, Azraq path, so far.
- Tested on professional reciters. Home microphones and learners have not been tested much yet.

## Credits

- muaalem by obadx, the model the Talqin Warsh model was trained from: https://huggingface.co/obadx/muaalem-model-v3_2 and https://github.com/obadx/quran-muaalem
- recitations-segmenter by obadx, used to prepare the Talqin Warsh model's training recordings: https://github.com/obadx/recitations-segmenter
- Quranic Phonemizer by QUD Technologies, for the sounds of every word: https://github.com/QUD-Technologies/quranic-phonemizer
- Silero VAD, for pause detection: https://github.com/snakers4/silero-vad
- edlib, for fast alignment (and copied to TypeScript for the device): https://github.com/Martinsos/edlib
- icefall by k2-fsa, the Zipformer recipe the streaming model was trained with: https://github.com/k2-fsa/icefall
- King Fahd Glorious Quran Printing Complex, for the Warsh Quran text: https://qurancomplex.gov.sa
- Hugging Face Transformers, PyTorch and FastAPI
- Tafsir Center for Quranic Studies, for the tafsirs (CC BY 4.0): https://tafsir.net

## Licence

The code is free software under the [GNU Affero General Public License v3](LICENSE): use it, change it and share it; a
changed version offered to others, on a server too, must share its code the same way. The name "Talqin" and its logo are
not included. The Quran text, the tafsirs and the models are others', under their own terms: [NOTICE](NOTICE).

Helping: [CONTRIBUTING.md](CONTRIBUTING.md). A security problem: [SECURITY.md](SECURITY.md).
