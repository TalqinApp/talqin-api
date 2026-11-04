# Talqin Warsh Local

AI Quran recitation recognition and mistake detection for the Warsh reading.

التعرّف على تلاوة القرآن الكريم برواية ورش عن نافع (طريق الأزرق): تتبّع التلاوة مباشرةً، ومعرفة الآية من التلاوة، وكشف الأخطاء في الكلمات والحروف والتشكيل.

A local web app that uses the Talqin Warsh model, a speech recognition model for the Quran in the Warsh reading. It runs the model on your own computer and adds what is needed around it: pause detection, finding the place in the Quran, the mistake checker, and the web page.

## What it does

- Recite from memory (the default): the text is hidden and each word appears as you recite it. Missed words, wrong letters and wrong tashkeel are marked. Tap a marked word to see the correct form and hear your own recitation of it.
- Follow a recitation, from the microphone or an audio file, word by word, with the surah, ayah and Mushaf page. It only follows, without checking mistakes, so it is faster.
- Find an ayah by reciting a few words of it (no mistake checking either).

With the optional streaming model, your own phone or computer follows you and finds the ayah, in the browser: the marker is smoother and the server only judges the phrases (see "Following on your device" below).

## Requirements

- Linux (tested) or Windows (not tested yet, see below)
- Python 3.11
- Node.js 18 or newer (to build the web page)
- About 3 GB of free RAM
- Optional: an NVIDIA GPU with about 2 GB of free memory

## Installation on Linux

1. Get the code:

   ```
   git clone https://github.com/TalqinCore/talqin-warsh-local.git
   cd talqin-warsh-local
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

5. Download the Talqin Warsh (link coming soon) into `models/talqin_model_v1_0/` (this is the first version). The folder needs four files: `config.json`, `model.safetensors`, `vocab_beta.json` and `preprocessor_config.json`.

   Optional: the Talqin Warsh streaming model (link coming soon) into `models/talqin_stream_v1_0/`, with its two files `model.int8.onnx` and `tokens.txt`. With it, the page follows you on your own device (see "Following on your device" below). Without it, everything works as before, on this computer.

6. Start it, with the environment still active:

   ```
   ./run.sh
   ```

   Then open http://localhost:8000 and allow the microphone.

The first start takes a few minutes: it installs and builds the web page, and builds the Quran index (`data/quran_index.json`). Later starts take a few seconds.

Options:

```
./run.sh                          the default model
./run.sh /path/to/model           another model folder
./run.sh --int8                   the model compressed to 8 bits (see "Slow computers" below)
./run.sh --int8 /path/to/model    both
./run.sh --network                also open to other devices, at this computer's IP (see below)
./run.sh --stream /path/to/model  another streaming model folder (default models/talqin_stream_v1_0)
```

## Installation on Windows (not tested)

The setup has not been tested on Windows yet. The steps below should work; if something fails, please open an issue.

1. Install these first:
   - Python 3.11 from https://www.python.org (tick "Add python.exe to PATH")
   - Node.js 18 or newer from https://nodejs.org
   - Git from https://git-scm.com
   - Microsoft C++ Build Tools from https://visualstudio.microsoft.com/visual-cpp-build-tools/ (choose "Desktop development with C++"). One of the packages, edlib, has no ready-made Windows build, so pip builds it with these tools.

2. Get the code, in PowerShell:

   ```
   git clone https://github.com/TalqinCore/talqin-warsh-local.git
   cd talqin-warsh-local
   ```

3. Create a Python environment and activate it:

   ```
   py -3.11 -m venv .venv
   .venv\Scripts\Activate.ps1
   ```

   If PowerShell refuses to run the activation script, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, then try again.

4. Install PyTorch and the rest, with the same commands as on Linux (steps 3 and 4 above).

5. Download the Talqin Warsh model into `models\talqin_model_v1_0\`, as on Linux (step 5 above), and optionally the streaming model into `models\talqin_stream_v1_0\`.

6. Build the web page (the first time, and again after updating the code):

   ```
   cd web
   npm install
   npm run build
   cd ..
   ```

7. Start it, with the environment still active:

   ```
   python -m uvicorn server.main:app --host 127.0.0.1 --port 8000
   ```

   Then open http://localhost:8000 and allow the microphone. The first start builds the Quran index, which takes a few minutes.

To run another model folder, or the model compressed to 8 bits, set these before the start command:

```
$env:MODEL_DIR = "C:\path\to\model"
$env:INT8 = "1"
$env:STREAM_MODEL_DIR = "C:\path\to\streaming\model"
python -m uvicorn server.main:app --host 127.0.0.1 --port 8000
```

To open it to other devices (see below), start it with `--host 0.0.0.0` instead of `--host 127.0.0.1`.

## Using it from another device

By default only the computer that runs it can open the app. Start it with `./run.sh --network` to open it to the other devices on your network too. It prints the address to open on them, like http://192.168.1.100:8000.

- The firewall must let port 8000 in. With ufw on Linux: `sudo ufw allow 8000/tcp`.
- Browsers allow the microphone only on https, or on the computer itself (localhost). Over plain http from another device, audio files work but the microphone does not. For the microphone, put the app behind a reverse proxy that serves it over https (for example Nginx Proxy Manager or Caddy), with WebSocket support turned on.
- There is no login: anyone who can reach this computer on port 8000 can use the app. Use it on a network you trust, or through a VPN.

## Speed

Tested on two machines, timing how long the model takes to hear a stretch of recitation:

- NVIDIA GTX 1050 Ti (4 GB): 10 seconds of audio in 0.66 s, 20 seconds in 1.5 s. It uses 1.6 GB of GPU memory and 1.1 GB of RAM.
- AMD Ryzen 5 3600 (6 cores, CPU only): 10 seconds of audio in 2.0 s, 20 seconds in 4.4 s. It uses 2.9 GB of RAM.

With the GPU, verdicts come about a second after each pause. With the CPU only, they come a few seconds after, and the live "you are here" marker moves less smoothly. Newer GPUs and CPUs are faster.

### Slow computers

`./run.sh --int8` compresses the model to 8 bits when it loads. It always runs on the CPU, even when there is a GPU, because 8-bit models only run on the CPU.

- The app uses about 1.7 GB of RAM instead of about 3 GB. While the model loads, it briefly needs about 3.6 GB.
- In a first test with 2 CPU threads, it was about 1.2 times faster (a 10.5 second clip in 4.0 s instead of 5.0 s).
- Its accuracy is still being measured on the test reciters, so it may flag a few more words than the full model.

The page shows "CPU · int8" next to the model name when it is on.

## Following on your device

With the streaming model installed, the page runs a small model (22 million parameters, 25 MB) on your own phone or computer, in a background thread of the browser (sherpa-onnx's WebAssembly runtime). It hears the microphone in slices of 0.32 s, writes each sound about 0.4 s after you say it, and runs the same search as the server (`server/locate.py`, ported to TypeScript and checked to give the same answers). So:

- The marker follows you smoothly, about 0.3 s at a time, with no waiting on the network, and moves to the next word as your voice comes back after a pause.
- "Follow" and "Find an ayah" run entirely on your device: your voice is not even sent to the server.
- In "Recite from memory", the server only judges each phrase at the pause, with the main model; it no longer re-hears you live, and the marker no longer stops while a phrase is checked. If a judged phrase is somewhere else entirely than the device's marker, the marker moves there (free: the server heard that phrase anyway).

The model was trained with noise, a phone's sound range and other room effects, so it also follows in an ordinary room, not only on studio recordings.

The model is downloaded once (25 MB, plus 3.4 MB for the runtime) and kept by the browser. A new model gets a new address, so it is downloaded once again. The header shows "التتبّع على جهازك" when it is ready, and while you recite a pill shows who follows you.

It is used only where it can keep up. The browser must support WebAssembly SIMD (Chrome 91, Safari 16.4, Firefox 89 or newer), and a short speed test on first use must show at least 1.5 times faster than real time. Measured: iPhone 13 15x, Ryzen 5 3600 13.8x, Core i5-4210U laptop 7.5x, Realme 11 3.5x; a phone with Chrome 79 cannot run it. If the device falls more than 1.5 s behind during a recitation, the server takes over for the rest of it. Audio files are always heard on the server. To compare, add `?tracker=server` to the address and the server follows you as before.

The streaming model hears less exactly than the main model, so the verdicts always come from the main model. To look into a problem, add `?debug` to the address: a button then saves your last recitation as a WAV file.

## How it works

1. Pause detection (`server/vad.py`): the audio is cut at the reciter's pauses, because the model works on pause-to-pause pieces. It uses Silero VAD plus a loudness check, because long madd vowels and melodic voices fool the voice detector: once a stretch of voice has started, it goes on until the sound drops back to the room's silence.
2. Hearing (`server/asr.py`): the model writes down the sounds it heard in each piece (60 sounds: letters, doubled letters, short and long vowels), each with a confidence and a time.
3. Finding the place (`server/locate.py`): the whole Quran is kept as one long string of sounds, and what was heard is searched in it with edlib. While you recite, the search starts from where you were and prefers reading on.
4. Checking (`server/checker.py`, only when reciting from memory): every word gets a verdict: correct, tashkeel mistake, letter mistake, missing, or unsure (a difference heard with under 80% confidence, or a word that is right only if you stopped at a Mushaf stop sign where no pause was heard). Extra words between words are marked too. A marked word shows every correct way of saying it, with when each applies (reading on, after a stop, stopping on it).
5. Correct readings (`server/quran.py`, `server/labels.py`): a word counts as correct if it matches any correct way of reading it: waqf or wasl at the reciter's stops, the basmala joined to the surah, and the Warsh khilaf options. These come from the Quranic Phonemizer.
6. Live results (`server/session.py`, `server/main.py`): the page sends the audio over a WebSocket and gets back the current place while you speak, and the verdicts at each pause. When following, as your voice comes back after a pause the marker moves at once to the next word (shown lighter until the model hears it), unless you often go back to repeat.
7. Following on the device (`web/src/tracker/`, `server/stream.py`): the same live results, from the streaming model in the browser (see above). The server sends its Quran index as sounds (`/api/sounds`) so that both search exactly the same thing.
8. The page (`web/`): React, TypeScript, Vite and Tailwind CSS.

To check the engine on a recording without a browser, run `python -m server.test_engine recitation.flac`, or add `--from 2:1` to check it as recited from memory from that ayah. It prints where each piece was found and the words it flagged.

Tests of the device's tracking (the npm commands from `web/`):

- `python web/test/edlib_cases.py /tmp/cases.json` (from the repo root, with the Python environment), then `npm run test:edlib -- /tmp/cases.json`: the TypeScript copy of edlib against Python's edlib on random and real cases.
- `npm run test:follow -- sounds.json clips.jsonl out.jsonl`: the device's search on recorded hearing, clip by clip (the training repo's `scripts/asr/test_following_device.py` prepares the files and compares it with the server's search).
- `npm run test:live -- public/sherpa-onnx <streaming model folder> <bundle>`: the real WebAssembly model and the tracker on whole recordings, as a phone would run them (see the top of `web/test/replay_live.ts`).

## The model

This app uses the Talqin Warsh model. How the model was built and trained, and its test results, are in its own repo (link coming soon).

## Limits

- Verdicts come at each pause, not word by word.
- The streaming model was trained on professional studio recitations; phones in noisy rooms have not been tested much yet.
- Madd lengths and tajweed rules (tafkhim, imala, ghunna, qalqala) are not judged yet.
- Only the Warsh reading, Azraq path.
- Tested on professional reciters. Home microphones and learners have not been tested much yet.

## Credits

- muaalem by obadx, the model the Talqin Warsh model was trained from: https://huggingface.co/obadx/muaalem-model-v3_2 and https://github.com/obadx/quran-muaalem
- recitations-segmenter by obadx, used to prepare the Talqin Warsh model's training recordings: https://github.com/obadx/recitations-segmenter
- Quranic Phonemizer by QUD Technologies, for the Warsh sounds of every word: https://github.com/QUD-Technologies/quranic-phonemizer
- Silero VAD, for pause detection: https://github.com/snakers4/silero-vad
- edlib, for fast alignment (and copied to TypeScript for the device): https://github.com/Martinsos/edlib
- sherpa-onnx by k2-fsa (Apache License 2.0), with ONNX Runtime (MIT License), to run the streaming model in the browser: https://github.com/k2-fsa/sherpa-onnx
- icefall by k2-fsa, the Zipformer recipe the streaming model was trained with: https://github.com/k2-fsa/icefall
- King Fahd Glorious Quran Printing Complex, for the Warsh Quran text and the Uthmanic Warsh font: https://qurancomplex.gov.sa
- Almarai font from Google Fonts
- The basmala of the loading screen: "Bismillah.svg" by Frater5, Wikimedia Commons, CC BY-SA 3.0: https://commons.wikimedia.org/wiki/File:Bismillah.svg
- Hugging Face Transformers, PyTorch, FastAPI, React, Vite and Tailwind CSS
