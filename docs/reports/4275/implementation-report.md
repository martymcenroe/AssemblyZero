# Implementation Report: Cascade Detector Hygiene (#4275, #4276, #4277)

## Scope

- **#4275 (`CP-024` quadratic ReDoS + per-pattern adversarial tests):**
  - Bounded `CP-024`'s gap quantifier in `assemblyzero/hooks/cascade_patterns.py` from `.*?` to `.{0,80}` (matching `CP-020`–`CP-023`), making scans on repeated `"Done. "` linear while preserving its matches.
  - Added `TestReDoSResistance.test_every_default_pattern_resists_repeated_prefix_scans` in `tests/unit/test_cascade_detector.py`, covering every pattern returned by `load_default_patterns()`.
- **#4276 (Mtime-validated user pattern caching):**
  - Added per-process caching in `assemblyzero/hooks/cascade_patterns.py::load_user_patterns` keyed by `(resolved_path, st_mtime_ns, st_size)` with `clear_user_pattern_cache()`, reloading automatically whenever the file is modified and never caching errors (ADR 0236).
- **#4277 (Absolute checkout-relative default config path):**
  - Resolved `_DEFAULT_CONFIG_PATH` against `Path(__file__).resolve().parents[2]` so `load_user_patterns()` never depends on the current working directory.
  - Updated `tests/checkout_telemetry_guard.py::GUARDED_FILES` so the cascade config is watched under `CHECKOUT` only (matching the absolute path).

## Verification Artifacts

- `tests/unit/test_cascade_hygiene_4275.py`
- `tests/unit/test_cascade_detector.py`
- `tests/unit/test_checkout_telemetry_isolation.py`
- `tests/benchmark/test_cascade_detector_latency.py` (`-m benchmark`)
