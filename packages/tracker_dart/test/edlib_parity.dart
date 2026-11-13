// Checks lib/src/edlib.dart against Python's edlib, case by case (cases from ../tracker/test/edlib_cases.py).
// Run from packages/tracker_dart/:  dart run test/edlib_parity.dart /tmp/edlib_cases.json
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:talqin_tracker/talqin_tracker.dart';

Uint8List _bytes(Object? xs) => Uint8List.fromList((xs as List).cast<int>());

void main(List<String> args) {
  final cases = jsonDecode(File(args[0]).readAsStringSync()) as Map<String, dynamic>;
  var bad = 0;
  void show(String what, Object c, Object got) {
    ++bad;
    final j = jsonEncode(c);
    if (bad <= 10) print('DIFFERENT $what: ${j.length > 300 ? j.substring(0, 300) : j}\n   got ${jsonEncode(got)}');
  }

  final watch = Stopwatch()..start();
  final hwCases = cases['hw'] as List;
  for (final c in hwCases.cast<Map<String, dynamic>>()) {
    final text = _bytes(c['t']);
    final (d, locs) = hw(Query(_bytes(c['q'])), text, 0, text.length);
    final want = [for (final l in c['locs'] as List) (start: (l as List)[0] as int?, end: l[1] as int)];
    var same = d == c['d'] && locs.length == want.length;
    for (var i = 0; same && i < locs.length; i++) {
      same = locs[i].start == want[i].start && locs[i].end == want[i].end;
    }
    if (!same) show('HW', c, {'d': d, 'locs': [for (final l in locs) [l.start, l.end]]});
  }
  final hwMs = watch.elapsedMilliseconds;
  watch.reset();
  final nwCases = cases['nw'] as List;
  for (final c in nwCases.cast<Map<String, dynamic>>()) {
    final (d, s) = fit(_bytes(c['q']), _bytes(c['t']));
    if (d != c['d'] || s != (c['same'] as int) - (c['d'] as int)) show('NW', c, {'d': d, 'same': s + d});
  }
  final nwMs = watch.elapsedMilliseconds;
  watch.reset();
  final shwCases = cases['shw'] as List;
  for (final c in shwCases.cast<Map<String, dynamic>>()) {
    final (d, used) = prefix(_bytes(c['q']), _bytes(c['t']));
    if (d != c['d'] || used != c['used']) show('SHW', c, {'d': d, 'used': used});
  }
  final shwMs = watch.elapsedMilliseconds;
  print('${hwCases.length} HW cases ($hwMs ms), ${nwCases.length} NW cases ($nwMs ms), ${shwCases.length} SHW cases '
      '($shwMs ms): ${bad > 0 ? '$bad DIFFERENT' : 'all the same as edlib'}');
  exit(bad > 0 ? 1 : 0);
}
