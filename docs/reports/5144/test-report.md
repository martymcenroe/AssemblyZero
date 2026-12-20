# Test report: issue 5144

Data-only change (one TOML line), so the full suite is not required; the targeted tests that read the file ran.

- `poetry run pytest tests/unit/test_fleet_models.py tests/unit/test_fleet_models_installed_root.py tests/unit/test_agy_catalog.py -q`: 54 passed.
- `poetry run python assemblyzero/fleet_models.py --check`: exit 0. It reads the operator's installed switch at the Projects root before this checkout's copy, so its table still shows the installed `listener` line; the repository copy is the one the tests above load by explicit path.
- `grep -rnF listener tools assemblyzero tests config`: one hit, the role line. No test pins `listener` to `gemini-neon-high`.
