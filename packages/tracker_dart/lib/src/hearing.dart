// The streaming model through sherpa-onnx's recognizer API: audio in, the sounds it heard out, each with its time in
// the recording (the Dart copy of packages/tracker/src/hearing.ts). It hears 0.32 s slices and writes a sound about
// 0.3-0.5 s after it is said. The app gives it sherpa-onnx's native recognizer (Recognizer below); this package has
// no native code, so its tests run anywhere.
import 'dart:typed_data';

import 'sounds.dart';

const int sampleRate = 16000;

/// A sound heard: [code] as Sounds numbers it, [t] seconds from the start of the recitation.
typedef Token = ({int code, double t});

/// What the recognizer heard so far in its current stretch (since it last started afresh).
typedef RecognizerResult = ({List<String> tokens, List<double> timestamps, double startTime});

/// One stream of audio into the recognizer.
abstract interface class RecognizerStream {
  void acceptWaveform(Float32List pcm);
  void inputFinished();
  void free();
}

/// sherpa-onnx's streaming recognizer, as the app runs it.
abstract interface class Recognizer {
  RecognizerStream createStream();
  bool isReady(RecognizerStream s);
  void decode(RecognizerStream s);
  void reset(RecognizerStream s);
  RecognizerResult getResult(RecognizerStream s);
  void free();
}

class Hearing {
  final Recognizer _rec;
  final Sounds _sounds;
  late RecognizerStream _stream;
  double fedS = 0; // seconds of audio given to the model since the start
  int segmentTokens = 0; // sounds written since the model last started afresh
  int _shown = 0; // sounds of the current result already handed out

  Hearing(this._rec, this._sounds) {
    _stream = _rec.createStream();
  }

  /// A new recitation: a fresh stream, times from 0 again.
  void begin() {
    _stream.free();
    _stream = _rec.createStream();
    fedS = 0;
    _shown = segmentTokens = 0;
  }

  /// New audio (16 kHz); returns the sounds the model wrote meanwhile.
  List<Token> feed(Float32List pcm) {
    _stream.acceptWaveform(pcm);
    fedS += pcm.length / sampleRate;
    var decoded = false;
    while (_rec.isReady(_stream)) {
      _rec.decode(_stream);
      decoded = true;
    }
    return decoded ? _collect() : const [];
  }

  /// The recitation ended: half a second of silence and the end of input, so the last sounds come out too.
  List<Token> flush() {
    _stream.acceptWaveform(Float32List(sampleRate ~/ 2));
    _stream.inputFinished();
    while (_rec.isReady(_stream)) {
      _rec.decode(_stream);
    }
    return _collect();
  }

  /// Start afresh, in a long silence: the model's training pieces start after a pause, and its result stays short.
  void restart() {
    _rec.reset(_stream);
    _shown = segmentTokens = 0;
  }

  /// Lets the recognizer go (the app's isolate ends).
  void free() {
    _stream.free();
    _rec.free();
  }

  List<Token> _collect() {
    final r = _rec.getResult(_stream);
    final out = <Token>[];
    for (var i = _shown; i < r.tokens.length; i++) {
      final code = _sounds.codeOf(r.tokens[i]);
      if (code != null) out.add((code: code, t: r.startTime + r.timestamps[i]));
    }
    _shown = segmentTokens = r.tokens.length;
    return out;
  }
}
