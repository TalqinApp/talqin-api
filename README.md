<p align="center">
  <img src="docs/images/logo.png" width="110" alt="The Talqin logo">
</p>
<h1 align="center">Talqin API</h1>
<p align="center"><b>The engine that listens to a Quran recitation, finds its place, and checks every word.</b></p>

<p align="center">
  <a href="https://github.com/TalqinApp/talqin-api/stargazers"><img src="https://img.shields.io/github/stars/TalqinApp/talqin-api?style=flat-square&color=047857" alt="Stars"></a>
  <a href="https://github.com/TalqinApp/talqin-api/commits"><img src="https://img.shields.io/github/last-commit/TalqinApp/talqin-api?style=flat-square&color=047857" alt="Last commit"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-AGPL--3.0-047857?style=flat-square" alt="Licence: AGPL-3.0"></a>
  <img src="https://img.shields.io/badge/Python-3.11-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.11">
  <img src="https://img.shields.io/badge/Dart-tracker-0175C2?style=flat-square&logo=dart" alt="A tracker in Dart">
  <img src="https://img.shields.io/badge/TypeScript-tracker-3178C6?style=flat-square&logo=typescript&logoColor=white" alt="A tracker in TypeScript">
</p>

<p align="center">
  <a href="https://talqin.app">Website</a> ·
  <a href="https://github.com/TalqinApp/talqin-app">The app</a> ·
  <a href="docs/protocol.md">Protocol</a> ·
  <a href="https://huggingface.co/TalqinApp">Models and data (Hugging Face)</a>
</p>

<p align="center">
  <img src="docs/images/check_mistakes.gif" width="330" alt="Following & Mistake detection">
</p>

Talqin is a free and open source app that follows a Quran recitation word by word and finds its mistakes, with AI. It
runs on Android, Windows, Linux and in a browser ([web.talqin.app](https://web.talqin.app), or
[webtalqin.pages.dev](https://webtalqin.pages.dev)):
[talqin-app](https://github.com/TalqinApp/talqin-app). This repository is what is
behind it. The riwayah is Warsh from Nafi, by the path of al-Azraq, for now.

- **Follows** a reciter word by word, on their own device: pauses, repeats and jumps too.
- **Finds** an ayah anywhere in the Quran from a few words.
- **Checks** each word: missing, wrong letter, wrong tashkeel, or unsure.

## What is here

| Folder                   | What it does                                                                                                    |
| ------------------------ | --------------------------------------------------------------------------------------------------------------- |
| `talqin/`                | The engine, in Python: hears a recitation, finds its place in the Quran, and checks every word                  |
| `talqin/api/`            | The judging server: mistake detection with the big model, on a GPU                                              |
| `talqin/core/`           | The public server (`core.talqin.app`): the Quran's text, the small model's files, the readers' progress. No GPU |
| `packages/tracker_dart/` | The tracker that follows the reciter on the device, for the app                                                 |
| `packages/tracker/`      | The same in TypeScript, for the browser                                                                         |
| `docs/protocol.md`       | Every address and message                                                                                       |
| `deploy/`                | Running the public server with Docker                                                                           |

Following and finding an ayah run on the reader's own phone or browser, with a small model (26 MB): the voice does not
leave it, unless the reader agrees to share recordings to improve the models. Mistake detection sends the voice to the
server, which passes it to the judging server.

## Run the public server

It needs Docker, and no GPU. See [deploy/README.md](deploy/README.md).

## Run the judging server

It needs Linux, Python 3.11, and about 3 GB of free RAM. An NVIDIA GPU with 2 GB of free memory makes it about three
times faster.

```bash
git clone https://github.com/TalqinApp/talqin-api.git
cd talqin-api
python3 -m venv .venv && source .venv/bin/activate
pip install torch==2.6.0 torchaudio==2.6.0 --index-url https://download.pytorch.org/whl/cu124   # no GPU: .../whl/cpu
pip install -r requirements.txt
```

Then the models, in `models/`:

- `talqin_model_v1_0/`: the big model, which checks mistakes. It is not published yet.
- `talqin_stream_v1_1/`: the small model, which devices run
  ([talqin-zipformer-warsh](https://huggingface.co/TalqinApp/talqin-zipformer-warsh)):

  ```bash
  mkdir -p models/talqin_stream_v1_1 && cd models/talqin_stream_v1_1
  curl -LO https://huggingface.co/TalqinApp/talqin-zipformer-warsh/resolve/v1.1/model.int8.onnx
  curl -LO https://huggingface.co/TalqinApp/talqin-zipformer-warsh/resolve/v1.1/tokens.txt
  ```

Start it:

```bash
./run.sh                    # http://localhost:8000, its addresses at /docs
./run.sh --int8             # the big model made smaller, for a computer without a GPU
./run.sh --network          # open to the other devices of your network too
```

The first start takes a few minutes (it prepares the Quran's index). There is no login: whoever reaches this server can
use it, so keep it off the internet.

| Setting (environment)           | What it does                                          |
| ------------------------------- | ----------------------------------------------------- |
| `MODEL_DIR`, `STREAM_MODEL_DIR` | Other folders for the two models                      |
| `TALQIN_RIWAYAT`                | The riwayat to load (`warsh`)                         |
| `TALQIN_ORIGINS`                | The web pages allowed to call it, separated by commas |
| `JUDGE_ALLOW`                   | The addresses it may answer (all, if not set)         |

## How it works

1. **Pauses** (`vad.py`): the audio is cut where the reciter stops.
2. **Hearing** (`asr.py`): the model writes the sounds of each piece, with how sure it is of each.
3. **The place** (`locate.py`): the sounds are searched in the whole Quran, written as sounds too. Look-alike ayahs are
   told apart by where the reciter was.
4. **Checking** (`checker.py`): each word is compared with every correct way to say it (stopping or going on, the
   khilaf of the riwayah). The verdict: correct, wrong tashkeel, wrong letter, missing, or unsure.

Not judged yet: the lengths of the madd, and the rules of tajweed.

To add a riwayah: a file like `talqin/riwayat/warsh.py`, its Mushaf text in `data/<id>/`, and its models.

## Tests

```bash
python -m talqin.check                               # the engine, with no recording
python -m talqin.check recitation.flac --from 2:1    # mistake detection on a recording, from that ayah
TALQIN_TEST_DATABASE=postgresql://... python -m pytest talqin/core talqin/test_locate.py    # the public server
```

The search is written in Python, TypeScript and Dart, and the three must give the same answers:
[CONTRIBUTING.md](CONTRIBUTING.md).

## AI, not a teacher

Mistake detection is an artificial intelligence model that may make mistakes. It is for assistance only and must not be
relied upon. It is not a replacement for a proficient, authorized teacher, because the Quran is only received through
oral transmission (mushafahah).

## Credits

- [Muaalem](https://github.com/obadx/quran-muaalem) by obadx: the model that Talqin's big model was trained from
  ([muaalem-model-v3_2](https://huggingface.co/obadx/muaalem-model-v3_2)), and the
  [recitations-segmenter](https://github.com/obadx/recitations-segmenter) by the same author, which cut the recordings
  the models learned from
- [Quranic Phonemizer](https://github.com/QUD-Technologies/quranic-phonemizer) by QUD Technologies: the sounds of every
  word
- [Silero VAD](https://github.com/snakers4/silero-vad), [edlib](https://github.com/Martinsos/edlib) (its alignments
  written again in the two trackers), [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) (the small model),
  [icefall](https://github.com/k2-fsa/icefall) (which trained it), PyTorch, Transformers, FastAPI
- The Quran's text: the Warsh text of the [King Fahd Glorious Quran Printing Complex](https://qurancomplex.gov.sa/fonts),
  version 2.1, unchanged (`data/warsh/warsh-quran.json`). Keep to 2.1: version 3.0 writes some letters with other
  characters, and the model, the trackers and the word timings are all built on 2.1
- The tafsirs: [Tafsir Center for Quranic Studies](https://tafsir.net), CC BY 4.0

## Licence

[AGPL-3.0](LICENSE): use it, change it and share it; a changed version offered to others, on a server too, must share
its code. The name "Talqin" and its logo are not included. The Quran's text, the tafsirs and the models belong to
others, under their own terms: [NOTICE](NOTICE).

To help: [CONTRIBUTING.md](CONTRIBUTING.md). A security problem: [SECURITY.md](SECURITY.md).
