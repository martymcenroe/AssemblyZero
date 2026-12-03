# Test Report: Cascade Detector Hygiene (Closes #4275, #4276, #4277)

## Commands Run

1. `poetry --directory /home/mcwiz/Projects/AssemblyZero-4275 run ruff check assemblyzero/hooks/cascade_patterns.py tests/checkout_telemetry_guard.py tests/unit/test_cascade_detector.py tests/unit/test_cascade_hygiene_4275.py`
   - Result: `All checks passed!`
2. `poetry --directory /home/mcwiz/Projects/AssemblyZero-4275 run pytest tests/unit/test_cascade_hygiene_4275.py tests/unit/test_cascade_detector.py tests/unit/test_checkout_telemetry_isolation.py tests/unit/test_loud_failure_check.py tests/unit/test_fail_open_audit.py tests/unit/test_gate_registry.py -q`
   - Result: `137 passed in 7.46s`
3. `poetry --directory /home/mcwiz/Projects/AssemblyZero-4275 run pytest tests/benchmark/test_cascade_detector_latency.py -m benchmark -p no:cacheprovider -q`
   - Result: `2 passed in 0.52s`
4. `poetry --directory /home/mcwiz/Projects/AssemblyZero-4275 run pytest tests/unit -q`
   - Result: `16409 passed, 67 skipped, 7 deselected, 7 xfailed in 506.46s`

## Acceptance Verification

- **#4275 (CP-024 ReDoS bound):** `CP-024` bounded from `.*?` to `.{0,80}`; verified 10,000-repetition `"Done. "` adversarial scan finishes well within budget (`test_cascade_hygiene_4275.py` and `test_cascade_detector.py::TestReDoSResistance`) and existing positive matches remain green.
- **#4276 (User-pattern mtime/size cache):** `load_user_patterns` caches parsed patterns keyed by `(resolved_path, mtime_ns, size)`, invalidates on modification, and never caches load errors (`test_cascade_hygiene_4275.py`).
- **#4277 (Package-root config resolution):** `_DEFAULT_CONFIG_PATH` resolves relative to `Path(__file__).resolve().parents[2]`, making `load_user_patterns()` independent of the process working directory (`test_cascade_hygiene_4275.py` + `test_checkout_telemetry_isolation.py`).
