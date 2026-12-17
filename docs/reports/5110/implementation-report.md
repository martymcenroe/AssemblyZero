# Implementation report: #5110, the dependabot nightly and the repository lookups honor live_copies for a repository with two checkouts

## Ruling

The operator ruled on 2026-12-16 (issue comment 7791356996) and again on 2026-12-17, recorded on the issue under `Operator ruling: given`: honor `live_copies` in the configured Projects roots setting in `assemblyzero/core/projects_root.py` and `tools/dependabot_review.py`; keep refusing a repository under two roots with no `live_copies` entry, as #4779 R2 does; leave the Windows-side checkouts untouched.

## What changed

### `assemblyzero/core/projects_root.py`

- `LIVE_COPIES_KEY = "live_copies"`: the roots setting's optional key. Its shape is `{"<name>": {"path": "<absolute path in Ubuntu's spelling>", "word": "<where the operator's word is recorded>"}}`; only `path` is read.
- `live_copy_named(setting, name, windows)`: the path the entry for `name` names, spelled for the side (`spell_root`), or `None` when the setting has no `live_copies` or no entry for `name`. A `live_copies` that is not an object, or an entry for `name` that is not an object, has no `path` string, has a relative path, or holds `..`, raises `LiveCopyRefused` naming the setting and the reason. Entries for other names are not judged.
- `live_copy(name, copies, setting, windows)`: the one copy to use when `copies` holds more than one. No setting or no entry raises `DuplicateCopies` naming every copy. An entry naming a folder that is not one of the copies found (compared resolved and case-normalised), or one with no `.git` folder, raises `LiveCopyRefused`. No copy is chosen by guess.
- `_setting_data(setting)`: the read-and-parse half of `_roots_as_written`, split out so both readers share it. Its handlers all raise, as before.
- `_chosen_copy(name, copies, setting, windows)`: the checks of `live_copy` without its refusal for a missing entry: the named copy, `None` when no copy is named, or `LiveCopyRefused`. `live_copy` and `repositories` both use it, so neither needs an `except` handler.
- `locate_repo` and `repositories` honor `live_copies` (scope settled from the ruling comment, which says to update `projects_root.py` so that "the tool resolves to that named live copy instead of failing with `#duplicate-clone`" and does not confine the change to the nightly). With more than one copy, `locate_repo` returns the named copy, raises `DuplicateCopies` (a `RuntimeError`, same first words as before) with no entry, and raises `LiveCopyRefused` for an entry that cannot be used. `repositories` lists a mapped name by its named copy only and leaves it out of `twice`; an unmapped name stays in `twice`; an entry that cannot be used raises `LiveCopyRefused` before anything is listed.
- `_setting_for(given)`: the lookups read `live_copies` only when every root searched is one of the configured setting's roots, whether the caller passed them or not. Most tools pass `projects_roots()` themselves, so they get the entries; a lookup over other roots (a test's `tmp_path`, a tool's `--root`) reads none and refuses a duplicate as before. Without this, a test of a duplicate under temporary roots read the machine's real entries and was refused for the wrong reason.

### `tools/dependabot_review.py`

- `resolve_target_repo_dir`: with more than one copy, it now calls `_live_copy`, which reads the configured roots setting and returns the copy `live_copies` names. With roots passed explicitly no setting is read, so the old refusal stands.
- `_live_copy` maps `DuplicateCopies` to `DuplicateTargetRepoError` (same first words as before: `the repository <name> exists under more than one Projects root: ...`, now also naming `live_copies` as the way out), `LiveCopyRefused` to the new `LiveCopyRefusedError`, and an unreadable setting to `TargetRootsConfigError`. Every handler raises.
- `LiveCopyRefusedError` subclasses `DuplicateTargetRepoError`; each class carries `tag`. `process_repo`'s existing handler records `<repo>#<tag>`: `#duplicate-clone` with no entry, `#live-copy-refused` for an entry that cannot be used. No new `except` handler was added.
- The pre-pass skip of #5107 needed no change: `_repo_level_errors` already takes any non-numeric tag, so either refusal is counted once a night.

### `docs/runbooks/0911-dependabot-pr-audit.md`

The duplicate-clone sentence is replaced by a paragraph giving the entry's shape and the three outcomes. Nothing else in the runbook changed.

## Where the entries live

The roots setting is the file that `.assemblyzero/config.json` in the operator's home folder names at `paths.projects_roots_file.unix` (Ubuntu) or `.windows`. It lives outside this repository. This change writes nothing to it.

## Not changed

- No checkout, folder or worktree on the Windows side was changed, moved or removed; the nightly never touches the copy it does not use.
- The fail-open audit, its tests and its baseline are untouched.
- The version is unchanged.
