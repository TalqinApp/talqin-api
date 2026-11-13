// The three edlib alignments that talqin/locate.py uses, written to give exactly edlib's answers (edlib 1.3.9; the
// Dart copy of packages/tracker/src/edlib.ts, checked against Python's edlib by test/edlib_parity.dart):
//   hw:     where a query fits best inside a stretch of text ("HW" mode, task "locations"): the edit distance and
//           every best place, as (start, end) with the end inclusive, in edlib's order;
//   fit:    how a query lines up with a whole text ("NW" mode, task "path"): the edit distance and the number of
//           sounds matched exactly on edlib's path;
//   prefix: how a query lines up with the start of a text ("SHW" mode, task "locations"): the edit distance and how
//           far into the text its last best place ends.
// Sounds are small integers (one per sound of the model's alphabet).
//
// Native only (phones, computers): blocks of 64 bits, as edlib itself, in Dart's 64-bit integers.
import 'dart:math' as math;
import 'dart:typed_data';

const int _block = 64;

/// Larger than any edit distance.
const int _never = 1 << 62;

/// A place of a query in a text: its first and last sound (inclusive). [start] is null where edlib gives none (an
/// empty query or text), or where it was not asked for (see [hw]).
typedef Loc = ({int? start, int end});

/// A query prepared once for many searches: its match bits per sound and block (Myers' "Peq").
class Query {
  final Uint8List q;
  final int m;
  final int blocks;
  final Int64List peq; // [sound * blocks + block]
  final int lastBit; // bit of the query's last sound in the last block

  Query(this.q, [int alphabet = 256])
      : m = q.length,
        blocks = math.max(1, (q.length + _block - 1) ~/ _block),
        lastBit = q.isEmpty ? 0 : (q.length - 1) % _block,
        peq = Int64List(alphabet * math.max(1, (q.length + _block - 1) ~/ _block)) {
    final nb = blocks;
    // Rows past the query's end match every sound, as edlib pads the query (they never change rows above them).
    for (var b = 0; b < nb; b++) {
      var pad = 0;
      for (var r = 0; r < _block; r++) {
        if (b * _block + r >= m) pad |= 1 << r;
      }
      for (var s = 0; s < alphabet; s++) {
        peq[s * nb + b] = pad;
      }
    }
    for (var i = 0; i < m; i++) {
      peq[q[i] * nb + i ~/ _block] |= 1 << (i % _block);
    }
  }
}

/// Edit distance of q anywhere in text[lo, hi), and the end (inclusive, absolute) of every place with it, in order.
/// As edlib: lo - 1 stands for "before the text" and is listed only when nothing fits better than leaving the whole
/// query out (and the query does not fill whole blocks of 64).
(int, List<int>) hwEnds(Query query, Uint8List text, int lo, int hi) {
  final m = query.m, nb = query.blocks, peq = query.peq, lastBit = query.lastBit;
  if (m == 0 || hi <= lo) return (m, [lo - 1]); // edlib's answer when one of them is empty
  final pvs = Int64List(nb)..fillRange(0, nb, -1);
  final mvs = Int64List(nb);
  var last = m; // score of the query's last row, column -1: every sound inserted
  var best = m % 64 != 0 ? m : _never;
  var ends = m % 64 != 0 ? <int>[lo - 1] : <int>[];
  for (var j = lo; j < hi; j++) {
    final base = text[j] * nb;
    var hin = 0; // HW: the row above the query is all zeros (a place may start anywhere)
    for (var b = 0; b < nb; b++) {
      final eq0 = peq[base + b];
      final pv = pvs[b];
      final mv = mvs[b];
      final hneg = hin < 0 ? 1 : 0;
      final xv = eq0 | mv;
      final eq = eq0 | hneg;
      final xh = (((eq & pv) + pv) ^ pv) | eq;
      var ph = mv | ~(xh | pv);
      var mh = pv & xh;
      if (b == nb - 1) last += ((ph >>> lastBit) & 1) - ((mh >>> lastBit) & 1);
      final hout = (ph >>> 63) - (mh >>> 63);
      ph = (ph << 1) | (hin > 0 ? 1 : 0);
      mh = (mh << 1) | hneg;
      pvs[b] = mh | ~(xv | ph);
      mvs[b] = ph & xv;
      hin = hout;
    }
    if (last < best) {
      best = last;
      ends = [j];
    } else if (last == best) {
      ends.add(j);
    }
  }
  return (best, ends);
}

/// Start (absolute) of the best place of q ending at [end] within text[lo, ...]: as edlib, the earliest start among
/// the equally good ones ("the alignment will not start with insertions if it can start with mismatches").
int startOf(Uint8List q, Uint8List text, int lo, int end, int dist) {
  if (end < lo) return lo; // edlib's convention for a place before the text
  final m = q.length;
  var prev = Int32List(m + 1);
  var cur = Int32List(m + 1);
  for (var i = 0; i <= m; i++) {
    prev[i] = i;
  }
  var best = _never;
  var at = 0;
  // The query backwards against the text backwards from `end`: the text's first sound is fixed, its end free.
  for (var j = 0; j <= end - lo; j++) {
    final s = text[end - j];
    cur[0] = j + 1;
    var low = cur[0];
    for (var i = 1; i <= m; i++) {
      final diag = prev[i - 1] + (q[m - i] == s ? 0 : 1);
      final up = cur[i - 1] + 1;
      final left = prev[i] + 1;
      final v = diag < up ? (diag < left ? diag : left) : (up < left ? up : left);
      cur[i] = v;
      if (v < low) low = v;
    }
    if (cur[m] < best) {
      best = cur[m];
      at = j;
    } else if (cur[m] == best) {
      at = j; // the last of the equally good ones
    }
    if (low > dist) break; // every later column is worse still
    final t = prev;
    prev = cur;
    cur = t;
  }
  return end - at;
}

/// hw with the places as (start, end); only the first [withStarts] places get their start computed (the others get
/// null), since finding a start costs a small alignment each.
(int, List<Loc>) hw(Query query, Uint8List text, int lo, int hi, [int withStarts = _never]) {
  if (query.m == 0 || hi <= lo) return (query.m, [(start: null, end: lo - 1)]); // edlib gives no start then
  final (d, ends) = hwEnds(query, text, lo, hi);
  return (
    d,
    [
      for (var k = 0; k < ends.length; k++)
        (start: k < withStarts ? startOf(query.q, text, lo, ends[k], d) : null, end: ends[k]),
    ],
  );
}

/// (edit distance, sounds matched exactly - edit distance) of q against all of t, on edlib's path: from the end,
/// edlib steps up (a sound of q not in t) when it can, else left (a sound of t not in q), else diagonally.
(int, int) fit(Uint8List q, Uint8List t) {
  final m = q.length;
  final n = t.length;
  if (m == 0 || n == 0) return (math.max(m, n), -math.max(m, n));
  final w = n + 1;
  final dp = Int32List((m + 1) * w);
  for (var j = 0; j <= n; j++) {
    dp[j] = j;
  }
  for (var i = 1; i <= m; i++) {
    final row = i * w;
    final qi = q[i - 1];
    dp[row] = i;
    for (var j = 1; j <= n; j++) {
      final diag = dp[row - w + j - 1] + (qi == t[j - 1] ? 0 : 1);
      final up = dp[row - w + j] + 1;
      final left = dp[row + j - 1] + 1;
      dp[row + j] = diag < up ? (diag < left ? diag : left) : (up < left ? up : left);
    }
  }
  final dist = dp[m * w + n];
  var i = m;
  var j = n;
  var same = 0;
  while (i > 0 && j > 0) {
    final here = dp[i * w + j];
    if (dp[(i - 1) * w + j] + 1 == here) {
      i--;
    } else if (dp[i * w + j - 1] + 1 == here) {
      j--;
    } else {
      if (dp[(i - 1) * w + j - 1] == here) same++;
      i--;
      j--;
    }
  }
  return (dist, same - dist);
}

/// edlib's "SHW" (prefix): q against the start of t, t's end free. The edit distance, and how many sounds of t the best
/// alignment uses (the most, when several are as good: the reciter is taken as far on as what was heard allows).
(int, int) prefix(Uint8List q, Uint8List t) {
  final m = q.length, n = t.length;
  var prev = Int32List(n + 1), cur = Int32List(n + 1);
  for (var j = 0; j <= n; j++) {
    prev[j] = j;
  }
  for (var i = 1; i <= m; i++) {
    final qi = q[i - 1];
    cur[0] = i;
    for (var j = 1; j <= n; j++) {
      final diag = prev[j - 1] + (qi == t[j - 1] ? 0 : 1);
      final up = prev[j] + 1;
      final left = cur[j - 1] + 1;
      cur[j] = diag < up ? (diag < left ? diag : left) : (up < left ? up : left);
    }
    final swap = prev;
    prev = cur;
    cur = swap;
  }
  var d = prev[0], used = 0;
  for (var j = 1; j <= n; j++) {
    if (prev[j] <= d) {
      d = prev[j];
      used = j;
    }
  }
  return (d, used);
}
