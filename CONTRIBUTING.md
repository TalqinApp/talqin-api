# Contributing

Thank you for helping. A bug, an idea or a wrong verdict: open an issue. For a bigger change, open an issue first, so
that we agree on it before you write it.

## Before a pull request

```bash
python -m pytest talqin/core talqin/test_locate.py      # the tests that need PostgreSQL are skipped without it
```

With a PostgreSQL to try on: `TALQIN_TEST_DATABASE=postgresql://user:password@127.0.0.1:5432/talqin` (an empty one:
the tests delete what is in it).

## The search and the tracker are written more than once

A change to one copy goes into the others too, and they must still give exactly the same answers:

- the search: `talqin/locate.py` (the reference), `packages/tracker/src/locate.ts`,
  `packages/tracker_dart/lib/src/locate.dart`
- the live rules and the steady marker: `packages/tracker/src` (the reference) and `packages/tracker_dart/lib/src`

How to check it: `packages/tracker/README.md` and `packages/tracker_dart/README.md`.

## Rules

- The text of the Quran is never changed by hand. A mistake in it: open an issue with the surah, the ayah and a source.
- Never put a recording, an email or a key in an issue or a commit.
- Docs and comments: plain and short, in English.
- Your contribution is under the licence of this repository (AGPL-3.0).
