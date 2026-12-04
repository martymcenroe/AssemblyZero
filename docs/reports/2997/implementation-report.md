# Implementation report: batch D33 (issues 2997, 2998)

Base: origin/main `f96d733a`. Both issues were open; every requirement was re-read at that tip before the edit. Order: #2998 first, then #2997. Scout is live (a runner in `tools/run_scout_workflow.py` and a registered graph in `graph.py`), so it is wired in, not deleted.

## 2998: Scout's file log

- `assemblyzero/workflows/scout/instrumentation.py`: `setup_tracing` takes `assemblyzero_root: Path | None = None`. With `log_dir` omitted, the log goes to `default_log_dir(assemblyzero_root)`, which is `<root>/data/telemetry/scout`, beside the hallucination log's `data/telemetry` sink. Root rule: the root passed in; else `ASSEMBLYZERO_ROOT`; else the repository the package sits in. That is the rule `resolve_roots` in `tools/run_implementation_spec_workflow.py` (lines 346-352) uses for the root it hands, through state, to `record_hallucination_event`. Nothing falls back to the home directory.
- Handler reuse: before creating a `FileHandler`, the function looks on the `assemblyzero.workflows.scout` logger for a `FileHandler` whose `baseFilename` is the same absolute path and reuses it. The handler is returned as `config["file_handler"]` (None when file logging is off), so a caller can `removeHandler` and `close` it. Every existing config key is kept.
- Environment writes (requirement 2): not moved, by the order's default. `setup_tracing` has no caller in `assemblyzero/` or `tools/`, so there is no process owner to hand them to. The docstring now says the call sets `LANGCHAIN_TRACING_V2` and `LANGCHAIN_PROJECT` for the whole process and that the caller owns that change. Follow-up: #4993.

## 2997: Scout's live prompt and brief

- `assemblyzero/workflows/scout/nodes.py`, `gap_analyst_node`: the inline prompt is replaced by `build_gap_analysis_prompt(internal_code, found_repos, topic)`, which restores the XML fence and the ignore-embedded-instructions line. The seat call is unchanged.
- `assemblyzero/workflows/scout/prompts.py`, `build_gap_analysis_prompt`: sanitizing is placed in the builder, the one place every caller passes. `name`, `description`, `license_type` and `readme_summary` go through `sanitize_external_content`. The README is sanitized a second time (the extractor already did it once), which defends a caller that skipped the extractor. `name` is then escaped with `html.escape(..., quote=True)`, so a double quote becomes `&quot;` and cannot end the `name="..."` attribute. `stars` is rendered through `int()`. Each repository now carries `<description>`. `internal_code` is the operator's own file and is not sanitized. The builder's own instructions already cover the live prompt's four asks and its gaps sentence, so they are unchanged. `prompts.py` imports `security.py`, which imports nothing from Scout; `test_circular_imports.py` passes.
- Truncation: the builder's limits stand (README 2000, internal code 3000). The node had cut them at 3000 and 2000. The token budget is already enforced on the full README in `extractor_node`.
- `scribe_node`: the inline brief is replaced by `generate_innovation_brief(topic, found_repos, gap_analysis)`. The empty-analysis halt above it stays, so the template's `ValueError` cannot fire there, and the node does not catch it.
- The runner (`tools/run_scout_workflow.py`) is not edited. It calls `scribe_node` and then `generate_innovation_brief` again, so the brief is built twice. Follow-up: #4994.

## Not built

- `build_summary_prompt` still has no live caller (#4996).
- The sanitizer's regex is not widened. A real run shows it is single-pass: `<<instructions>instructions>` becomes `<instructions>` (#4997).
- The runner is not edited (#4994).
- The brief table is not hardened. A `|` in a description adds a cell, measured (#4995).

## Baselines

No `except` was added or removed and no halt site was added. `fail_open_baseline.json`, `loud_failure_baseline.json` and `gate_registry_baseline.json` are unchanged. No version bump (0.1.0).

Full unit suite: 17429 passed, 66 skipped, 7 deselected, 6 xfailed (592.09s).
