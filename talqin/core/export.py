"""Writes what the core server serves (data/<id>/core/quran.json and sounds.json) from the full Quran index. Run it
where the judging model's folder is (its vocab_beta.json names the sounds), again after the index or the sounds change.

Run from the repo root:  MODEL_DIR=<judging model folder> python -m talqin.core.export
"""
import json

from ..config import DATA
from ..locate import Locator
from ..quran import Quran
from ..riwayat import served
from ..stream import sounds


def main():
    for r in served():
        vocab = json.load(open(r.model_dir() / "vocab_beta.json", encoding="utf-8"))
        q = Quran(vocab, r)
        istiadha = q.encode(" ".join(t for _, t in q.istiadha).split())
        out = DATA / r.id / "core"
        out.mkdir(parents=True, exist_ok=True)
        data = sounds(q, Locator(q), istiadha)
        json.dump(q.display(), open(out / "quran.json", "w", encoding="utf-8"), ensure_ascii=False)
        json.dump(data, open(out / "sounds.json", "w", encoding="utf-8"), ensure_ascii=False)
        print(f"{r.id}: {out}/quran.json and sounds.json (sounds {data['version']})")


if __name__ == "__main__":
    main()
