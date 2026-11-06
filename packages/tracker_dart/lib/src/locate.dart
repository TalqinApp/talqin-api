// Where in the Quran: talqin/locate.py, line for line, on the device (the Dart copy of packages/tracker/src/locate.ts).
// Same scores, same thresholds, same tie-breaks (test/replay_follow.dart checks it gives the server's answers on
// thousands of recorded pieces).
import 'dart:math' as math;
import 'dart:typed_data';

import 'edlib.dart';
import 'sounds.dart';

const int back = 600; // follow window, in sounds around where the reciter was (about 80 words each way)
const int fwd = 600;

/// score: 1 - edit distance per heard sound; maybe: when other places nearby fit as well (follow), the last word at
/// each of them, nearest first (empty when the place is sure).
class Place {
  final double score;
  final int w0;
  final int w1;
  List<int> maybe;

  Place({required this.score, required this.w0, required this.w1, this.maybe = const []});
}

/// Python's round(x, 3): to the nearest thousandth, and when x is exactly halfway, to the even one.
double round3(double x) {
  final s = x * 16; // exact; an odd multiple of 1/16 is the only way a float lies exactly halfway at the 4th decimal
  if (s.isFinite && s == s.truncateToDouble() && (s % 2).abs() == 1) {
    final low = (x * 1000).floor();
    return (low % 2 == 0 ? low : low + 1) / 1000;
  }
  return double.parse(x.toStringAsFixed(3));
}

/// A sort that keeps equal elements in their order (Dart's own sort may not).
void stableSort<T>(List<T> xs, int Function(T a, T b) compare) {
  for (var i = 1; i < xs.length; i++) {
    final x = xs[i];
    var j = i - 1;
    while (j >= 0 && compare(xs[j], x) > 0) {
      xs[j + 1] = xs[j];
      j--;
    }
    xs[j + 1] = x;
  }
}

int _before((int, int) a, (int, int) b) => a.$1 != b.$1 ? a.$1 - b.$1 : a.$2 - b.$2;

int _sign(double x) => x < 0 ? -1 : (x > 0 ? 1 : 0);

class Locator {
  final Sounds s;

  Locator(this.s);

  (int, List<Loc>) _hw(Query q, int lo, int hi) => hw(q, s.stream, lo, hi);

  /// Place of the words heard as q, found at sounds a..b of the stream.
  Place words(Uint8List q, int a, int b) {
    final tokWord = s.tokWord, wordLen = s.wordLen, wordStart = s.wordStart, stream = s.stream, nWords = s.nWords;
    final hits = <int, int>{};
    for (var k = a; k <= b; k++) {
      hits[tokWord[k]] = (hits[tokWord[k]] ?? 0) + 1;
    }
    final all = hits.keys.toList()..sort();
    final half = [for (final w in all) if (2 * hits[w]! >= wordLen[w]) w];
    final ws = half.isNotEmpty ? half : all;
    if (ws.isEmpty) throw StateError('no word at sounds $a..$b');
    // The alignment may stop a sound short of an edge word or borrow one from a neighbour: keep the word range
    // whose sounds fit what was heard best (see fit; the found one wins ties).
    final ranges = <(int, int)>[(ws.first, ws.last)];
    for (final i in const [-1, 0, 1]) {
      for (final j in const [-1, 0, 1]) {
        ranges.add((ws.first + i, ws.last + j));
      }
    }
    (int, int, int, int)? best;
    for (final (x0, x1) in ranges) {
      if (0 <= x0 && x0 <= x1 && x1 < nWords) {
        final (d, sc) = fit(q, Uint8List.sublistView(stream, wordStart[x0], wordStart[x1] + wordLen[x1]));
        if (best == null || sc > best.$2) best = (d, sc, x0, x1);
      }
    }
    return Place(score: round3(1 - best!.$1 / q.length), w0: best.$3, w1: best.$4);
  }

  /// The k best places in the whole Quran (only in surah [only], or in all but surah [skip], when given), best first,
  /// without overlaps.
  List<Place> candidates(Uint8List q, {int k = 5, int? only, int? skip}) {
    final query = Query(q);
    final stream = s.stream;
    final spans = [
      for (var i = 0; i < s.spans.length; i++)
        if ((only == null || i + 1 == only) && i + 1 != skip) s.spans[i]
    ];
    // Every surah's best places, as locate.py, which keeps up to 6 of each and then the 4k best of all, by edit
    // distance, start and end. Starts are found only where they can matter (they cost a small alignment each).
    final bySpan = [for (final (lo, hi) in spans) (lo, hwEnds(query, stream, lo, hi))];
    final levels = [for (final (_, (d, ends)) in bySpan) (d, math.min(6, ends.length))]
      ..sort((x, y) => x.$1 - y.$1);
    var need = 4 * k;
    var cut = 1 << 62; // the largest edit distance that can reach the 4k best
    for (final (d, n) in levels) {
      if (need <= 0) {
        if (d > cut) break;
      }
      cut = d;
      need -= n;
    }
    final found = <(int, int, int)>[];
    for (final (lo, (d, ends)) in bySpan) {
      if (d <= cut) {
        for (final e in ends.take(6)) {
          found.add((d, startOf(q, stream, lo, e, d), e));
        }
      }
    }
    found.sort((x, y) => x.$1 != y.$1 ? x.$1 - y.$1 : (x.$2 != y.$2 ? x.$2 - y.$2 : x.$3 - y.$3));
    final out = <Place>[];
    for (final (_, a, b) in found.take(4 * k)) {
      final p = words(q, a, b);
      if (!out.any((o) => p.w0 <= o.w1 && o.w0 <= p.w1)) out.add(p);
    }
    stableSort<Place>(out, (x, y) => _sign(y.score - x.score)); // (not compareTo: -0.0 and 0.0 are equal here)
    return out.take(k).toList();
  }

  /// Place of q when the reciter was last at sound [pos]: reading on wins unless going back fits clearly better (a
  /// repeat), because nearby ayahs share phrases. Among places that fit exactly as well, the nearest to [pos]. When
  /// other places fit as well or nearly, `maybe` lists them (the last word at each, nearest first).
  Place follow(Uint8List q, int pos) {
    final query = Query(q);
    final n = s.stream.length;
    final lo = math.max(0, pos - back);
    final hi = math.min(n, pos + fwd + 3 * q.length);
    final full = _hw(query, lo, hi);
    final fs = math.max(lo, pos - 2);
    final forward = fs < hi - q.length ~/ 2 ? _hw(query, fs, hi) : full;
    // Same end but a better start: the reciter went back a word or two after the pause.
    final goBack = full.$2[0].end == forward.$2[0].end && full.$1 < forward.$1;
    var (d, locs) = forward.$1 <= full.$1 + 0.1 * q.length && !goBack ? forward : full;
    if (d == full.$1) locs = full.$2;
    (int, int) near(Loc loc) =>
        (math.max(math.max(loc.start! - pos, pos - 1 - loc.end), 0), loc.start! < pos ? 1 : 0); // reading on first
    var best = locs[0];
    for (final loc in locs) {
      if (_before(near(loc), near(best)) < 0) best = loc;
    }
    final alike = [...locs, if (d > full.$1) full.$2[0]]; // a place back fits a bit better: not sure
    final order = [for (var i = 0; i < alike.length; i++) (near(alike[i]), i, alike[i])]
      ..sort((x, y) => _before(x.$1, y.$1) != 0 ? _before(x.$1, y.$1) : x.$2 - y.$2);
    final ends = <int?>{
      for (final (_, _, loc) in order) loc.end >= 0 && loc.end < s.tokWord.length ? s.tokWord[loc.end] : null
    }.toList();
    final place = words(q, best.start!, best.end);
    place.maybe = ends.length > 1 ? [for (final e in ends.take(3)) e ?? -1] : const [];
    return place;
  }

  /// Is the best candidate a clear answer: a long enough piece and a good fit with nothing close, or a long piece heard
  /// sound for sound where every other place differs?
  bool clear(List<Place> cands, int n) {
    if (cands.isEmpty || n < 10 || cands[0].score < 0.7) return false;
    return cands.length == 1 ||
        cands[0].score - cands[1].score >= 0.08 ||
        (cands[0].score == 1 && cands[1].score < 1 && n >= 15);
  }
}
