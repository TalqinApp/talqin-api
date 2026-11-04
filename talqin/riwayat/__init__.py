"""The riwayat the engine knows. What differs from one riwayah to another is here, one file each (warsh.py); the rest
of the engine asks the riwayah instead of assuming one. A new riwayah: its file, its Mushaf text in data/<id>/, its
models, and a line in ALL below."""
from dataclasses import dataclass

from ..config import DATA, RIWAYAT, model_dir


@dataclass(frozen=True)
class Riwayah:
    id: str  # in the API's addresses: /v1/riwayat/<id>/...
    name: str  # in Arabic, for people
    short: str  # in Arabic, a page's header
    phonemizer: str  # the Quranic Phonemizer's name for it
    text: str  # the Mushaf text (the King Fahd Complex's JSON), in data/<id>/
    basmala_text: str  # the basmala as the page shows it (before every surah but 9)
    basmala_from: str  # the Phonemizer riwayah whose 1:1 gives the basmala's sounds (those the model was trained on)
    istiadha: tuple  # (word as shown, its sounds): أعوذ بالله من الشيطان الرجيم as reciters say it
    stop_signs: str  # the Mushaf's stop signs: a form right only with a stop there that no pause showed is "unsure"
    fold_safe: frozenset  # khilaf selectors whose options only differ in shades the model does not judge...
    fold_safe_prefix: tuple  # ...and selector prefixes
    other_way: str  # in Arabic: how a word's popup names another accepted khilaf option
    model: str  # the judging model's default folder in models/
    stream: str  # the streaming model's default folder in models/ (following on the device)

    @property
    def text_path(self):
        return DATA / self.id / self.text

    @property
    def index_path(self):
        return DATA / self.id / "index.json"

    def model_dir(self):
        return model_dir(self.id, "judge", self.model)

    def stream_dir(self):
        return model_dir(self.id, "stream", self.stream)


from .warsh import WARSH  # noqa: E402  (after Riwayah, which it uses)

ALL = {r.id: r for r in (WARSH,)}


def served():
    """The riwayat this server loads (TALQIN_RIWAYAT), the first one being the default."""
    unknown = [r for r in RIWAYAT if r not in ALL]
    if unknown:
        raise ValueError(f"unknown riwayah {unknown} in TALQIN_RIWAYAT (known: {', '.join(ALL)})")
    return [ALL[r] for r in RIWAYAT]
