# Implementation Report: #5137

## What changed

- `config/cascade_block_patterns.json` is the cascade patterns config, tracked; its bytes are those of the old tracked copy.
- `data/unleashed/cascade_block_patterns.json` is removed from git (`git rm`); git now tracks nothing under `data/unleashed` (R3).
- `assemblyzero/hooks/cascade_patterns.py`: `_DEFAULT_CONFIG_PATH` is `config/cascade_block_patterns.json`, still resolved from the checkout root (#4277); the `load_user_patterns` docstring names the new path (R1).
- `tests/checkout_telemetry_guard.py`: `CASCADE_CONFIG` is the new path, so the suite's redirect (#4249), the session guard and the latency benchmark follow it.
- `tests/unit/test_checkout_telemetry_isolation.py`: the two #4249 tests that spelled the old path take `CASCADE_CONFIG`.

## R2: a copy at the old path

The old path is not read. A file left at `data/unleashed/cascade_block_patterns.json` is never loaded, written, moved or deleted by the code; its absence changes nothing. That follows from the code:

- The tracked copy held `"enabled": true` and `"patterns": []`, so `load_user_patterns` returned `[]` for it, the same as for no file. Every copy that is the tracked content loads nothing either way.
- A copy someone edited is a modified tracked file. Git will not update a checkout over it: `git pull` (with `pull.rebase = true`) stops on unstaged changes, so the edit is seen, never silently dropped, and its patterns move to `config/`.
- Reading the old path as a fallback would keep the transcript folder as a config source, which this issue removes.

When a checkout updates past this commit, git removes its clean tracked copy of the old file, as it does for any file a commit removes; its contents are at `config/`. Git leaves the `data/unleashed` folder while anything else is in it. The change has no code that deletes, moves or renames anything under `data/unleashed`. The one removal is R3's `git rm`, in this branch's new worktree, of the tracked copy `git worktree add` had written there minutes before (the folder held nothing else); no other checkout's `data/unleashed` was touched.
