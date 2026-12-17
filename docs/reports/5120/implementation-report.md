# Implementation report: #5120, a generated dependabot.yml edited by hand afterwards is never rewritten

## The defect

`classify_existing_file` in `tools/generate_dependabot_yml.py` classed any existing file that held a generator header line as `differs` (generated), so under `--apply --convert-existing` a generated file that someone had edited by hand, header kept, was rewritten and the edit lost. The header says who first wrote a file, not that nobody edited it since.

## What changed

`tools/generate_dependabot_yml.py`:

- The header alone no longer proves anything. A file is convertible (`differs`) only when it is byte-equal to a rendering the tool produces for the repository's detected ecosystems: the other lane's rendering, or one of the renderings from before the lanes.
- New state `edited after generation` (`LANE_EDITED`): the file holds the generator header but is byte-equal to none of the known renderings. Its line reads `has .github/dependabot.yml: edited after generation (... never rewritten) — skipping`, and it is skipped before the flag is looked at, so no mode writes it (R1).
- The run's summary keeps its existing line and adds one of its own: `Existing .github/dependabot.yml: N edited after generation (generator header, but no known rendering; never rewritten).` (R2).
- The conversion PR body and the `--convert-existing` help now state the byte-equality proof instead of the header proof.

No new `except` handler was added.

## Recovered renderings

The function that renders the file shipped at a95c8413 (#1572) in `tools/new_repo_setup.py`. Walking every commit that touched `tools/new_repo.py` (following the rename), the renderer's source changed at three commits only:

| Commit | Change | Frozen renderer |
|--------|--------|-----------------|
| a95c8413 (#1572) | first rendering: weekly on Monday, limit 5, grouped minor+patch, generator line naming `new_repo_setup.py` | `render_pre_lane_new_repo_setup` |
| bea362b3 (#1611) | the rename: only the generator line changed, to `new_repo.py` | `render_pre_lane_new_repo` |
| e0a4dc5e (#5106) | the lanes: today's `render_dependabot_yml`, private and public | (live, not frozen) |

The ecosystem detection changed at d09ab3fd (#1594, refactored into `ecosystems_for_markers`, same order and set) and dbf64ebd (comments only), so a pre-lane file was rendered for the same ecosystem list today's detection returns for the same marker files. The lane constants in `tools/enable_dependabot.py` have not changed since e0a4dc5e, so today's two lane renderings are the only lane-era renderings.

Both pre-lane renderers are frozen in the tool, each with a comment naming its commit, and listed in `PRE_LANE_RENDERERS`. A one-off check sliced the historical renderer's source out of `git show` at a95c8413, bea362b3 and e0a4dc5e^, ran it, and compared it with the frozen renderer for all 8 marker subsets: 8/8 byte-equal at each of the three commits.

A pre-lane file rendered for ecosystems the repository no longer has (a marker file added or removed since) matches no rendering for today's ecosystems and is reported `edited after generation`. That is the safe side: the tool declines to convert it.

## Not changed

`tools/new_repo.py` and `tools/enable_dependabot.py` (read only). The fail-open audit, its tests and its list of known sites. The package version.
