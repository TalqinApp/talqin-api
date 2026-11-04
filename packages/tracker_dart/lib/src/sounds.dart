// The Quran as the device searches it: the same one-character-per-sound stream the server builds (talqin/quran.py),
// sent by the server itself (/v1/riwayat/{id}/sounds), so the device and the server can never disagree about it.
// The Dart copy of packages/tracker/src/sounds.ts.
import 'dart:math' as math;
import 'dart:typed_data';

class Sounds {
  /// What /v1/riwayat/{id}/sounds sent (JSON).
  final Map<String, dynamic> data;
  final String version;

  /// Every sound of the Quran, as a small number.
  late final Uint8List stream;
  late final Int32List wordStart;
  late final Int32List wordLen;

  /// The word of every sound of the stream.
  late final Int32List tokWord;

  /// Each surah's stretch of the stream, as locate.py searches it.
  late final List<(int, int)> spans;
  late final Uint8List isBasmala;
  late final Uint8List istiadha;
  late final int nWords;

  final Map<String, int> _code = {}; // sound -> number
  final List<String?> _sound = List.filled(256, null); // number -> sound
  late final int _base;
  late final Map<String, String> _letters, _haraka, _long;
  late final String _shadda, _sukun;

  Sounds(this.data) : version = data['version'] as String? ?? '' {
    final chars = (data['chars'] as Map).cast<String, String>();
    _base = chars.values.map((c) => c.codeUnitAt(0)).reduce(math.min);
    chars.forEach((s, c) {
      final n = c.codeUnitAt(0) - _base;
      _code[s] = n;
      _sound[n & 255] = s;
    });
    final words = (data['words'] as List).cast<String>();
    final n = nWords = words.length;
    wordStart = Int32List(n);
    wordLen = Int32List(n);
    var total = 0;
    for (var w = 0; w < n; w++) {
      wordStart[w] = total;
      wordLen[w] = words[w].length;
      total += words[w].length;
    }
    stream = Uint8List(total);
    tokWord = Int32List(total);
    var k = 0;
    for (var w = 0; w < n; w++) {
      for (final c in words[w].codeUnits) {
        stream[k] = c - _base;
        tokWord[k++] = w;
      }
    }
    spans = [for (final s in data['spans'] as List) ((s as List)[0] as int, s[1] as int)];
    isBasmala = Uint8List(n);
    for (final w in data['basmala'] as List) {
      isBasmala[w as int] = 1;
    }
    istiadha = fromChars(data['istiadha'] as String);
    final arabic = data['arabic'] as Map;
    _letters = (arabic['letters'] as Map).cast<String, String>();
    _haraka = (arabic['haraka'] as Map).cast<String, String>();
    _long = (arabic['long'] as Map).cast<String, String>();
    _shadda = arabic['shadda'] as String;
    _sukun = arabic['sukun'] as String;
  }

  Uint8List fromChars(String s) => Uint8List.fromList([for (final c in s.codeUnits) c - _base]);

  /// The model's sounds (as tokens.txt writes them) as numbers; anything the Quran index does not know is left out.
  Uint8List encode(List<String> tokens) {
    final out = <int>[];
    for (final t in tokens) {
      final c = _code[t];
      if (c != null) out.add(c);
    }
    return Uint8List.fromList(out);
  }

  int? codeOf(String token) => _code[token];

  /// The end of word w in the stream (where the reciter is once they said it).
  int after(int w) => wordStart[w] + wordLen[w];

  /// Sounds written as plain Arabic letters with harakat (talqin/checker.py to_arabic), to show what was heard.
  String toArabic(Uint8List codes) {
    final toks = [for (final c in codes) _sound[c]!];
    bool vowel(String t) => _long.containsKey(t) || _haraka.containsKey(t);
    String base(String t) {
      final half = t.substring(0, t.length >> 1);
      return half + half == t ? half : t;
    }

    final out = StringBuffer();
    for (var i = 0; i < toks.length; i++) {
      final t = toks[i];
      if (vowel(t)) {
        if (out.isEmpty || vowel(toks[i - 1])) out.write('ا'); // a vowel with no consonant before it
        out.write((_haraka[t[0]] ?? '') + (_long[t] ?? ''));
      } else {
        out.write((_letters[base(t)] ?? '') + (base(t) != t ? _shadda : ''));
        if (i + 1 == toks.length || !vowel(toks[i + 1])) out.write(_sukun);
      }
    }
    return arabicNfc(out.toString());
  }
}

// Unicode NFC for Arabic text (Dart has no normalize()): the marks of each letter in canonical order, and a hamza or
// madda mark joined to its letter where Unicode has one character for both. Enough for what toArabic writes (the
// server's own NFC there gives the same, checked by test/arabic_parity.dart).
const Map<int, int> _ccc = {
  0x0610: 230, 0x0611: 230, 0x0612: 230, 0x0613: 230, 0x0614: 230, 0x0615: 230, 0x0616: 230, 0x0617: 230,
  0x0618: 30, 0x0619: 31, 0x061A: 32,
  0x064B: 27, 0x064C: 28, 0x064D: 29, 0x064E: 30, 0x064F: 31, 0x0650: 32, 0x0651: 33, 0x0652: 34,
  0x0653: 230, 0x0654: 230, 0x0655: 220, 0x0656: 220, 0x0657: 230, 0x0658: 230, 0x0659: 230, 0x065A: 230,
  0x065B: 230, 0x065C: 220, 0x065D: 230, 0x065E: 230, 0x065F: 220, 0x0670: 35,
  0x06D6: 230, 0x06D7: 230, 0x06D8: 230, 0x06D9: 230, 0x06DA: 230, 0x06DB: 230, 0x06DC: 230,
  0x06DF: 230, 0x06E0: 230, 0x06E1: 230, 0x06E2: 230, 0x06E3: 220, 0x06E4: 230, 0x06E7: 230, 0x06E8: 230,
  0x06EA: 220, 0x06EB: 230, 0x06EC: 230, 0x06ED: 220,
};
const Map<int, int> _compose = {
  0x0627 << 16 | 0x0653: 0x0622, 0x0627 << 16 | 0x0654: 0x0623, 0x0648 << 16 | 0x0654: 0x0624,
  0x0627 << 16 | 0x0655: 0x0625, 0x064A << 16 | 0x0654: 0x0626, 0x06D5 << 16 | 0x0654: 0x06C0,
  0x06C1 << 16 | 0x0654: 0x06C2, 0x06D2 << 16 | 0x0654: 0x06D3,
};

String arabicNfc(String s) {
  final cs = s.codeUnits.toList();
  // canonical order: every run of marks sorted by combining class (stable)
  for (var i = 0; i < cs.length; i++) {
    if ((_ccc[cs[i]] ?? 0) == 0) continue;
    var j = i;
    while (j < cs.length && (_ccc[cs[j]] ?? 0) != 0) {
      j++;
    }
    for (var a = i + 1; a < j; a++) {
      final c = cs[a];
      final k = _ccc[c]!;
      var b = a - 1;
      while (b >= i && _ccc[cs[b]]! > k) {
        cs[b + 1] = cs[b];
        b--;
      }
      cs[b + 1] = c;
    }
    i = j - 1;
  }
  // composition: a mark joins the last letter when no mark of its class or higher (nor a letter) comes between
  final out = <int>[];
  var starter = -1; // index in out of the last letter
  var lastClass = 0;
  for (final c in cs) {
    final k = _ccc[c] ?? 0;
    if (starter >= 0 && (out.length - 1 == starter || (lastClass != 0 && lastClass < k))) {
      final joined = _compose[out[starter] << 16 | c];
      if (joined != null) {
        out[starter] = joined;
        continue;
      }
    }
    if (k == 0) {
      starter = out.length;
      lastClass = 0;
    } else {
      lastClass = k;
    }
    out.add(c);
  }
  return String.fromCharCodes(out);
}
