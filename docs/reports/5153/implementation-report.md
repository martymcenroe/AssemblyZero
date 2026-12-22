# Implementation Report — Issue #5153

## Summary

Fixed `tools/enable_dependabot.py:enable_dependabot_for_repo` read-back validation so personal-account private repositories no longer fail with `dependabot_security_updates expected enabled, got absent` when GitHub omits `security_and_analysis` (`null`) on `GET /repos/{owner}/{name}`.

## Changes

- **`tools/enable_dependabot.py`:**
  - In `enable_dependabot_for_repo()`, added `private_sa_omitted` check: when `private is True`, `observed["dependabot_security_updates"] == "absent"`, `observed["vulnerability-alerts"] == "enabled"`, and `observed["automated-security-fixes"] == "enabled"`, read-back accepts `dependabot_security_updates` as verified via `GET /automated-security-fixes` (GitHub's documented endpoint for checking whether Dependabot security updates are enabled).
  - Records an explicit `READ-BACK` status naming all three settings: `verified: dependabot_security_updates=omitted-on-private(verified via automated-security-fixes=enabled), vulnerability-alerts=enabled, automated-security-fixes=enabled`.
  - Preserves fail-loud behavior (and operator alerting) for every genuine mismatch: public repos with `security_and_analysis` absent, private repos with populated `status == "disabled"`, non-200 HTTP on read-back `GET /repos`, and private repos where `vulnerability-alerts` or `automated-security-fixes` is not enabled.
- **`tests/unit/test_enable_dependabot.py`:**
  - Updated `_mock_get_response` and `_routed_get` helpers to distinguish explicit `None` (`"security_and_analysis": null`), `{}` (absent), `private=True`/`False`, and custom read-back HTTP status codes.
  - Added 8 new regression tests covering private repos with `null`/`{}` `security_and_analysis`, private repos with populated `security_and_analysis`, and all five failure modes across public and private repos.
  - Cleaned up two pre-existing ruff import/noqa notices on lines 12–18.
