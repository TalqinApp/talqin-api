// The reciter followed on the device: talqin/session.py's live tracking (the marker, the words just said, finding
// the ayah) on the streaming model's sounds, with the same rules and thresholds (the Dart copy of
// packages/tracker/src/tracker.ts). Phrases are cut at pauses as talqin/vad.py does, with the model's own sounds
// standing in for silero. Plain logic: the app runs it in a background isolate, test/replay_trace.dart on recordings.
import 'dart:math' as math;
import 'dart:typed_data';

import 'edlib.dart';
import 'hearing.dart';
import 'locate.dart';
import 'protocol.dart';
import 'sounds.dart';

const int _frame = 512; // 32 ms, as vad.py
const double _pauseS = 0.45; // a silence this long ends the phrase (vad.py)
const double _loudDb = 12; // vad.py's loudness rule: this much over the room's noise floor starts voice...
const double _keepDb = 8; // ...and voice goes on while this much over it...
const double _rangeDb = 25; // ...if also within this much of the loud parts
const double _floorGapDb = 20;
const double _levelsS = 15;
const double _settleS = 0.6; // the model writes a sound up to this long after it is said: later audio may still hide some
const double _restartS = 1.0; // in a silence this long the model may start afresh (its training pieces start after a pause)
const double _maxS = 25; // longer phrases are cut at their longest gap between sounds (vad.py)
const double _minS = 0.6; // live: a phrase shorter than this is not looked at yet (session.interim)
const double _liveS = 4; // live: the last seconds placed near where the reciter was, then _tailS if that was not sure
const double _tailS = 8;
const double _findEveryS = 0.6; // live, place unknown (or lost): how often the whole Quran is searched
const double _readOn = 0.5; // live: unsure, or heard too unclearly in the last seconds: the phrase read on from where
// the reciter was, when it fits at least this well (1 - edits per heard sound)
const double _lostS = 1.5; // live: the place not found near the reciter for this long, the whole Quran is searched
const double _backS = 0.2; // following: voice back this long after a pause (not a click) moves the marker to the next word
const int _elsewhereSounds = 20; // another surah is offered only for a phrase this long...
const int _elsewhereWords = 3; // ...placed there over this many words (a word or two fit many places)
const int _newN = 14; // live: the newest sounds of the phrase, this many, are judged on their own...
const int _newMin = 8; // ...once the phrase has this many
const int _backWords = 10; // ...against the words up to this many before the marker: said again (the reciter went back),
const int _backMargin = 4; // when they fit there better by this many sounds than where the phrase goes on,
const int _backMin = 6; // and at least this well
const double _hold = 0.25; // and the marker stays when under this share of them fits where it would go: other words
const int _far = 120; // live: a place more than this many sounds further on than the reciter was (some 15 words)...
const int _farSounds = 16; // ...is only believed from this many sounds heard: a few sounds fit many places
const double _trimBelow = 0.9; // a phrase placed with a fit under this is looked at again: does its end fit too?
const int _trimSounds = 8; // its end, from this many sounds, that does not: other words were said (not placed)
const double _trimFit = 0.6; // ...unless they fit, this well, the words further on in the phrase (words left out)
const int _leadIn = 10; // what else was said is searched with this many sounds before it (the words that led there)
const double _saidFit = 0.25; // the isti'adha or the basmala said: at most this share of their sounds misheard...
const double _saidStart = 0.4; // ...or of their start being said (the place known, and the next words fitting it worse)
const int _textSlack = 12; // ...the next words: from at most this many sounds on (a word that was not placed)
const int _firstSounds = 8; // live: a recitation's first words from this many sounds (it may begin with the isti'adha)
const int _nearSounds = 14; // the place unknown, the pages in view given: a place on them from this many sounds (two
// words are often on a page twice: وإذا قيل لهم in 2:10 and 2:12)...
const int _awaySounds = 25; // ...off them only from this many (a few words fit many places in the Quran, and the reader
// most likely recites what they look at), and only when it fits better than the best place on them by
const double _nearMargin = 0.1; // this much (a refrain said on the page: not its look-alike in another surah)
const int _firstLead = 3; // the place unknown: a place only when it fits this many sounds better than the next best (a
// few words can fit two places a sound apart: الٓمٓ ذلك in 2:1 and الٓمٓ اللّه in 3:1)
const int _ahead = 30; // a lesson: a place starts at most this many sounds past the reader's word (some five words the
// model did not hear; a basmala's not counted; reading on from the reader's place catches up after more)
// ...and _speechRate more for each second of speech heard and not placed since the reader's word last moved (the model
// lost them for a while: they read on meanwhile; a pause adds nothing)
const double _speechRate = 4;
const int _nearBeat = 2; // ...and a place on the pages in view waits while one elsewhere fits this many sounds better
// (the reader reciting another page)

/// What the device does on its own. With mistake detection, the server judges every phrase and is told where the device
/// heard the reciter; following and finding, the device does it all.
class TrackOptions {
  final bool find; // search the whole Quran while the place is unknown (else wait for the app to give the place)
  final bool jumps; // following: move the marker to the next word as the voice comes back after a pause
  final bool pieces; // send each placed phrase (as the server's "piece" messages)
  final bool places; // send where it heard the reciter ("place" messages, for the server)

  const TrackOptions({required this.find, required this.jumps, required this.pieces, required this.places});

  /// The device all alone (following, finding).
  static const alone = TrackOptions(find: true, jumps: true, pieces: true, places: false);

  /// Mistake detection: the server judges each phrase and is told where the device heard the reciter.
  static const memorize = TrackOptions(find: true, jumps: false, pieces: false, places: true);
}

double _log10(double x) => math.log(x) / math.ln10;

/// vad.py's loudness rule over the room's noise floor, frame by frame: when the voice is on, and the pauses (at least
/// _pauseS without voice) of the last seconds.
class _Loudness {
  double lastVoiceT = double.negativeInfinity; // end of the last frame that was voice, in seconds of the recording
  double backAt = double.negativeInfinity; // when the voice last came back after a pause
  List<List<double>> pauses = []; // recent pauses [start, end], the last one maybe still going on (end = infinity)
  int _quietRun = 0; // frames without voice just before this one
  final List<double> _levels = []; // the last _levelsS of frame levels, in order
  final List<double> _sorted = []; // the same, sorted
  Float32List _rest = Float32List(0);
  bool _speaking = false;
  int _n = 0;

  void feed(Float32List pcm) {
    final audio = Float32List(_rest.length + pcm.length)
      ..setAll(0, _rest)
      ..setAll(_rest.length, pcm);
    final whole = audio.length - (audio.length % _frame);
    _rest = Float32List.fromList(Float32List.sublistView(audio, whole));
    final keep = (_levelsS * sampleRate / _frame).round();
    for (var k = 0; k < whole; k += _frame) {
      var sum = 0.0;
      for (var i = k; i < k + _frame; i++) {
        sum += audio[i] * audio[i];
      }
      final db = 10 * _log10(sum / _frame + 1e-10);
      _levels.add(db);
      _sorted.insert(_lowerBound(_sorted, db), db);
      if (_levels.length > keep) {
        final old = _levels.removeAt(0);
        _sorted.removeAt(_lowerBound(_sorted, old));
      }
      double pct(double p) {
        final x = (p / 100) * (_sorted.length - 1);
        final lo = x.floor();
        return _sorted[lo] + (_sorted[math.min(lo + 1, _sorted.length - 1)] - _sorted[lo]) * (x - lo);
      }

      final peak = pct(90);
      final floor = math.min(pct(5), peak - _floorGapDb);
      final start = db > math.max(floor + _loudDb, peak - _rangeDb);
      final goesOn = db > math.max(floor + _keepDb, peak - _rangeDb);
      _speaking = start || (_speaking && goesOn);
      final t = (_n * _frame) / sampleRate; // this frame's start
      if (_speaking) {
        if ((_quietRun * _frame) / sampleRate >= _pauseS) {
          backAt = t;
          pauses.last[1] = t;
        }
        _quietRun = 0;
        lastVoiceT = t + _frame / sampleRate;
      } else if (++_quietRun * _frame >= _pauseS * sampleRate && _quietRun * _frame < _pauseS * sampleRate + _frame) {
        pauses.add([t + _frame / sampleRate - (_quietRun * _frame) / sampleRate, double.infinity]); // a pause just became long enough
      }
      _n++;
    }
    if (pauses.length > 50) pauses = pauses.sublist(pauses.length - 50);
  }

  static int _lowerBound(List<double> xs, double x) {
    var lo = 0, hi = xs.length;
    while (lo < hi) {
      final mid = (lo + hi) >> 1;
      if (xs[mid] < x) {
        lo = mid + 1;
      } else {
        hi = mid;
      }
    }
    return lo;
  }

  /// A pause between the sounds heard at seconds a and b: quiet from after a until b? (The model may place a sound a
  /// little before or after its loudness ends, hence the slack at a; it often hears a soft first sound, such as ذ,
  /// before it is loud, so the quiet ends at b.)
  bool pauseBetween(double a, double b) => pauses.any((p) =>
      p[0] >= a - 0.25 && p[0] < b && math.min(p[1], b + 0.1) - math.max(p[0], a - 0.25) >= _pauseS);
}

Uint8List _join(List<Uint8List> parts) {
  final out = Uint8List(parts.fold(0, (n, p) => n + p.length));
  var at = 0;
  for (final p in parts) {
    out.setAll(at, p);
    at += p.length;
  }
  return out;
}

double _r3(double x) => (x * 1000).round() / 1000;

class Tracker {
  final Sounds s;
  final Locator loc;
  final Uint8List _sura; // of every word
  final Uint16List _ayah; // of every word, 0 = basmala

  TrackOptions opts = TrackOptions.alone;
  int? _pos; // sound position where the reciter was (end of the last phrase placed)
  int? _lastWord; // the last word heard (sure)
  int? _shown; // the last word the marker showed
  double _unplaced = 0; // seconds of speech heard, not placed, since the reader's word was _unplacedAt (_inOrder)
  int? _unplacedAt;
  int? _guessed; // following: the word the marker jumped to as the voice came back
  double _guessedAt = double.negativeInfinity; // ...for the voice that came back at this second
  List<bool> _back = []; // did the reciter go back after each guess?
  List<Uint8List> _recent = []; // sounds of the last unplaced phrases, searched together with the next one
  int? _home; // the reciter's surah: searched first when the place is lost
  (int, int)? _within; // sounds [lo, hi): a lesson's ayahs, the only ones searched
  (int, int)? _near; // sounds [lo, hi): the pages in view, searched first while the place is unknown
  bool _settled = false; // a phrase was placed (or the place picked): another surah is only offered from now on
  List<Token> _piece = []; // the phrase being said
  double _pieceT0 = 0;
  _Loudness _loud = _Loudness();
  double _lastTokenT = double.negativeInfinity;
  double _heardS = 0;
  double _nextFind = 0;
  double _knownAt = 0; // when the place was last known (heard near the reciter, placed, or given)
  double _since = 0; // sounds said before this second are not taken (said before the app sent the reciter on: seek)
  bool _offered = false; // another surah offered in this phrase already
  String _sent = ''; // the last place sent to the server
  late final Uint8List _basmala = _basmalaSounds(); // its sounds (the first basmala's)

  Tracker(this.s, this.loc, this._sura, this._ayah);

  Uint8List _basmalaSounds() {
    final b0 = s.isBasmala.indexOf(1);
    var b1 = b0;
    while (b0 >= 0 && b1 + 1 < s.nWords && s.isBasmala[b1 + 1] != 0) {
      b1++;
    }
    return b0 >= 0 ? Uint8List.sublistView(s.stream, s.wordStart[b0], s.after(b1)) : Uint8List(0);
  }

  /// A new recitation, from word [word] (null: the place is unknown; [near]: the first and last word of the pages in
  /// view, where the reciter is looked for first).
  void start(int? word, TrackOptions options, {(int, int)? within, (int, int)? near}) {
    opts = options;
    // a lesson: its ayahs (first and last word) are all that is searched, the reciter is taken nowhere else
    _within = within != null ? (s.wordStart[within.$1], s.after(within.$2)) : null;
    _near = near != null && within == null ? (s.wordStart[near.$1], s.after(near.$2)) : null;
    if (within != null && word != null) word = math.min(math.max(word, within.$1), within.$2);
    _piece = [];
    _loud = _Loudness();
    _lastTokenT = double.negativeInfinity;
    _heardS = _nextFind = _knownAt = _since = 0;
    _offered = false;
    _sent = '';
    _guessedAt = double.negativeInfinity;
    _back = [];
    at(word);
    _settled = false; // each recitation's first phrase may be anywhere in the Quran
  }

  /// The reciter is about to say word w (picked in the app, or found).
  void at(int? w) {
    if (w != null) w = math.min(math.max(w, 0), s.nWords - 1);
    _pos = w != null ? s.wordStart[w] : null;
    _lastWord = _shown = w != null ? w - 1 : null;
    _unplaced = 0;
    _unplacedAt = null;
    _recent = [];
    _guessed = null;
    _home = w != null ? _sura[w] : null;
    _settled = w != null;
    _knownAt = _heardS;
  }

  /// The app sends the reciter to word [w] as they recite (a lesson's pass again from its first word, another surah
  /// taken): what they said before it (the phrase being said, and its sounds the model writes only after now) is not
  /// heard again as said from there.
  void seek(int w) {
    at(w);
    _piece = [];
    _since = _heardS;
  }

  /// New audio, and the sounds the model wrote meanwhile; [heardS]: seconds of audio given to the model so far.
  /// A phrase ends at a pause: two sounds (or the last sound and what the model has surely written up to now) at
  /// least _pauseS apart with that much quiet between them (a long madd is loud, so it does not end a phrase).
  List<Message> update(Float32List pcm, List<Token> tokens, double heardS) {
    _heardS = heardS;
    _loud.feed(pcm);
    final out = <Message>[..._voiceBack()];
    for (final tok in tokens) {
      if (tok.t < _since) continue; // said before the reciter was sent on (seek)
      final last = _piece.isEmpty ? null : _piece.last;
      if (last != null && _loud.pauseBetween(last.t, tok.t)) out.addAll(_finish(_piece.length));
      if (_piece.isEmpty) _pieceT0 = math.max(0.0, tok.t - 0.3);
      _piece.add(tok);
      _lastTokenT = tok.t;
    }
    if (_piece.isEmpty) return out;
    final last = _piece.last;
    final settled = heardS - _settleS; // every sound said before this is written by now
    if (settled - last.t >= _pauseS && _loud.pauseBetween(last.t, settled)) return [...out, ..._finish(_piece.length)];
    if (last.t - _pieceT0 > _maxS) out.addAll(_finish(_longestGap()));
    if (tokens.isNotEmpty && _piece.isNotEmpty) out.addAll(_live());
    return out;
  }

  /// session.voice_back: following, once the voice has been back for _backS after a pause, the reciter is most likely
  /// at the word after the last one said (92.5% of pauses in the training recitations), so the marker goes there at
  /// once, shown as a guess until the model hears it. Not for a reciter who went back after 2 of their last 4 pauses.
  List<Message> _voiceBack() {
    final at = _loud.backAt;
    if (!opts.jumps || at <= _guessedAt || _heardS - at < _backS) return const [];
    _guessedAt = at;
    final w = _shown ?? _lastWord; // the phrase before the pause is often placed only after this
    final recentBacks = _back.sublist(math.max(0, _back.length - 4)).where((b) => b).length;
    if (w == null || w + 1 >= s.nWords || recentBacks >= 2) return const [];
    if (_within != null && s.wordStart[w + 1] >= _within!.$2) return const []; // the lesson's end
    _guessed = w + 1;
    return [Interim(next: w + 1)];
  }

  /// The recitation ended (after the model's last sounds were given to update).
  List<Message> stop() => _piece.isNotEmpty ? _finish(_piece.length) : const [];

  /// Can the model start afresh now? Nothing pending, and a long silence up to the very last audio.
  bool canRestart() =>
      _piece.isEmpty &&
      _heardS - _loud.lastVoiceT >= _restartS &&
      _heardS - _settleS - _lastTokenT >= _restartS;

  Uint8List _codes(Iterable<Token> toks) => Uint8List.fromList([for (final t in toks) t.code]);

  /// Where to cut a phrase longer than _maxS: at the longest gap between two sounds in its second half.
  int _longestGap() {
    final p = _piece;
    var best = p.length;
    var gap = -1.0;
    for (var i = math.max(1, p.length >> 1); i < p.length; i++) {
      if (p[i].t - p[i - 1].t > gap) {
        gap = p[i].t - p[i - 1].t;
        best = i;
      }
    }
    return best;
  }

  Candidate _candidate(Place p) =>
      Candidate(w0: p.w0, w1: p.w1, sura: _sura[p.w0], ayah: _ayah[p.w0], ayahEnd: _ayah[p.w1], score: p.score);

  /// For the server (memorize): where the device heard the reciter, when it changed.
  List<Message> _place(int w0, int w1, [bool found = false]) {
    if (!opts.places || (!found && _sent == '$w0-$w1')) return const [];
    _sent = '$w0-$w1';
    return [PlaceMessage(t: _r3(_heardS), w0: w0, w1: w1, found: found)];
  }

  /// session.interim: the marker while the reciter speaks, or the likely ayahs while the place is unknown; the place
  /// not found near the reciter for [_lostS] (another surah, or a wrong place picked), the whole Quran is searched.
  /// When the place near the reciter is unsure, or their last seconds were heard too unclearly (a room's echo, noise),
  /// the whole phrase is read on from where they were ([Locator.readOn]), so the marker goes on with them.
  List<Message> _live() {
    final now = _heardS;
    if (now - _pieceT0 < _minS) return const [];
    if (_pos != null) {
      // the isti'adha and the basmala said before the words: not followed (their words are also the Quran's)
      final k = _before(_codes(_piece), true).$1;
      if (k < 0) {
        _knownAt = now; // being said: the place is not lost
        return const [];
      }
      final piece = _piece.sublist(k);
      if (!_settled && piece.length < _firstSounds) return const [];
      Place? p;
      var q = Uint8List(0);
      for (final secs in const [_liveS, _tailS]) {
        final tail = [for (final t in piece) if (t.t >= now - secs) t];
        q = _codes(tail);
        p = q.length >= 4 ? loc.follow(q, _pos!, within: _within) : null;
        if (p != null && !_inOrder(p)) p = null; // a lesson: not past the next ayah
        if ((p != null && p.score >= 0.55 && p.maybe.isEmpty) || tail.length == piece.length) break;
      }
      if (p == null || p.score < 0.55 || p.maybe.isNotEmpty) {
        final all = _codes(piece);
        final r = all.length >= 4 ? loc.readOn(all, _pos!, within: _within) : null;
        if (r != null && r.score >= _readOn && _inOrder(r)) {
          final fresh = _newest(piece, r.w1);
          if (fresh == _other) return now - _knownAt >= _lostS ? _search(now) : const [];
          _knownAt = now;
          if (fresh != null) return _wentBack(fresh);
          if (_basmalaAside(r)) return const [];
          _shown = _lastWord = r.w1;
          final skipped = loc.skipped(all, r.w0, r.w1);
          return [
            Interim(word: r.w1, hasSaid: true, said: (r.w0, r.w1), skipped: skipped.isEmpty ? null : skipped),
            ..._place(r.w0, r.w1),
          ];
        }
      }
      if (p == null || p.score < 0.55) return now - _knownAt >= _lostS ? _search(now) : const [];
      if (q.length < _farSounds && s.wordStart[p.w0] - _pos! > _far) return const []; // a few sounds, far on: not yet
      final fresh = _newest(piece, p.w1);
      if (fresh == _other) return now - _knownAt >= _lostS ? _search(now) : const [];
      _knownAt = now;
      if (fresh != null) return _wentBack(fresh);
      if (_basmalaAside(p)) return const [];
      _shown = p.w1;
      // "said": the words just recited, shown at once in memorize mode; only when the place is sure
      if (p.maybe.isNotEmpty) return [Interim(word: p.w1, hasSaid: true)];
      final skipped = loc.skipped(q, p.w0, p.w1);
      _lastWord = p.w1;
      return [
        Interim(word: p.w1, hasSaid: true, said: (p.w0, p.w1), skipped: skipped.isEmpty ? null : skipped),
        ..._place(p.w0, p.w1),
      ];
    }
    return _search(now);
  }

  static const int _other = -1; // [_newest]: the newest sounds are other words

  /// The phrase's newest sounds judged on their own, the marker about to go to word w1 (where the last seconds as a
  /// whole fit). null: they are w1's words (or too few to tell). A word: the one they end in, before w1: the reciter
  /// went back and says words again; the last seconds still fit further on as a whole, by what was said before going
  /// back. [_other]: they fit neither: other words are being said (an ayah that goes on otherwise than this one), the
  /// marker stays.
  int? _newest(List<Token> piece, int w1) {
    if (piece.length < _newMin) return null;
    final q = _codes(piece.sublist(math.max(0, piece.length - _newN)));
    final (first, last) = _within != null ? (s.tokWord[_within!.$1], s.tokWord[_within!.$2 - 1]) : (0, s.nWords - 1);
    final lo = s.wordStart[math.max(first, w1 - _backWords)], mid = s.wordStart[w1];
    final hi = s.after(math.min(last, w1 + 1));
    final fit = loc.ends(q, lo, hi);
    var here = 0; // ending in word w1, or in the one after it
    for (var j = mid - lo + 1; j < fit.length; j++) {
      if (fit[j] > here) here = fit[j];
    }
    var back = 0, at = 0; // ending before w1: the nearest of the best
    for (var j = 1; j < mid - lo + 1; j++) {
      if (fit[j] >= back) {
        back = fit[j];
        at = j;
      }
    }
    if (back >= _backMin && back >= here + _backMargin) return s.tokWord[lo + at - 1];
    return here < _hold * q.length ? _other : null;
  }

  /// The reciter went back and is saying word w again: the marker is there.
  List<Message> _wentBack(int w) {
    _shown = _lastWord = w;
    return [Interim(word: w, hasSaid: true, said: (w, w)), ..._place(w, w)];
  }

  /// The end of a phrase that is not the words it was placed on, though its start is: other words were said from there
  /// (an ayah that begins like this one and goes on otherwise). (The last word that is, the sounds of q up to there);
  /// null when the whole phrase is these words, or when its end is the words further on in them (words left out
  /// between: skipped, not other words).
  (int, int)? _unfitEnd(Uint8List q, Place place) {
    final (i, j) = loc.fitsUntil(q, place.w0, place.w1);
    if (q.length - i < _trimSounds || j == 0) return null;
    final at = s.wordStart[place.w0] + j; // the first sound of the stream not said
    var w = s.tokWord[at - 1];
    if (2 * (at - s.wordStart[w]) < s.wordLen[w]) w--; // less than half of it said
    if (w < place.w0 || w >= place.w1) return null;
    final rest = Uint8List.sublistView(q, i);
    final lo = s.wordStart[w + 1], hi = s.after(place.w1);
    if (hi - lo >= rest.length >> 1 && 1 - loc.distance(rest, lo, hi) / rest.length >= _trimFit) return null;
    return (w, i);
  }

  /// The whole Quran searched as the reciter speaks: the place unknown, or lost (not heard near the reciter). Found in
  /// the reciter's surah (or before any phrase was placed): there at once, the marker follows from now on, no pause
  /// needed; in another surah: offered (once a phrase).
  List<Message> _search(double now) {
    if (!opts.find || now < _nextFind) return const [];
    _nextFind = now + _findEveryS;
    var q = _codes(_piece.where((t) => t.t >= now - _tailS));
    if (q.length < 10) return const [];
    final k = _before(q, true).$1;
    if (k < 0) return const []; // the isti'adha (or the basmala) being said
    q = Uint8List.sublistView(q, k);
    if (q.length < 10) return const [];
    final home = _pos != null ? _home : null;
    var (found, cands) = home != null ? _find(q, only: home) : (null, <Place>[]);
    if (found != null && !_hasAyah(found)) found = null; // a basmala: tells nothing about the place
    if (found == null) {
      final (far, others) = home != null ? _find(q, skip: home) : _findFirst(q);
      found = far != null && _hasAyah(far) ? far : null;
      cands = [...cands, ...others];
      stableSort<Place>(cands, (x, y) => _sign(y.score - x.score));
      cands = cands.take(5).toList();
    }
    if (found == null) return _pos == null ? [Interim(candidates: [for (final c in cands) _candidate(c)])] : const [];
    if (!_inOrder(found)) return const []; // a lesson: not past the next ayah
    if (_settled && _sura[found.w0] != home) {
      if (_offered || q.length < _elsewhereSounds || found.w1 - found.w0 + 1 < _elsewhereWords) return const [];
      _offered = true;
      return [Interim(elsewhere: _candidate(found))];
    }
    if (_settled && _pos != null && (s.wordStart[found.w0] - _pos!).abs() <= fwd) {
      // where the reciter was all along (heard unclearly for a moment): no news
      _knownAt = now;
      _lastWord = _shown = found.w1;
      return [Interim(word: found.w1, hasSaid: true, said: (found.w0, found.w1)), ..._place(found.w0, found.w1)];
    }
    at(found.w0);
    _lastWord = _shown = found.w1;
    return [
      Interim(word: found.w1, hasSaid: true, said: (found.w0, found.w1), found: true),
      ..._place(found.w0, found.w1, true),
    ];
  }

  /// session.find: a clear place in the whole Quran (or only in surah [only], or in all but surah [skip]), else with
  /// the phrases just before it.
  /// _findIn, and again without a و and its vowel at the start of the phrase when that fits better: the model often
  /// writes one that was not said as a phrase begins (يا أيها heard as wa-ya ayyuha).
  (Place?, List<Place>) _find(Uint8List q, {int? only, int? skip, (int, int)? within, int min = 0, int lead = 0}) {
    final full = _findIn(q, only: only, skip: skip, within: within, min: min, lead: lead);
    if (full.$1 != null || !_leadW(q)) return full;
    final rest = _findIn(Uint8List.sublistView(q, 2), only: only, skip: skip, within: within, min: min, lead: lead);
    final better = rest.$2.isNotEmpty && (full.$2.isEmpty || rest.$2[0].score > full.$2[0].score);
    return rest.$1 != null || better ? rest : full;
  }

  /// The phrase starts with a و and a short vowel, and goes on past them.
  bool _leadW(Uint8List q) =>
      q.length > 6 && q[0] == s.codeOf('w') && const ['a', 'i', 'u'].any((v) => q[1] == s.codeOf(v));

  /// ...within sounds [within] (a lesson's own range wins), from [min] sounds heard, fitting [lead] sounds better than
  /// the next best place (with the phrases just before it, when they are searched with it).
  (Place?, List<Place>) _findIn(Uint8List q, {int? only, int? skip, (int, int)? within, int min = 0, int lead = 0}) {
    final range = _within ?? within;
    final cands = loc.candidates(q, only: only, skip: skip, within: range);
    if (q.length >= min && _clearBy(cands, q.length, lead)) return (cands[0], cands);
    if (_recent.isNotEmpty) {
      final ctx = _join([..._recent, q]);
      final wide = loc.candidates(ctx, only: only, skip: skip, within: range);
      if (ctx.length >= min && _clearBy(wide, ctx.length, lead)) {
        return (loc.follow(q, s.wordStart[wide[0].w0], within: range), wide);
      }
    }
    return (null, cands);
  }

  /// Locator.clear, and the best place fits [lead] sounds better than the next (the candidates come best first).
  bool _clearBy(List<Place> cands, int n, int lead) =>
      loc.clear(cands, n) && (cands.length < 2 || (cands[0].score - cands[1].score) * n >= lead - 0.05);

  /// The place unknown: a place that fits [_firstLead] sounds better than any other; the pages in view first (from
  /// [_nearSounds], unless a place elsewhere fits [_nearBeat] sounds better); elsewhere in the Quran only from
  /// [_awaySounds], and when it fits clearly better than the best place on them. No pages given: the whole Quran.
  (Place?, List<Place>) _findFirst(Uint8List q) {
    final near = _near;
    if (near == null) return _find(q, lead: _firstLead);
    final (here, mine) = _find(q, within: near, min: _nearSounds, lead: _firstLead);
    if (here != null && !_betterElsewhere(q, here)) return (here, mine);
    var (far, others) = _find(q, min: _awaySounds, lead: _firstLead);
    if (far != null && mine.isNotEmpty && mine[0].score > far.score - _nearMargin) far = null;
    final both = [
      ...mine,
      for (final o in others)
        if (!mine.any((m) => m.w0 <= o.w1 && o.w0 <= m.w1)) o,
    ];
    stableSort<Place>(both, (x, y) => _sign(y.score - x.score));
    return (far, both);
  }

  /// A place off [here] fits the phrase [_nearBeat] sounds better.
  bool _betterElsewhere(Uint8List q, Place here) {
    for (final o in loc.candidates(q, within: _within)) {
      if (o.w1 < here.w0 || o.w0 > here.w1) return (o.score - here.score) * q.length >= _nearBeat - 0.05;
    }
    return false;
  }

  /// How many of the phrase's first sounds are the isti'adha, the basmala, or both, said before the words the reciter
  /// is about to say, and which came first; -1 ([going]: the phrase still being said): it may be one of them, its
  /// start heard so far. The place unknown: the isti'adha only (a basmala then tells where the reciter starts).
  (int, String?) _before(Uint8List q, bool going) {
    final ist = _said(q, 0, s.istiadha, going);
    if (ist < 0) return (-1, 'istiadha');
    if (_pos == null) return (ist, ist != 0 ? 'istiadha' : null);
    final bas = _said(q, ist, _basmala, going);
    if (bas < 0) return (-1, ist != 0 ? 'istiadha' : 'basmala');
    return bas != 0 ? (bas, ist != 0 ? 'istiadha' : 'basmala') : (ist, ist != 0 ? 'istiadha' : null);
  }

  /// The sounds of q from [from] on as [said] (the isti'adha, or the basmala): said whole, where it ends in q; only its
  /// start so far ([going]): -1; else 0. Not when the words the reciter is about to say fit them as well (أعوذ بالله in
  /// 2:66, فاستعذ بالله in 16:98, the basmala in 27:30 or at the start of a surah).
  int _said(Uint8List q, int from, Uint8List said, bool going) {
    final rest = Uint8List.sublistView(q, from);
    if (said.isEmpty || rest.isEmpty) return 0;
    if (rest.length >= 0.7 * said.length) {
      final text = Uint8List.sublistView(rest, 0, math.min(rest.length, said.length + 6));
      final (d, locs) = hw(Query(said), text, 0, text.length);
      final a = locs[0].start, b = locs[0].end;
      if (d <= _saidFit * said.length && a != null && a <= 3) {
        return _isText(Uint8List.sublistView(rest, a, b + 1), d) ? 0 : from + b + 1;
      }
    }
    if (!going) return 0;
    // its start: also without a و (and its vowel) first, the model often hears one as a phrase begins
    final lead = rest[0] != s.codeOf('w')
        ? 0
        : rest.length > 1 && const ['a', 'i', 'u'].any((v) => rest[1] == s.codeOf(v))
            ? 2
            : 1;
    final parts = lead != 0 && rest.length > lead ? [rest, Uint8List.sublistView(rest, lead)] : [rest];
    final fit = _pos == null ? _saidFit : _saidStart;
    for (final part in parts) {
      final (d, locs) = hw(Query(part), said, 0, said.length);
      final a = locs[0].start;
      if (d <= fit * part.length && a != null && a <= 3 && !_isText(part, d)) return -1;
    }
    return 0;
  }

  /// Do the words the reciter is about to say fit these sounds as well (at most d edits), from their first sounds?
  bool _isText(Uint8List part, int d) {
    final pos = _pos;
    if (pos == null) return false;
    final slack = math.min(_textSlack, part.length);
    final hi = math.min(s.stream.length, pos + part.length + slack);
    if (hi <= pos) return false;
    final (dt, locs) = hw(Query(part), s.stream, pos, hi);
    final a = locs[0].start;
    return dt <= d && a != null && a <= pos + slack;
  }

  /// A phrase ended (session.final + judge, placing only: the server judges the words).
  List<Message> _finish(int upTo) {
    final toks = _piece.sublist(0, upTo);
    _piece = _piece.sublist(upTo);
    _offered = false;
    final t0 = _pieceT0;
    final t1 = toks.last.t + 0.3;
    if (_piece.isNotEmpty) _pieceT0 = math.max(t1, _piece[0].t - 0.3);
    var heard = _codes(toks);
    final msg = Piece(t0: _r3(t0), t1: _r3(t1), heard: s.toArabic(heard));
    // the isti'adha and the basmala said before the words: not placed (only the words after them)
    final (k, special) = _before(heard, false);
    if (special != null) msg.special = special;
    heard = Uint8List.sublistView(heard, k);
    final out = <Message>[];
    if (heard.length >= 4) {
      final p = _judge(heard, msg);
      if (p != null) {
        out.addAll(_place(p.w0, p.w1));
      } else if (special == null) {
        // speech not placed: the reader may have read on (_inOrder)
        final w = math.max(_lastWord ?? -1, _shown ?? -1);
        if (_unplacedAt != w) {
          _unplaced = 0;
          _unplacedAt = w;
        }
        _unplaced += t1 - t0;
      }
    }
    return opts.pieces ? [msg, ...out] : out;
  }

  Place? _judge(Uint8List q, Piece msg) {
    Place? place = _pos != null ? loc.follow(q, _pos!, within: _within) : null;
    if (place != null && !_inOrder(place)) {
      // a lesson, placed past the next ayah: the phrase read on from where the reader was, else not placed
      final r = loc.readOn(q, _pos!, within: _within);
      place = r != null && _inOrder(r) ? r : null;
    }
    if ((place == null || place.score < 0.6) && !opts.find) {
      if (place != null && (place.score < 0.45 || q.length < 12)) place = null; // the app will give the place
    } else if (place == null || place.score < 0.6) {
      // unknown or lost: the rest of the reciter's surah, then the rest of the Quran
      final home = _home;
      var (found, cands) = home != null ? _find(q, only: home) : (null, <Place>[]);
      if (found != null && !_hasAyah(found)) found = null; // a basmala: tells nothing about the place
      if (found == null) {
        final (far, others) = home != null ? _find(q, skip: home) : _findFirst(q);
        found = far;
        cands = [...cands, ...others];
        stableSort<Place>(cands, (x, y) => _sign(y.score - x.score));
        cands = cands.take(5).toList();
      }
      if (found != null && !_inOrder(found)) found = null; // a lesson: not past the next ayah
      msg.candidates = [for (final c in cands) _candidate(c)];
      if (found != null && (place == null || found.score >= place.score + 0.15)) {
        if (_settled && _sura[found.w0] != home) {
          // another surah: the reader is asked before going there (for a phrase long enough to tell)
          if (q.length >= _elsewhereSounds && found.w1 - found.w0 + 1 >= _elsewhereWords) msg.elsewhere = _candidate(found);
          place = null;
        } else {
          place = found;
          msg.found = true;
        }
      } else if (cands.isNotEmpty && cands[0].score >= 0.7 && !_hasAyah(cands[0])) {
        place = null; // said before any surah: tells nothing about the place
        msg.special = 'basmala';
      } else if (place != null && (place.score < 0.45 || q.length < 12)) {
        place = null; // a short piece that fits this badly is noise (humming, a cough), not recitation
      }
    }
    if (place != null && _basmalaAside(place)) {
      place = null;
      msg.special = 'basmala';
    }
    if (place != null && place.score < _trimBelow) {
      final cut = _unfitEnd(q, place);
      if (cut != null) {
        // the phrase ends in other words: they are not placed; where they are said is offered to the reader
        // (searched with the words that led there, which both places share)
        final whole = place;
        place = Place(score: place.score, w0: place.w0, w1: cut.$1, maybe: place.maybe);
        final other = Uint8List.sublistView(q, math.max(0, cut.$2 - _leadIn));
        if (opts.find && other.length >= _elsewhereSounds && msg.elsewhere == null) {
          final found = _find(other).$1;
          if (found != null && _hasAyah(found) && found.w1 - found.w0 + 1 >= _elsewhereWords &&
              (found.w1 < whole.w0 || (found.w0 > whole.w1 + _backWords && _inOrder(found)))) {
            msg.elsewhere = _candidate(found);
          }
        }
      }
    }
    if (place == null) {
      if (msg.special != 'basmala' || _pos == null) {
        _recent = [..._recent, q];
        if (_recent.length > 2) _recent = _recent.sublist(_recent.length - 2);
      }
      return null;
    }
    _recent = [];
    final w0 = place.w0, w1 = place.w1;
    if (_guessed != null && msg.t0 >= _guessedAt - 0.5) {
      // the marker jumped ahead as this phrase started: did the reciter go back instead? (The phrase before the
      // pause is often placed only just after the jump: it does not count.)
      _back.add(w0 < _guessed!);
      _guessed = null;
    }
    // When each word was said, spread over the phrase by its sounds (only shown, never judged).
    final first = s.wordStart[w0];
    final total = s.after(w1) - first;
    double at(int k) => _r3(msg.t0 + ((msg.t1 - msg.t0) * (k - first)) / total);
    final skipped = loc.skipped(q, w0, w1);
    msg.words = [
      for (var w = w0; w <= w1; w++)
        if (!skipped.contains(w)) WordVerdict(w: w, v: Verdict.ok, t0: at(s.wordStart[w]), t1: at(s.after(w))),
    ];
    msg
      ..w0 = w0
      ..w1 = w1
      ..score = place.score
      ..extras = [];
    if (skipped.isNotEmpty) msg.skipped = skipped;
    _pos = s.after(w1);
    _lastWord = w1;
    _knownAt = _heardS;
    _home = _sura[w1];
    _settled = true;
    if (_shown == null || _shown! < w1 || _shown! > w1 + 40) _shown = w1;
    return place;
  }

  /// A lesson (its ayahs given) is recited in order: a place starts at most [_ahead] sounds past the reader's word (more
  /// after speech not placed: [_speechRate]), and no further on than the ayah after the one they are in. An ayah left out is a mistake, not a place to go to: the
  /// marker waits, and an ayah further on that begins like the next one is not taken for it. Going back is always
  /// followed.
  bool _inOrder(Place p) {
    if (_within == null) return true;
    if (_lastWord == null && _shown == null) return true;
    final w = math.max(_lastWord ?? -1, _shown ?? -1);
    final n = s.nWords;
    var e = w;
    if (e >= 0) {
      while (e + 1 < n && _sura[e + 1] == _sura[e] && _ayah[e + 1] == _ayah[e]) {
        e++; // the rest of the ayah
      }
    }
    // the next ayah (a basmala: with the surah's first ayah)
    for (var k = 0; k < 2 && e + 1 < n; k++) {
      final s0 = _sura[e + 1], a0 = _ayah[e + 1];
      while (e + 1 < n && _sura[e + 1] == s0 && _ayah[e + 1] == a0) {
        e++;
      }
      if (a0 != 0) break;
    }
    if (p.w0 > e) return false;
    final room = _ahead + (_unplacedAt == w ? _speechRate * _unplaced : 0);
    var ahead = 0; // the sounds of the words between (a basmala's not: it is never shown said)
    for (var x = w + 1; x < p.w0 && ahead <= room; x++) {
      if (s.isBasmala[x] == 0) ahead += s.wordLen[x];
    }
    return ahead <= room;
  }

  bool _hasAyah(Place p) {
    for (var w = p.w0; w <= p.w1; w++) {
      if (s.isBasmala[w] == 0) return true;
    }
    return false;
  }

  /// Basmala words only, away from where the reciter is (neither the next words to say nor just before them): the
  /// basmala said, by habit, before reciting from inside a surah. It places nothing and the marker stays, rather than
  /// going to the next surah's basmala (at the end of a surah) or back to this one's. The basmala of a surah the
  /// reciter starts, or reads on into from the end of the one before, is where they are: followed as any words.
  bool _basmalaAside(Place p) {
    if (_hasAyah(p)) return false;
    final pos = _pos;
    if (pos == null || pos >= s.stream.length) return true;
    final w = s.tokWord[pos];
    return p.w0 != w && p.w1 + 1 != w;
  }
}

int _sign(double x) => x < 0 ? -1 : (x > 0 ? 1 : 0);
