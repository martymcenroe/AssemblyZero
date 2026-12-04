"""A spec's Python test fixtures are validated against the target's JSON Schemas (#4691).

On a real run, an approved spec's Section 10 built `_minimal_pack` omitting a
required `metrics` field and adding a disallowed `target_cost_usd` field, and
passed it to the target's `validate_pack`. Every green iteration failed on the
fixture, which N4 may not edit.

Check 10g (`spec_test_fixtures_match_target_schema`) calls each module-level
fixture in isolation without importing target code, validates its JSON-like
return value against the target's schema on the run's base branch, reports
every validation error at once, and names any fixture that cannot be called
in isolation as unchecked.
"""

from __future__ import annotations

import json
import subprocess
import textwrap
from pathlib import Path

import pytest

from assemblyzero.workflows.implementation_spec.message_addressability import (
    ADDRESSED,
    addresses_draft,
)
from assemblyzero.workflows.implementation_spec.nodes.validate_completeness import (
    CompletenessCannotCheck,
    check_spec_test_fixtures_match_target_schema,
    validate_completeness,
)

PACK_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["version", "scoring"],
    "additionalProperties": False,
    "properties": {
        "version": {"type": "integer"},
        "scoring": {
            "type": "object",
            "required": ["metrics"],
            "additionalProperties": False,
            "properties": {
                "metrics": {
                    "type": "array",
                    "minItems": 2,
                    "maxItems": 2,
                    "items": {"type": "string"},
                },
            },
        },
    },
}

# Sentinel top-level crash proves target code is NEVER imported by the check.
TARGET_VALIDATOR_PY = textwrap.dedent('''\
    from pathlib import Path
    import json
    import jsonschema

    raise AssertionError("target module must never be imported during spec validation")

    SCHEMA_PATH = Path(__file__).resolve().parent.parent / "schemas" / "pack.schema.json"


    def validate_pack(pack: dict) -> None:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        jsonschema.validate(instance=pack, schema=schema)
''')


def _target_repo(tmp_path: Path, schema: dict | str = PACK_SCHEMA) -> Path:
    root = tmp_path / "target"
    (root / "myapp").mkdir(parents=True)
    (root / "schemas").mkdir(parents=True)
    (root / "myapp" / "__init__.py").write_text("", encoding="utf-8")
    (root / "myapp" / "pack.py").write_text(TARGET_VALIDATOR_PY, encoding="utf-8")
    schema_text = schema if isinstance(schema, str) else json.dumps(schema, indent=2)
    (root / "schemas" / "pack.schema.json").write_text(schema_text, encoding="utf-8")
    return root


def _spec_with_python_tests(code: str) -> str:
    return textwrap.dedent('''\
        # Implementation Spec - Pack Validation

        ## 2. Files to Implement

        | Order | File | Change Type | Description |
        |-------|------|-------------|-------------|
        | 1 | `myapp/runner.py` | Add | Pack runner |

        ## 10. Test Mapping

        ### 10.1 Per-criterion test functions

        ```python
    ''') + textwrap.dedent(code).strip() + "\n```\n"


def _git(repo: Path, *args: str) -> None:
    res = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        check=False,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, f"git {args} failed: {res.stderr}"


class TestT1SchemaInvalidFixtureRefused:
    """R1, R2, AC1: a fixture omitting a required property and adding a
    disallowed one is refused, naming the fixture, schema file, and BOTH errors."""

    def test_t1_target_validator_fixture_refused_with_all_errors_and_no_target_import(
        self, tmp_path
    ):
        root = _target_repo(tmp_path)
        spec = _spec_with_python_tests('''\
            from myapp.pack import validate_pack


            def _minimal_pack():
                return {
                    "version": 1,
                    "scoring": {
                        "target_cost_usd": 0.5,
                    },
                }


            def test_valid_pack():
                pack = _minimal_pack()
                validate_pack(pack)
                assert pack["version"] == 1
        ''')

        check = check_spec_test_fixtures_match_target_schema(spec, str(root))

        assert check["passed"] is False
        assert check["check_name"] == "spec_test_fixtures_match_target_schema"
        details = check["details"]
        assert "`_minimal_pack`" in details
        assert "schemas/pack.schema.json" in details
        assert "'metrics' is a required property" in details
        assert "target_cost_usd" in details
        # Revision pinning can read the fixture token and unlock Section 10.
        assert addresses_draft(details, spec).verdict == ADDRESSED

    def test_t1_direct_jsonschema_validate_against_target_schema_refused(self, tmp_path):
        root = _target_repo(tmp_path)
        spec = _spec_with_python_tests('''\
            import json
            from pathlib import Path
            import jsonschema

            SCHEMA = json.loads(Path("schemas/pack.schema.json").read_text())


            def _minimal_pack():
                return {
                    "version": 1,
                    "scoring": {
                        "metrics": [],
                        "target_cost_usd": 1.0,
                    },
                }


            def test_pack_matches_schema():
                jsonschema.validate(_minimal_pack(), SCHEMA)
        ''')

        check = check_spec_test_fixtures_match_target_schema(spec, str(root))

        assert check["passed"] is False
        details = check["details"]
        assert "`_minimal_pack`" in details
        assert "schemas/pack.schema.json" in details
        assert "too short" in details or "minItems" in details or "[]" in details
        assert "target_cost_usd" in details

    def test_t1_validate_completeness_node_blocks_invalid_fixture(self, tmp_path):
        root = _target_repo(tmp_path)
        spec = _spec_with_python_tests('''\
            from myapp.pack import validate_pack


            def _minimal_pack():
                return {
                    "version": 1,
                    "scoring": {"target_cost_usd": 0.5},
                }


            def test_valid_pack():
                validate_pack(_minimal_pack())
                assert True
        ''')

        lld = (
            "# LLD\n\n## 10. Test Plan\n\n"
            "| ID | Scenario | Pass Criteria |\n"
            "|----|----------|---------------|\n"
            "| 010 | valid pack (REQ-1) | validate_pack accepts it |\n"
        )
        audit_dir = tmp_path / "audit"
        audit_dir.mkdir()
        result = validate_completeness(
            {
                "spec_draft": spec,
                "repo_root": str(root),
                "lld_content": lld,
                "files_to_modify": [],
                "pattern_references": [],
                "audit_dir": str(audit_dir),
                "issue_number": 99,
            }
        )

        assert result["validation_passed"] is False
        assert any("`_minimal_pack`" in issue for issue in result["completeness_issues"])
        assert any("schemas/pack.schema.json" in issue for issue in result["completeness_issues"])


class TestT2ValidFixturePasses:
    """R1, AC2: the same spec with the fixture corrected passes, including
    base-branch reads, @pytest.fixture generators, external $ref, and
    negative pytest.raises tests."""

    def test_t2_corrected_fixture_passes(self, tmp_path):
        root = _target_repo(tmp_path)
        spec = _spec_with_python_tests('''\
            import pytest
            from myapp.pack import validate_pack


            def _minimal_pack():
                return {
                    "version": 1,
                    "scoring": {
                        "metrics": ["cost", "turns"],
                    },
                }


            def test_valid_pack():
                pack = _minimal_pack()
                validate_pack(pack)
                assert len(pack["scoring"]["metrics"]) == 2


            def test_invalid_pack_rejected():
                pack = _minimal_pack()
                del pack["scoring"]["metrics"]
                with pytest.raises(Exception):
                    validate_pack(pack)
        ''')

        check = check_spec_test_fixtures_match_target_schema(spec, str(root))

        assert check["passed"] is True
        assert "1 spec fixture check(s) satisfy" in check["details"]

    def test_t2_pytest_fixture_decorator_and_yield_supported(self, tmp_path):
        root = _target_repo(tmp_path)
        spec = _spec_with_python_tests('''\
            import pytest
            from myapp.pack import validate_pack


            @pytest.fixture
            def sample_pack():
                yield {
                    "version": 1,
                    "scoring": {"metrics": ["cost", "turns"]},
                }


            def test_with_fixture(sample_pack):
                validate_pack(sample_pack)
                assert sample_pack["version"] == 1
        ''')

        check = check_spec_test_fixtures_match_target_schema(spec, str(root))

        assert check["passed"] is True
        assert "satisfy" in check["details"]

    def test_t2_reads_schema_from_run_base_branch_not_working_tree(self, tmp_path):
        root = _target_repo(tmp_path)
        _git(root, "init", "-b", "main")
        _git(root, "config", "user.email", "test@example.com")
        _git(root, "config", "user.name", "Test")
        _git(root, "add", ".")
        _git(root, "commit", "-m", "base schema")
        # Create origin/main ref matching the committed strict schema.
        _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")

        # Weaken the working-tree copy so a check that read disk would falsely pass.
        (root / "schemas" / "pack.schema.json").write_text(
            json.dumps({"type": "object"}), encoding="utf-8",
        )

        spec = _spec_with_python_tests('''\
            from myapp.pack import validate_pack


            def _minimal_pack():
                return {"version": 1, "scoring": {"target_cost_usd": 1.0}}


            def test_valid():
                validate_pack(_minimal_pack())
                assert True
        ''')

        check = check_spec_test_fixtures_match_target_schema(
            spec, str(root), base_branch="origin/main",
        )

        assert check["passed"] is False
        assert "'metrics' is a required property" in check["details"]
        assert "target_cost_usd" in check["details"]

    def test_t2_relative_schema_ref_resolved_from_target(self, tmp_path):
        scoring_schema = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "required": ["metrics"],
            "additionalProperties": False,
            "properties": {
                "metrics": {"type": "array", "minItems": 1, "items": {"type": "string"}},
            },
        }
        pack_schema = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "required": ["scoring"],
            "properties": {"scoring": {"$ref": "scoring.schema.json"}},
        }
        root = _target_repo(tmp_path, schema=pack_schema)
        (root / "schemas" / "scoring.schema.json").write_text(
            json.dumps(scoring_schema), encoding="utf-8",
        )
        spec = _spec_with_python_tests('''\
            from myapp.pack import validate_pack


            def _minimal_pack():
                return {"scoring": {"extra": 1}}


            def test_valid():
                validate_pack(_minimal_pack())
                assert True
        ''')

        check = check_spec_test_fixtures_match_target_schema(spec, str(root))

        assert check["passed"] is False
        assert "'metrics' is a required property" in check["details"]
        assert "extra" in check["details"]


class TestT3UncheckableFixturesReported:
    """R3, AC3: a fixture that opens a file or imports target code is reported
    as unchecked in the check's details, never passed silently."""

    def test_t3_fixture_opening_file_reported_unchecked(self, tmp_path):
        root = _target_repo(tmp_path)
        spec = _spec_with_python_tests('''\
            import json
            from myapp.pack import validate_pack


            def _pack_from_file():
                with open("fixtures/pack.json", encoding="utf-8") as f:
                    return json.load(f)


            def test_valid_pack():
                validate_pack(_pack_from_file())
                assert True
        ''')

        check = check_spec_test_fixtures_match_target_schema(spec, str(root))

        assert check["passed"] is True
        details = check["details"]
        assert "unchecked" in details.lower()
        assert "`_pack_from_file`" in details
        assert "opens a file" in details
        assert "not applicable" not in details.lower()

    def test_t3_fixture_reading_via_pathlib_reported_unchecked(self, tmp_path):
        root = _target_repo(tmp_path)
        spec = _spec_with_python_tests('''\
            import json
            from pathlib import Path
            from myapp.pack import validate_pack


            def _pack_from_path():
                return json.loads(Path("fixtures/pack.json").read_text())


            def test_valid_pack():
                validate_pack(_pack_from_path())
                assert True
        ''')

        check = check_spec_test_fixtures_match_target_schema(spec, str(root))

        assert check["passed"] is True
        assert "unchecked" in check["details"].lower()
        assert "`_pack_from_path`" in check["details"]
        assert "not applicable" not in check["details"].lower()

    def test_t3_fixture_importing_target_code_reported_unchecked(self, tmp_path):
        root = _target_repo(tmp_path)
        spec = _spec_with_python_tests('''\
            from myapp.pack import validate_pack


            def _pack_from_target():
                from myapp.defaults import make_default_pack
                return make_default_pack()


            def test_valid_pack():
                validate_pack(_pack_from_target())
                assert True
        ''')

        check = check_spec_test_fixtures_match_target_schema(spec, str(root))

        assert check["passed"] is True
        assert "unchecked" in check["details"].lower()
        assert "`_pack_from_target`" in check["details"]
        assert "myapp.defaults" in check["details"]

    def test_broken_target_schema_raises_cannot_check(self, tmp_path):
        root = _target_repo(tmp_path, schema="{not valid json")
        spec = _spec_with_python_tests('''\
            from myapp.pack import validate_pack


            def _minimal_pack():
                return {"version": 1, "scoring": {"metrics": ["a", "b"]}}


            def test_valid_pack():
                validate_pack(_minimal_pack())
                assert True
        ''')

        with pytest.raises(CompletenessCannotCheck, match="pack.schema.json"):
            check_spec_test_fixtures_match_target_schema(spec, str(root))

    def test_missing_repo_root_raises_cannot_check(self):
        spec = _spec_with_python_tests('''\
            def test_ok():
                assert True
        ''')

        with pytest.raises(CompletenessCannotCheck, match="no repo root"):
            check_spec_test_fixtures_match_target_schema(spec, "")
