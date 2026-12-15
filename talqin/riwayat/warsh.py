"""Warsh 'an Nafi', the Azraq path: the riwayah of the first models (all their training reciters are Azraq)."""
from . import Riwayah

WARSH = Riwayah(
    id="warsh",
    name="رواية ورش عن نافع من طريق الأزرق",
    short="رواية ورش",
    phonemizer="warsh",
    text="warsh-quran.json",  # the King Fahd Complex's Warsh Mushaf, the same text as the training labels
    basmala_text="بِسْمِ اِ۬للَّهِ اِ۬لرَّحْمَٰنِ اِ۬لرَّحِيمِ",
    # Warsh does not count the basmala as an ayah, so the Phonemizer has its sounds only as Hafs's 1:1 (the same).
    basmala_from="hafs",
    # Not in the Phonemizer; written from what reciters say (wasl inside, waqf at the end).
    istiadha=(("أَعُوذُ", "ʔ a ʕ u: ð u"), ("بِاللَّهِ", "b i ll a: h i"), ("مِنَ", "m i n a"),
              ("اَ۬لشَّيْطَٰنِ", "ʃʃ a j tˤ a: n i"), ("اِ۬لرَّجِيمِ", "rr a ʒ i: m")),
    stop_signs="ۖ",  # al-Habti's stop sign, the one the Warsh Mushaf uses
    # Raa/lam weight, imala, nasal opening: options the model's simplified sounds (labels.py) cannot tell apart.
    fold_safe=frozenset({"dhat_yaa", "haa_verse_heads", "maryam_haa_yaa", "yaseen_yaa", "iqlab_nasal",
                         "ikhfaa_shafawi_nasal"}),
    fold_safe_prefix=("raa_", "lam_"),
    other_way="وجه آخر جائز في رواية ورش",
    model="talqin_model_v1_0",
    stream="talqin_stream_v1_1",
)
