// What the Talqin API sends and receives (talqin-api: docs/protocol.md), for the mobile app; the Dart copy of
// packages/tracker/src/protocol.ts. The device's tracker (tracker.dart) answers with the same messages.

double _d(Object? x) => (x as num).toDouble();
double? _dn(Object? x) => x == null ? null : (x as num).toDouble();
List<int> _ints(Object? x) => [for (final v in x as List) v as int];

enum Verdict {
  ok,
  tashkeel,
  letter,
  missing,
  unsure;

  static Verdict parse(Object? s) => Verdict.values.byName(s as String);
}

/// One correct way of saying a flagged word, with when it applies.
typedef Way = ({String got, String when});

class WordVerdict {
  final int w; // word index in the whole Quran
  final Verdict v;
  final double t0; // seconds from the start of the recording
  final double t1;
  final Verdict? kind; // for an unsure word: what the difference looked like
  final String? exp; // the expected sounds, in plain Arabic letters with harakat
  final String? got; // what was heard
  final num? conf; // %
  final String? why; // why the correct sound differs from the spelling, or why the word is only unsure
  final List<Way>? ways; // every correct way of saying it, with when it applies (flagged words)
  final (double, double)? piece; // the stretch it was heard in (added by the app)

  const WordVerdict({
    required this.w,
    required this.v,
    required this.t0,
    required this.t1,
    this.kind,
    this.exp,
    this.got,
    this.conf,
    this.why,
    this.ways,
    this.piece,
  });

  factory WordVerdict.fromJson(Map<String, dynamic> j) => WordVerdict(
        w: j['w'] as int,
        v: Verdict.parse(j['v']),
        t0: _d(j['t0']),
        t1: _d(j['t1']),
        kind: j['kind'] == null ? null : Verdict.parse(j['kind']),
        exp: j['exp'] as String?,
        got: j['got'] as String?,
        conf: j['conf'] as num?,
        why: j['why'] as String?,
        ways: j['ways'] == null
            ? null
            : [for (final x in j['ways'] as List) (got: (x as Map)['got'] as String, when: x['when'] as String)],
      );

  WordVerdict withPiece((double, double) p) => WordVerdict(
      w: w, v: v, t0: t0, t1: t1, kind: kind, exp: exp, got: got, conf: conf, why: why, ways: ways, piece: p);

  Map<String, dynamic> toJson() => {
        'w': w,
        'v': v.name,
        't0': t0,
        't1': t1,
        if (kind != null) 'kind': kind!.name,
        if (exp != null) 'exp': exp,
        if (got != null) 'got': got,
        if (conf != null) 'conf': conf,
        if (why != null) 'why': why,
        if (ways != null) 'ways': [for (final x in ways!) {'got': x.got, 'when': x.when}],
      };
}

class Extra {
  final int after; // the word before the extra one
  final String got;
  final double t0;
  final double t1;

  const Extra({required this.after, required this.got, required this.t0, required this.t1});

  factory Extra.fromJson(Map<String, dynamic> j) =>
      Extra(after: j['after'] as int, got: j['got'] as String, t0: _d(j['t0']), t1: _d(j['t1']));

  Map<String, dynamic> toJson() => {'after': after, 'got': got, 't0': t0, 't1': t1};
}

class Candidate {
  final int w0;
  final int w1;
  final int sura;
  final int ayah; // 0 = basmala
  final int ayahEnd;
  final double score; // 0..1

  const Candidate(
      {required this.w0,
      required this.w1,
      required this.sura,
      required this.ayah,
      required this.ayahEnd,
      required this.score});

  factory Candidate.fromJson(Map<String, dynamic> j) => Candidate(
      w0: j['w0'] as int,
      w1: j['w1'] as int,
      sura: j['sura'] as int,
      ayah: j['ayah'] as int,
      ayahEnd: j['ayah_end'] as int,
      score: _d(j['score']));

  Map<String, dynamic> toJson() =>
      {'w0': w0, 'w1': w1, 'sura': sura, 'ayah': ayah, 'ayah_end': ayahEnd, 'score': score};
}

/// A message of a recitation: from the server, or from the device's tracker.
sealed class Message {
  const Message();

  Map<String, dynamic> toJson();

  /// A message from the server (null for one this app does not know).
  static Message? fromJson(Map<String, dynamic> j) => switch (j['type']) {
        'started' => const Started(),
        'interim' => Interim.fromJson(j),
        'piece' => Piece.fromJson(j),
        'done' => const Done(),
        'error' => ErrorMessage(j['message'] as String? ?? ''),
        _ => null,
      };
}

class Started extends Message {
  const Started();
  @override
  Map<String, dynamic> toJson() => {'type': 'started'};
}

class Done extends Message {
  const Done();
  @override
  Map<String, dynamic> toJson() => {'type': 'done'};
}

class ErrorMessage extends Message {
  final String message;
  const ErrorMessage(this.message);
  @override
  Map<String, dynamic> toJson() => {'type': 'error', 'message': message};
}

/// While the reciter speaks: where they are now, the words just said, or the likely places while still unknown.
class Interim extends Message {
  final int? word; // the marker: the last word heard
  final bool hasSaid; // "said" was sent (as a range, or null: the place is not sure)
  final (int, int)? said; // the words just recited (only when the place is sure)
  final List<int>? skipped; // ...and those of them left out (not recited)
  final bool? found; // the place was found just now
  final List<Candidate>? candidates;
  final int? next; // following: the word the reciter is probably starting as the voice comes back (a guess)
  final Candidate? elsewhere; // heard in another surah, while still speaking: offered, not taken (the app asks)

  const Interim(
      {this.word, this.hasSaid = false, this.said, this.skipped, this.found, this.candidates, this.next, this.elsewhere});

  factory Interim.fromJson(Map<String, dynamic> j) {
    final s = j['said'] as List?;
    return Interim(
      word: j['word'] as int?,
      hasSaid: j.containsKey('said'),
      said: s == null ? null : (s[0] as int, s[1] as int),
      skipped: j['skipped'] == null ? null : _ints(j['skipped']),
      found: j['found'] as bool?,
      candidates: j['candidates'] == null
          ? null
          : [for (final c in j['candidates'] as List) Candidate.fromJson(c as Map<String, dynamic>)],
      next: j['next'] as int?,
      elsewhere: j['elsewhere'] == null ? null : Candidate.fromJson(j['elsewhere'] as Map<String, dynamic>),
    );
  }

  @override
  Map<String, dynamic> toJson() => {
        'type': 'interim',
        if (word != null) 'word': word,
        if (hasSaid) 'said': said == null ? null : [said!.$1, said!.$2],
        if (skipped != null) 'skipped': skipped,
        if (found != null) 'found': found,
        if (candidates != null) 'candidates': [for (final c in candidates!) c.toJson()],
        if (next != null) 'next': next,
        if (elsewhere != null) 'elsewhere': elsewhere!.toJson(),
      };
}

/// A phrase, at a pause: where it is and the verdict of each word (reciting from memory), or only where (following).
class Piece extends Message {
  final double t0;
  final double t1;
  final String heard;
  String? special; // 'istiadha' | 'basmala'
  bool? found;
  int? w0;
  int? w1;
  double? score;
  List<WordVerdict>? words;
  List<Extra>? extras;
  List<int>? skipped;
  List<Candidate>? candidates;
  Candidate? elsewhere; // heard in another surah than the reciter's: offered, not taken (the app asks)

  Piece({
    required this.t0,
    required this.t1,
    required this.heard,
    this.special,
    this.found,
    this.w0,
    this.w1,
    this.score,
    this.words,
    this.extras,
    this.skipped,
    this.candidates,
    this.elsewhere,
  });

  factory Piece.fromJson(Map<String, dynamic> j) => Piece(
        t0: _d(j['t0']),
        t1: _d(j['t1']),
        heard: j['heard'] as String? ?? '',
        special: j['special'] as String?,
        found: j['found'] as bool?,
        w0: j['w0'] as int?,
        w1: j['w1'] as int?,
        score: _dn(j['score']),
        words: j['words'] == null
            ? null
            : [for (final w in j['words'] as List) WordVerdict.fromJson(w as Map<String, dynamic>)],
        extras: j['extras'] == null
            ? null
            : [for (final x in j['extras'] as List) Extra.fromJson(x as Map<String, dynamic>)],
        skipped: j['skipped'] == null ? null : _ints(j['skipped']),
        candidates: j['candidates'] == null
            ? null
            : [for (final c in j['candidates'] as List) Candidate.fromJson(c as Map<String, dynamic>)],
        elsewhere: j['elsewhere'] == null ? null : Candidate.fromJson(j['elsewhere'] as Map<String, dynamic>),
      );

  @override
  Map<String, dynamic> toJson() => {
        'type': 'piece',
        't0': t0,
        't1': t1,
        'heard': heard,
        if (special != null) 'special': special,
        if (found != null) 'found': found,
        if (w0 != null) 'w0': w0,
        if (w1 != null) 'w1': w1,
        if (score != null) 'score': score,
        if (words != null) 'words': [for (final w in words!) w.toJson()],
        if (extras != null) 'extras': [for (final x in extras!) x.toJson()],
        if (skipped != null) 'skipped': skipped,
        if (candidates != null) 'candidates': [for (final c in candidates!) c.toJson()],
        if (elsewhere != null) 'elsewhere': elsewhere!.toJson(),
      };
}

/// For the server (reciting from memory with the device following): where the device heard the reciter.
class PlaceMessage extends Message {
  final double t;
  final int w0;
  final int w1;
  final bool found;

  const PlaceMessage({required this.t, required this.w0, required this.w1, this.found = false});

  @override
  Map<String, dynamic> toJson() => {'type': 'place', 't': t, 'w0': w0, 'w1': w1, if (found) 'found': true};
}

/// Client -> server, on WS /v1/riwayat/{id}/recite (audio goes as binary frames: 16 kHz float32, or 16-bit
/// little-endian PCM after a start with [int16], to a server whose [RiwayahInfo.int16] says it reads it).
abstract final class ClientMessage {
  static Map<String, dynamic> start(
          {required int? word,
          required bool check,
          bool device = false,
          bool int16 = false,
          (int, int)? range,
          (int, int)? near}) =>
      {
        'type': 'start',
        'source': 'mic',
        'word': word,
        'check': check,
        if (device) 'tracker': 'device',
        if (int16) 'audio': 'int16',
        if (range != null) 'range': [range.$1, range.$2], // a lesson: only its words are searched
        if (near != null) 'near': [near.$1, near.$2], // the pages in view: the reciter looked for there first
      };
  static Map<String, dynamic> stop() => {'type': 'stop'};
  static Map<String, dynamic> seek(int word) => {'type': 'seek', 'word': word};
  static Map<String, dynamic> serverTracks() => {'type': 'tracker', 'device': false};
}

/// GET /v1/riwayat/{id}/quran: what the app needs to show the Mushaf.
class QuranData {
  final List<(int, String, int)> surahs; // number, name, ayah count
  final Map<String, String> markers; // "sura:ayah" -> end-of-ayah glyph (in the riwayah's Mushaf font)
  final Map<String, (int, int)> pages; // "sura:ayah" -> (Mushaf page, juz)
  final List<String> text; // every word's text
  final List<int> sura; // every word's surah
  final List<int> ayah; // every word's ayah (0 = basmala)
  final List<String> istiadha;

  QuranData._(this.surahs, this.markers, this.pages, this.text, this.sura, this.ayah, this.istiadha);

  factory QuranData.fromJson(Map<String, dynamic> j) {
    final words = j['words'] as List;
    final text = <String>[], sura = <int>[], ayah = <int>[];
    for (final w in words) {
      final x = w as List;
      text.add(x[0] as String);
      sura.add(x[1] as int);
      ayah.add(x[2] as int);
    }
    return QuranData._(
      [for (final s in j['surahs'] as List) ((s as List)[0] as int, s[1] as String, s[2] as int)],
      (j['markers'] as Map).cast<String, String>(),
      {
        for (final e in (j['pages'] as Map).entries)
          e.key as String: ((e.value as List)[0] as int, (e.value as List)[1] as int)
      },
      text,
      sura,
      ayah,
      (j['istiadha'] as List? ?? const []).cast<String>(),
    );
  }

  int get length => text.length;
}

/// A riwayah's streaming model, for following on the device: its files' addresses on the API.
class StreamInfo {
  final String name;
  final String version; // part of the addresses: a new model has new addresses (cache them for good)
  final int size; // bytes of the model file
  final String model; // path of model.int8.onnx on the API
  final String tokens; // path of tokens.txt on the API

  const StreamInfo(
      {required this.name, required this.version, required this.size, required this.model, required this.tokens});

  factory StreamInfo.fromJson(Map<String, dynamic> j) => StreamInfo(
      name: j['name'] as String,
      version: j['version'] as String,
      size: j['size'] as int,
      model: j['model'] as String,
      tokens: j['tokens'] as String);

  Map<String, dynamic> toJson() => {'name': name, 'version': version, 'size': size, 'model': model, 'tokens': tokens};
}

/// GET /v1/riwayat/{id}: a riwayah the server has.
class RiwayahInfo {
  final String id;
  final String name; // in Arabic
  final String short; // in Arabic, for a header
  final String modelName; // the judging model
  final String modelDevice;
  final bool modelInt8;
  final bool mistakes; // the server can check mistakes (false: its judging model is not there yet)
  final StreamInfo? stream; // null: the server follows the reciter itself
  final List<String> audio; // the formats a recitation's audio may come in (older servers: float32 only)

  const RiwayahInfo(
      {required this.id,
      required this.name,
      required this.short,
      required this.modelName,
      required this.modelDevice,
      required this.modelInt8,
      this.mistakes = true,
      required this.stream,
      this.audio = const ['float32']});

  /// The server reads 16-bit audio (start's "audio": "int16"): half the traffic.
  bool get int16 => audio.contains('int16');

  factory RiwayahInfo.fromJson(Map<String, dynamic> j) {
    final m = j['model'] as Map;
    return RiwayahInfo(
      id: j['id'] as String,
      name: j['name'] as String,
      short: j['short'] as String,
      modelName: m['name'] as String,
      modelDevice: m['device'] as String,
      modelInt8: m['int8'] as bool,
      mistakes: j['mistakes'] as bool? ?? true, // older servers always could
      stream: j['stream'] == null ? null : StreamInfo.fromJson(j['stream'] as Map<String, dynamic>),
      audio: [for (final a in j['audio'] as List? ?? const ['float32']) a as String],
    );
  }

  Map<String, dynamic> toJson() => {
        'id': id,
        'name': name,
        'short': short,
        'model': {'name': modelName, 'device': modelDevice, 'int8': modelInt8},
        'mistakes': mistakes,
        'stream': stream?.toJson(),
        'audio': audio,
      };
}
