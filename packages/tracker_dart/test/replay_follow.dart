// The device's search on recorded hearing, clip after clip in recitation order: the same three checks as
// scripts/asr/test_following.py in the training repo (follow, live marker, find an ayah), so it can be compared with
// the server and the TypeScript copy clip by clip (scripts/asr/test_following_device.py there runs all three).
// Run from packages/tracker_dart/:  dart run test/replay_follow.dart sounds.json clips.jsonl results.jsonl
//   (the same files as ../tracker/test/replay_follow.ts)
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:talqin_tracker/talqin_tracker.dart';

const tail = 20; // sounds the marker check hears: about 2 s of recitation

Uint8List _concat(List<Uint8List> parts) {
  final out = Uint8List(parts.fold(0, (n, p) => n + p.length));
  var at = 0;
  for (final p in parts) {
    out.setAll(at, p);
    at += p.length;
  }
  return out;
}

void main(List<String> args) {
  final sounds = Sounds(jsonDecode(File(args[0]).readAsStringSync()) as Map<String, dynamic>);
  final loc = Locator(sounds);
  final clips = [
    for (final l in File(args[1]).readAsLinesSync())
      if (l.trim().isNotEmpty) jsonDecode(l) as Map<String, dynamic>
  ];

  /// As session.find: a clear place from the whole Quran, else with the previous unplaced pieces before it.
  Place? find(Uint8List q, [List<Uint8List> recent = const []]) {
    final cands = loc.candidates(q);
    if (loc.clear(cands, q.length)) return cands[0];
    if (recent.isNotEmpty) {
      final ctx = _concat([...recent, q]);
      final wide = loc.candidates(ctx);
      if (loc.clear(wide, ctx.length)) return loc.follow(q, sounds.wordStart[wide[0].w0]);
    }
    return null;
  }

  final groups = <String, List<Map<String, dynamic>>>{};
  for (final c in clips) {
    (groups['${c['reciter']}/${c['sura']}'] ??= []).add(c);
  }
  final n = <String, int>{};
  void add(String k, [Object v = 1]) => n[k] = (n[k] ?? 0) + (v is bool ? (v ? 1 : 0) : v as int);
  final results = <Map<String, Object?>>[];
  final watch = Stopwatch()..start();
  for (final group in groups.values) {
    stableSort<Map<String, dynamic>>(group, (a, b) => ((a['start'] as num) - (b['start'] as num)).sign.toInt());
    int? pos;
    var recent = <Uint8List>[];
    for (final c in group) {
      final t0 = c['t0'] as int?, t1 = c['t1'] as int?;
      if (t0 == null || t1 == null) {
        add('no_ref');
        continue;
      }
      final pred = (c['pred'] as String).split(' ').where((x) => x.isNotEmpty).toList();
      final q = sounds.encode(pred);
      if (q.length < 4) {
        add('too_short');
        continue;
      }
      add('clips');
      final out = <String, Object?>{'id': c['id']};
      // find: this clip alone, place unknown
      final f = find(q);
      out['find'] = f == null ? null : [f.w0, f.w1];
      add('find_clear', f != null);
      add('find_right', f != null && (f.w1 - t1).abs() <= 1 && (f.w0 - t0).abs() <= 1);
      // marker: the last sounds only, followed from where the reciter was
      if (pos != null) {
        final tq = sounds.encode(pred.sublist(pred.length > tail ? pred.length - tail : 0));
        final m = tq.length >= 4 ? loc.follow(tq, pos) : null;
        out['marker'] = m?.w1;
        add('marker_tried');
        add('marker_right', m != null && (m.w1 - t1).abs() <= 1);
      }
      // follow: the whole clip from where the last one ended (whole-Quran search while unknown or lost)
      Place? place = pos != null ? loc.follow(q, pos) : null;
      if (place == null || place.score < 0.6) {
        final found = find(q, recent);
        if (found != null) {
          place = found;
        } else if (place != null && (place.score < 0.45 || q.length < 12)) {
          place = null;
        }
      }
      out['place'] = place == null ? null : [place.w0, place.w1];
      results.add(out);
      if (place == null) {
        recent = [...recent, q];
        if (recent.length > 2) recent = recent.sublist(recent.length - 2);
        add('follow_unplaced');
        continue;
      }
      recent = [];
      add('follow_end_right', (place.w1 - t1).abs() <= 1);
      add('follow_exact', place.w0 == t0 && place.w1 == t1);
      pos = sounds.after(place.w1);
    }
  }
  final c = (n['clips'] ?? 0) < 1 ? 1 : n['clips']!;
  String pct(String k, [int? of]) => '${(100 * (n[k] ?? 0) / (of ?? c)).toStringAsFixed(2)}%';
  final tried = (n['marker_tried'] ?? 0) < 1 ? 1 : n['marker_tried']!;
  print('${n['clips']} clips in ${(watch.elapsedMilliseconds / 1000).toStringAsFixed(0)} s: '
      'follow end right ${pct('follow_end_right')}, exact ${pct('follow_exact')}, unplaced ${pct('follow_unplaced')} | '
      'marker ${pct('marker_right', tried)} | find right ${pct('find_right')}, '
      'not sure ${(100 * (c - (n['find_clear'] ?? 0)) / c).toStringAsFixed(2)}%, '
      'wrong ${(100 * ((n['find_clear'] ?? 0) - (n['find_right'] ?? 0)) / c).toStringAsFixed(2)}%');
  File(args[2]).writeAsStringSync('${results.map(jsonEncode).join('\n')}\n');
}
