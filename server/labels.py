"""The model's alphabet: the phonemizer's sounds, simplified the same way as the training labels.

The model was trained on these simplified sounds, so the expected sounds of every word must be simplified
exactly the same way.
"""

# Distinctions the model does not judge yet are merged: tafkhim, imala, nasal shades, qalqala.
SIMPLE = {"rˤ": "r", "lˤ": "l", "aˤ:": "a:", "ɛ:": "a:", "ʔ̞": "ʔ"}
NASAL = {"ñ": "nn", "w̃": "ww", "j̃": "jj"}
MEEM_RULES = {"iqlab", "ikhfaa_shafawi"}
# Selectors whose options only differ in folded-away shades (raa/lam weight, imala, nasal opening).
FOLD_SAFE_PREFIX = ("raa_", "lam_")
FOLD_SAFE = {"dhat_yaa", "haa_verse_heads", "maryam_haa_yaa", "yaseen_yaa", "iqlab_nasal", "ikhfaa_shafawi_nasal"}


def fold_token(tok, rules):
    if tok == "Q":
        return []
    if tok == "ŋ":  # hidden noon: iqlab / ikhfaa shafawi sound as meem
        return ["m" if rules & MEEM_RULES else "n"]
    if tok == "m̃":
        return ["m" if rules & MEEM_RULES else "mm"]
    if tok in NASAL:
        return [NASAL[tok]]
    if tok in SIMPLE:
        return [SIMPLE[tok]]
    half = tok[:len(tok) // 2]
    if half * 2 == tok and half in SIMPLE:  # geminate: rˤrˤ -> rr
        return [SIMPLE[half] * 2]
    return [tok]


def labels(res):
    """(the phonemizer's sounds, the model's sounds) of one phonemizer result."""
    occ = {o.id: o.rule_id.value for o in res.rule_occurrences}
    full, beta = [], []
    for s in res.sounds:
        full.append(s.token)
        beta += fold_token(s.token, {occ[i] for i in s.rule_occurrence_ids})
    return full, beta


def piece_ref(first, last):
    first, last = first.split("-")[0], last.split("-")[-1]  # merged words like 72:16:1-72:16:2
    return first if first == last else f"{first}-{last}"
