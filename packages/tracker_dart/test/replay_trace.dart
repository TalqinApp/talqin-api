// The Dart tracker against the TypeScript one, step by step on whole recordings: ../tracker/test/record_trace.ts
// kept, for every 0.1 s of audio, the sounds the real model wrote and what the TypeScript tracker answered; here the
// same audio and sounds go into lib/src/tracker.dart, which must answer exactly the same (every message, every number)
// and let the model start afresh at the same moments; and its messages, fed to lib/src/steady.dart as the app feeds
// them, must leave the marker where the TypeScript steady.ts left it, showing the same words said.
// Run from packages/tracker_dart/:  dart run test/replay_trace.dart <bundle dir> <trace.jsonl>
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:talqin_tracker/talqin_tracker.dart';

bool same(Object? a, Object? b) {
  if (a is num && b is num) return a == b;
  if (a is List && b is List) {
    if (a.length != b.length) return false;
    for (var i = 0; i < a.length; i++) {
      if (!same(a[i], b[i])) return false;
    }
    return true;
  }
  if (a is Map && b is Map) {
    if (a.length != b.length) return false;
    for (final k in a.keys) {
      if (!b.containsKey(k) || !same(a[k], b[k])) return false;
    }
    return true;
  }
  return a == b;
}

void main(List<String> args) {
  final bundle = args[0];
  final sounds = Sounds(jsonDecode(File('$bundle/sounds.json').readAsStringSync()) as Map<String, dynamic>);
  final words = jsonDecode(File('$bundle/words.json').readAsStringSync()) as Map<String, dynamic>;
  final tracker = Tracker(sounds, Locator(sounds), Uint8List.fromList((words['sura'] as List).cast<int>()),
      Uint16List.fromList((words['ayah'] as List).cast<int>()));
  Float32List? audio;
  var steady = Steady();
  var marker = const Marker(null, null);
  var steps = 0, messages = 0, bad = 0, run = '';
  final watch = Stopwatch()..start();
  void differ(String what, Object? want, Object? got) {
    if (++bad <= 10) print('DIFFERENT $run, $what:\n   TypeScript ${jsonEncode(want)}\n   Dart       ${jsonEncode(got)}');
  }

  List<Token> tokens(Object? xs) =>
      [for (final x in xs as List) (code: (x as List)[0] as int, t: (x[1] as num).toDouble())];
  for (final line in File(args[1]).readAsLinesSync()) {
    if (line.isEmpty) continue;
    final step = jsonDecode(line) as Map<String, dynamic>;
    if (step.containsKey('rec')) {
      run = '${step['rec']} ${step['how']}';
      final bytes = File('$bundle/${step['rec']}.f32').readAsBytesSync();
      audio = bytes.buffer.asFloat32List(bytes.offsetInBytes, bytes.lengthInBytes ~/ 4);
      final o = step['opts'] as Map<String, dynamic>;
      final within = step['within'] as List?; // a lesson's first and last word
      final near = step['near'] as List?; // the pages in view (the place unknown)
      tracker.start(
          step['word'] as int?,
          TrackOptions(
              find: o['find'] as bool, jumps: o['jumps'] as bool, pieces: o['pieces'] as bool, places: o['places'] as bool),
          within: within == null ? null : (within[0] as int, within[1] as int),
          near: near == null ? null : (near[0] as int, near[1] as int));
      final word = step['word'] as int?;
      steady = Steady();
      marker = Marker(word != null ? word - 1 : null, null, before: true);
      continue;
    }
    steps++;
    final k = step['k'];
    if (k == 'seek') {
      // the reciter sent back (a lesson's pass again): the tracker, and the app's marker, as the app does
      final w = step['word'] as int;
      tracker.seek(w);
      steady.reset();
      marker = Marker(w - 1, null, before: true);
      final shown = [marker.current, marker.next, marker.before];
      if (!same(step['marker'], shown)) differ('the marker after the seek', step['marker'], shown);
      continue;
    }
    final List<Message> out;
    if (k == 'stop') {
      out = tracker.stop();
    } else if (k == 'flush') {
      out = tracker.update(Float32List(0), tokens(step['tokens']), (step['heardS'] as num).toDouble());
    } else {
      final at = k as int;
      final pcm = Float32List.fromList(Float32List.sublistView(audio!, at, at + 1600 > audio.length ? audio.length : at + 1600));
      out = tracker.update(pcm, tokens(step['tokens']), (step['heardS'] as num).toDouble());
      final can = tracker.canRestart();
      if (can != step['can']) differ('at ${at / 16000} s, may the model restart', step['can'], can);
    }
    final got = [for (final m in out) m.toJson()];
    messages += got.length;
    if (!same(step['out'], jsonDecode(jsonEncode(got)))) differ('at step $k', step['out'], got);
    // the app's marker, from the same messages
    final said = <List<int>>[];
    for (final m in [...out, if (k == 'stop') const Done()]) {
      if (m is PlaceMessage) continue;
      final (to, s) = steady.take(m, marker);
      marker = to;
      said.addAll([for (final (a, b) in s) [a, b]]);
    }
    final shown = {'marker': [marker.current, marker.next, marker.before], if (said.isNotEmpty) 'said': said};
    final want = {'marker': step['marker'], if (step['said'] != null) 'said': step['said']};
    if (!same(want, jsonDecode(jsonEncode(shown)))) differ('the marker at step $k', want, shown);
  }
  print('$steps steps, $messages messages in ${(watch.elapsedMilliseconds / 1000).toStringAsFixed(1)} s: '
      '${bad > 0 ? '$bad DIFFERENT' : 'all the same as the TypeScript tracker (messages and marker)'}');
  exit(bad > 0 ? 1 : 0);
}
