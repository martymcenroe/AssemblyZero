# Implementation report: batch D24 (issues 3005, 3010)

Base: origin/main `76678137`. Two modules changed; `types.yaml` was read, not edited.

## Issue 3005: test-type detection matches whole words

`assemblyzero/workflows/testing/knowledge/patterns.py`. `detect_test_types` tested each pattern with `pattern.lower() in content_lower`, a bare substring test, so `ui` matched inside "suite", `form` inside "format", `cli` inside "client", `auth` inside "authored" and `api` inside "rapid". A pure-Python plan with a `## Test Suite` heading was detected as needing browser and terminal tests, and their tools (Playwright, Selenium, pexpect) reached the test-plan reviewer's prompt.

The test is now `_mentions(content_lower, pattern.lower())`, a character scan with `str.find`; no `re`. A match counts when:

- no letter or digit stands immediately before it (start of text counts as a boundary), and
- after it comes nothing, or a character that is not a letter or digit, either directly or after a plural ending `s` or `es`.

Decision (reversible default): plurals `s` and `es` are allowed, because LLDs write "apis", "tokens", "buttons", "classes"; nothing else may follow a pattern. The boundary is "not a letter or digit" (`str.isalnum`), not `\b`, because `input()` ends in punctuation, where `\b` would demand a word character after it. One consequence to name: an underscore is a boundary, so `test_cli_args` mentions `cli`. That keeps identifier-style mentions, which `\b` would have dropped.

Two claims in the issue are out of date on origin/main and were checked, not acted on: there is no `_default_test_types` fallback (ADR 0236 deleted it; `load_test_types` reads `types.yaml` or raises), so `types.yaml` is the live pattern source; and the callers are `nodes/load_lld.py:1394` and `:1671`, not 974 and 1187. `load_test_types` and its loud failures are untouched. No `except` was added.

Not in this batch: ordinary English words in `types.yaml` (`load`, `page`, `request`, `flag`, `access`, `app`, `scenario` and others) still detect their types as whole words. The issue raised it as a pattern-quality question ("defer to `framework_detector`"). Filed as issue 4962.

## Issue 3010: TestingWorkflowState declares `max_iterations` once and tells the truth

`assemblyzero/workflows/testing/state.py`:

1. The first `max_iterations: int`, under `# Workflow tracking`, is deleted. The one under the #2344 comment, in `# Test artifacts`, stays with its comment. Ruff's PIE794 finding on the file (field defined multiple times) is gone.
2. The docstring entry now reads "Maximum N5 measurement rounds (DEFAULT_MAX_ITERATIONS; a converging loop may be carried to GREEN_ITERATION_CEILING, #2841)." It names the constants and copies no value.
3. `config_reviewer`'s comment gives `"gemini:3.1-pro"` as its example, in place of `"claude:opus"`, and says the seat table (`core/seats.py`) chooses it.

A fourth change was needed for part 2 to mean anything: `__test__ = False` was the first statement of the class body, above the docstring string, so that string was a bare expression and `TestingWorkflowState.__doc__` was `None`. `__test__ = False` now stands below the docstring, with a comment saying why, and the class's `__doc__` is the docstring. pytest still does not collect the class. Two other classes carry the same defect (`TestScenario` in the same file, and the test-report metadata schema in `testing/audit.py`); they are outside issue 3010 and filed as issue 4963.

### Is `gemini:3.1-pro` the spec the pipeline uses?

Yes. The line the issue cites (`review_test_plan.py:481`) is gone. Today:

- `review_test_plan.py:443-450` resolves the run profile's `impl.test_plan.review` seat (`core/seats.py:59`, `:84`).
- The default profile, `assemblyzero/profiles/gemini.toml` (`DEFAULT_PROFILE = "gemini"`, `seats.py:88`), sets `[defaults] spec = "gemini:3.1-pro"` and has no per-seat override, so the test-plan reviewer's spec is `gemini:3.1-pro`. The new test reads it through `seat_in(load_profile(builtin_path(DEFAULT_PROFILE)), "impl.test_plan.review")`, so it will notice if that changes.
- `gemini:3.1-pro` is an alias: `GeminiProvider.MODEL_MAP` in `core/llm_provider.py` maps `3.1-pro` to the fleet switch's `workflow` role, which `config/fleet-models.toml` sets to `gemini-neon-high`.
- `config_reviewer` itself is a legacy key: `seats.legacy_keys` writes it from the profile and `orchestrator/stages.py:744`, `:1373`, `:2118` seed it from `stage_cfg.get("reviewer", "")`; per `legacy_keys`'s docstring, nothing on a workflow path reads it any more.

### The #2327 comment

The order expected the comment block after the second `max_iterations` (the #2327 text about coverage-augment rounds) to be orphaned above `context_files`. On origin/main it is not: it stands directly above `coverage_augment_attempts: int`, the field it describes (now lines 227-230). No issue filed.

## Version

No version bump: the package stays 0.1.0, as in earlier batches.
