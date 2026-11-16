// Where in the Quran: talqin/locate.py, line for line, on the device (the Dart copy of packages/tracker/src/locate.ts).
// Same scores, same thresholds, same tie-breaks (test/replay_follow.dart checks it gives the server's answers on
// thousands of recorded pieces).
import 'dart:math' as math;
import 'dart:typed_data';

import 'edlib.dart';
import 'sounds.dart';

const int back = 600; // follow window, in sounds around where the reciter was (about 80 words each way)
const int fwd = 600;
const int backBy = 2; // reading on may fit worse than going back by this many sounds when they are the phrase's
const int lead = 2; // first ones (these): a phrase's first sounds are said as after a stop
const int skipSounds = 4; // words left out of a phrase count as skipped from this many sounds unheard (one short
// word unheard is as often the model's miss)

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

  /// Place of the words heard as q, found at sounds a..b of the stream (its words within sounds [within), if given).
  Place words(Uint8List q, int a, int b, {(int, int)? within}) {
    final tokWord = s.tokWord, wordLen = s.wordLen, wordStart = s.wordStart, stream = s.stream, nWords = s.nWords;
    final first = within != null ? tokWord[within.$1] : 0, last = within != null ? tokWord[within.$2 - 1] : nWords - 1;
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
      if (first <= x0 && x0 <= x1 && x1 <= last) {
        final (d, sc) = fit(q, Uint8List.sublistView(stream, wordStart[x0], wordStart[x1] + wordLen[x1]));
        if (best == null || sc > best.$2) best = (d, sc, x0, x1);
      }
    }
    return Place(score: round3(1 - best!.$1 / q.length), w0: best.$3, w1: best.$4);
  }

  /// The k best places in the whole Quran (only in surah [only], or in all but surah [skip], when given), best first,
  /// without overlaps.
  List<Place> candidates(Uint8List q, {int k = 5, int? only, int? skip, (int, int)? within}) {
    final query = Query(q);
    final stream = s.stream;
    final spans = [
      for (var i = 0; i < s.spans.length; i++)
        if ((only == null || i + 1 == only) && i + 1 != skip)
          if (within == null)
            s.spans[i]
          else if (math.max(s.spans[i].$1, within.$1) < math.min(s.spans[i].$2, within.$2))
            (math.max(s.spans[i].$1, within.$1), math.min(s.spans[i].$2, within.$2))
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
      final p = words(q, a, b, within: within);
      if (!out.any((o) => p.w0 <= o.w1 && o.w0 <= p.w1)) out.add(p);
    }
    stableSort<Place>(out, (x, y) => _sign(y.score - x.score)); // (not compareTo: -0.0 and 0.0 are equal here)
    return out.take(k).toList();
  }

  /// Place of q read on from sound [pos], where the reciter was (or from a word or two before it: said again after a
  /// breath): q lined up with the words from there, as far on as it goes. A phrase that reads on fits it whatever other
  /// places share its words, so the marker can follow while follow is unsure or hears too little in its last seconds.
  /// Only within sounds [within) when given (a lesson's ayahs). Null at the end of the Quran (or of within).
  Place? readOn(Uint8List q, int pos, {(int, int)? within}) {
    final stream = s.stream, tokWord = s.tokWord, wordStart = s.wordStart, wordLen = s.wordLen;
    final (lo, hi) = within ?? (0, stream.length);
    if (q.isEmpty || pos >= hi) return null;
    final w = tokWord[pos];
    (int, int, int)? best; // edit distance, first sound, last sound
    for (var back = 0; back <= 2 && w - back >= 0 && wordStart[w - back] >= lo; back++) {
      final start = wordStart[w - back];
      final t = Uint8List.sublistView(stream, start, math.min(hi, start + 2 * q.length + 12));
      final (d, used) = prefix(q, t);
      // going back must fit better
      if (best == null || d < best.$1) best = (d, start, start + (used > 1 ? used : 1) - 1);
    }
    if (best == null) return null;
    final (d, start, end) = best;
    final w0 = tokWord[start];
    var w1 = tokWord[end];
    if (w1 > w0 && 2 * (end - wordStart[w1] + 1) < wordLen[w1]) w1--; // less than half of the last word heard yet
    return Place(score: round3(1 - d / q.length), w0: w0, w1: w1);
  }

  /// Place of q when the reciter was last at sound [pos]: reading on wins unless going back fits clearly better (a
  /// repeat), because nearby ayahs share phrases. Among places that fit exactly as well, the nearest to [pos]. When
  /// other places fit as well or nearly, `maybe` lists them (the last word at each, nearest first). Only within sounds
  /// [within) when given (a lesson's ayahs: the reciter's place is inside them).
  Place follow(Uint8List q, int pos, {(int, int)? within}) {
    final query = Query(q);
    final (a, b) = within ?? (0, s.stream.length);
    final lo = math.max(a, pos - back);
    final hi = math.min(b, pos + fwd + 3 * q.length);
    final full = _hw(query, lo, hi);
    final fs = math.max(lo, pos - 2);
    final forward = fs < hi - q.length ~/ 2 ? _hw(query, fs, hi) : full;
    // Same end but a better start: the reciter went back a word or two after the pause.
    final goBack = full.$2[0].end == forward.$2[0].end && full.$1 < forward.$1;
    // Going back only when it fits clearly better: by more than a tenth of the sounds. Reading on also wins when it
    // fits worse by up to backBy sounds that are the phrase's first ones, said as after a stop (أَلَا where the index
    // reads on وَلَا, which is how the ayah before begins): without them it fits as well. A sound or two wrong
    // further in (غَاسِقٍ said again after وَمِن شَرِّ, where reading on is حَاسِدٍ) is a repeat.
    var on = forward.$1 <= full.$1 + 0.1 * q.length;
    if (!on && forward.$1 <= full.$1 + backBy) {
      // (under six sounds: too few to tell a repeat, reading on)
      on = q.length < 2 * lead + 2 ||
          _hw(Query(Uint8List.sublistView(q, lead)), fs, hi).$1 <= full.$1 + 0.1 * q.length;
    }
    var (d, locs) = on && !goBack ? forward : full;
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
    final place = words(q, best.start!, best.end, within: within);
    place.maybe = ends.length > 1 ? [for (final e in ends.take(3)) e ?? -1] : const [];
    return place;
  }

  /// Edit distance of q against the best stretch of sounds [lo, hi) of the stream.
  int distance(Uint8List q, int lo, int hi) => _hw(Query(q), lo, hi).$1;

  /// The last sounds of q judged on their own against sounds [lo, hi) of the stream: for each place there (and before
  /// its first sound), how well they fit the text ending at it: sounds matched minus sounds wrong (heard or of the
  /// text), over as many of q's last sounds as fit best (0: none). hi - lo + 1 numbers. Where the reciter is now shows
  /// in what they said last, whatever came before it in the phrase (words said again, the start of an ayah that begins
  /// like another one).
  Int32List ends(Uint8List q, int lo, int hi) {
    final t = Uint8List.sublistView(s.stream, lo, hi);
    final row = Int32List(t.length + 1);
    for (var i = 0; i < q.length; i++) {
      final c = q[i];
      var diag = 0;
      for (var j = 1; j < row.length; j++) {
        final up = row[j];
        var best = diag + (c == t[j - 1] ? 1 : -1);
        if (up - 1 > best) best = up - 1;
        if (row[j - 1] - 1 > best) best = row[j - 1] - 1;
        row[j] = best > 0 ? best : 0;
        diag = up;
      }
    }
    return row;
  }

  /// How far q fits words w0..w1 from their start: (sounds of q, sounds of the words) where the fit is at its best
  /// (sounds matched minus sounds wrong; the furthest such point). What q says after it is not these words.
  (int, int) fitsUntil(Uint8List q, int w0, int w1) {
    final t = Uint8List.sublistView(s.stream, s.wordStart[w0], s.wordStart[w1] + s.wordLen[w1]);
    final row = Int32List(t.length + 1);
    for (var j = 0; j < row.length; j++) {
      row[j] = -j;
    }
    var best = 0, bi = 0, bj = 0;
    for (var i = 1; i <= q.length; i++) {
      final c = q[i - 1];
      var diag = row[0];
      row[0] = -i;
      for (var j = 1; j < row.length; j++) {
        final up = row[j];
        var v = diag + (c == t[j - 1] ? 1 : -1);
        if (up - 1 > v) v = up - 1;
        if (row[j - 1] - 1 > v) v = row[j - 1] - 1;
        row[j] = v;
        diag = up;
        if (v >= best) {
          best = v;
          bi = i;
          bj = j;
        }
      }
    }
    return (bi, bj);
  }

  /// The words of w0..w1 that q leaves out, in runs of at least [skipSounds] sounds: words skipped. A word is left out
  /// when taking it out of the words lets q fit them better by (nearly) all its sounds: the best alignment needs at most
  /// one in eight of them (whichever of several equally good paths edlib takes, as when two words end alike: إِنَّهُمْ
  /// هُمُ). A run is checked whole the same way, its ends that do not hold left out of it. (On the model's predictions
  /// of 3,631 reviewed clips: no word wrongly skipped; one word taken out of a phrase found 59% of the time, the others
  /// mixed up with the words around it.)
  List<int> skipped(Uint8List q, int w0, int w1) {
    final wordStart = s.wordStart, wordLen = s.wordLen;
    final base = wordStart[w0];
    final t = Uint8List.sublistView(s.stream, base, wordStart[w1] + wordLen[w1]);
    final d = fit(q, t).$1;
    // twice the sounds of words a..b the best alignment needs
    int needed2(int a, int b) {
      final x = wordStart[a] - base, y = wordStart[b] + wordLen[b] - base;
      final u = Uint8List(t.length - (y - x))
        ..setRange(0, x, t)
        ..setRange(x, t.length - (y - x), t, y);
      return fit(q, u).$1 + (y - x) - d;
    }

    final need = <int, int>{}; // each word's own, for the runs
    final out = <int>[];
    var run = <int>[];
    void done() {
      // a run checked whole: while it does not hold, the end the alignment needs more goes (the last on a tie)
      while (run.isNotEmpty) {
        var n = 0;
        for (final w in run) {
          n += wordLen[w];
        }
        if (n < skipSounds) break;
        if (needed2(run.first, run.last) <= 2 * (n >> 3)) {
          out.addAll(run);
          break;
        }
        if (need[run.first]! > need[run.last]!) {
          run.removeAt(0);
        } else {
          run.removeLast();
        }
      }
      run = [];
    }

    for (var w = w0; w <= w1; w++) {
      if (wordLen[w] > 0) {
        final nd = needed2(w, w);
        need[w] = nd;
        if (nd <= 2 * (wordLen[w] >> 3)) {
          run.add(w);
          continue;
        }
      }
      done();
    }
    done();
    return out;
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
