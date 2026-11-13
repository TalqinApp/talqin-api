// The marker held steady (the same in packages/tracker/src/steady.ts, for the web page). The tracker (on the device or
// on the server) says several times a second where the reciter is, and is not always right at first: alike ayahs
// start the same, and the end of a word is sometimes heard again. Shown as it comes, the marker jumps to the alike
// place and back, and the page with it. So the marker steps on at once, but goes back or jumps only when the tracker
// says so twice, and far ahead only once the next phrase reads on from there. On 8 recorded recitations it went back
// 321 times; now 25, each where the reciter went back to repeat (where the words said are known). Words heard that read
// on from the marker are never a jump, however many: the marker catches up at once (it had fallen behind, the place
// unsure for a while), rather than waiting for the next phrase.
import 'dart:math' as math;

import 'protocol.dart';

/// Where the marker is: the last word heard ([current]), a guess at the word being started as the voice comes back
/// ([next]), and whether the reciter is about to say current + 1 ([before]: at the start, after a tap).
class Marker {
  final int? current;
  final int? next;
  final bool before;
  const Marker(this.current, this.next, {this.before = false});

  /// The word it is on without the guess: the last word heard, or the next one before any.
  int? get last => current == null ? null : (before ? current! + 1 : current);

  /// The word it is on (following).
  int? get on => next ?? last;

  @override
  bool operator ==(Object other) =>
      other is Marker && other.current == current && other.next == next && other.before == before;
  @override
  int get hashCode => Object.hash(current, next, before);
}

/// Where the marker goes, from what the tracker says. A word here is the one the marker is on: the last word said,
/// or the next one when the reciter is about to say it (at the start, after a tap, after a guess).
class Steady {
  static const _on = 4; // a step on of up to this many words is shown at once
  static const _back = 2; // a step back of up to this many words is not shown
  static const _near = 2; // a second update agrees with the first when this close to it, or a few words on
  static const _far = 12; // this far past the furthest word reached: a jump that also needs the next phrase
  static const _past = 30; // a phrase placed while the marker is up to this far past its end leaves the marker there
  static const _readOn = 4; // a jump far ahead said four times, its words this many on from the first: the reciter
  // reads on there (alike ayahs start alike for a few words, then part)

  int? _top; // the furthest word the marker reached
  // the reciter's place heard for sure since the start, a word tapped or another surah gone to: two words or more said
  // together where the marker went, or a phrase placed (one word may be the model's و as the voice starts, alike the
  // first word of where the marker waits)
  bool _sure = false;
  _Jump? _jump; // a move the tracker said once
  (int, int, int)? _farPhrase; // a phrase placed far ahead (w0, w1, phrases ended then), until the next reads on
  (int, int)? _lastPhrase; // the last phrase placed: its first and last word
  int _phrases = 0; // phrases ended so far

  /// A new recitation, or the reciter tapped a word.
  void reset() {
    _sure = false;
    _top = null;
    _jump = null;
    _farPhrase = null;
    _lastPhrase = null;
    _phrases = 0;
  }

  /// The marker moved to word w (here, or from outside: the server's phrase far from the device's marker).
  void moved(int w) {
    _jump = null;
    _farPhrase = null;
    _top = math.max(_top ?? w, w);
  }

  /// A phrase ended without moving the marker.
  void ended() => _phrases++;

  /// What [msg], from the tracker following the reciter, does to marker [m]: the marker after it (the same one when
  /// it stays), and the words said that can be shown now.
  (Marker, List<(int, int)>) take(Message msg, Marker m) {
    switch (msg) {
      case Interim(word: final word?):
        final (to, said) = _live(m.on, word, msg.said, found: msg.found == true);
        return (to != null ? Marker(to, null) : m, said);
      case Interim(next: final next?):
        // a guess as the voice comes back: shown only when it is the word after the marker (from further away it
        // comes from a place the marker did not take)
        final last = m.last;
        final shown = last != null && next - last > 0 && next - last <= 2;
        return (shown ? Marker(m.current, next, before: m.before) : m, const []);
      case Piece(w1: final w1?) when msg.w0 != null && msg.words != null:
        final to = _placed(m.on, msg.w0!, w1, found: msg.found == true);
        return (to != null ? Marker(to, null) : m, const []);
      case Piece():
        ended();
        return (m, const []);
      case Done():
        return (m.next != null ? Marker(m.current, null, before: m.before) : m, const []);
      default:
        return (m, const []);
    }
  }

  /// The tracker heard the reciter up to [word], with the marker on word [at]; [said] is the words just said, null
  /// when the tracker is not sure of the place. Returns the word the marker goes to (null: it stays), and the words
  /// said that can be shown now.
  (int?, List<(int, int)>) _live(int? at, int word, (int, int)? said, {bool found = false}) {
    final now = [if (said != null) said];
    final two = said != null && said.$2 > said.$1;
    if (at == null || found) {
      if (found || two) _sure = true;
      moved(word);
      return (word, now);
    }
    final d = word - at;
    if (d == 0 || (d > 0 && d <= _on)) {
      if (two) _sure = true;
      moved(word);
      return (word, now);
    }
    if (d < 0 && d >= -_back) {
      _jump = null;
      return (null, now);
    }
    // the words just said read on from the marker (it had fallen behind): there at once, however far
    if (said != null && said.$1 <= at + 1 && word > at) {
      if (two) _sure = true;
      moved(word);
      return (word, now);
    }
    // ...or, in the next phrase, from a phrase placed far ahead: the reciter is there
    final f = _farPhrase;
    if (said != null && f != null && _phrases > f.$3 && said.$1 >= f.$1 - _near && said.$1 <= f.$2 + 1 && word >= f.$2) {
      _sure = true;
      moved(word);
      return (word, now);
    }
    // said again from the start of the phrase just placed (going over it once more, the most common way back): there
    // at once, the reciter sees it follows them
    final lp = _lastPhrase;
    if (said != null && lp != null && word < at && said.$1 >= lp.$1 - 1 && said.$1 <= lp.$1 + 1 && word <= lp.$2) {
      moved(word);
      return (word, now);
    }
    if (said == null) {
      // not sure, but back where the marker had already got to (it went back for an alike phrase): there again
      final top = _top;
      if (top != null && at < top - _back && word >= top - _back && word <= top + _on) {
        moved(word);
        return (word, const []);
      }
      return (null, const []);
    }
    // the place not heard for sure yet: where the marker is was only a guess at where the reciter would begin (the
    // start, a word tapped, another surah gone to), the first words heard for sure are where they did, however far
    if (two && !_sure) {
      _sure = true;
      moved(word);
      return (word, now);
    }
    final j = _jump;
    if (j != null && _agrees(word)) {
      j.w = word;
      j.n++;
      j.said.add(said);
      // far: once the next phrase reads on from there, or the reciter clearly reads on there in this one
      if (j.n >= 2 && (!j.far || _phrases > j.since || (j.n >= 4 && j.w - j.first >= _readOn))) {
        _sure = true;
        moved(word);
        return (word, j.said);
      }
      return (null, const []);
    }
    _jump = _Jump(word, said: [said], far: _isFar(at, word), since: _phrases);
    return (null, const []);
  }

  /// A phrase ended, placed at words [w0]..[w1], with the marker on word [at]. Returns the word the marker goes to
  /// (null: it stays). The phrase is placed after the voice comes back, a long one later still: a marker already a
  /// little past its end stays there. One that reads on from the marker is not a jump: the marker goes to its end.
  int? _placed(int? at, int w0, int w1, {bool found = false}) {
    ended();
    _lastPhrase = (w0, w1);
    final sure = _sure;
    _sure = true; // a phrase placed: the place is heard for sure
    if (at == null || found || at == w1) {
      moved(w1);
      return w1;
    }
    if (at - w1 > 0 && at - w1 <= _past) {
      _jump = null;
      return null;
    }
    if (w0 <= at + 1 && w1 > at) {
      moved(w1);
      return w1;
    }
    if (sure && _isFar(at, w1)) {
      _jump = _Jump(w1, said: [], far: true, since: _phrases - 1); // the next phrase must read on from it
      _farPhrase = (w0, w1, _phrases - 1);
      return null;
    }
    moved(w1);
    return w1;
  }

  bool _isFar(int at, int w) => w - math.max(at, _top ?? at) > _far;

  bool _agrees(int w) {
    final j = _jump;
    // after a phrase placed far, the first words heard of the next one may already be a few on
    return j != null && w - j.w >= -_near && w - j.w <= (j.said.isNotEmpty ? _on : 2 * _on);
  }
}

class _Jump {
  int w; // where the marker would go
  final int first; // ...where it was first said
  int n = 1; // updates that said so
  final List<(int, int)> said; // their words said, shown once the marker goes there
  final bool far;
  final int since; // phrases ended when it was first said

  _Jump(this.w, {required this.said, required this.far, required this.since}) : first = w;
}
