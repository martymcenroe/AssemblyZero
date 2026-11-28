# 0922 - Implementation Spec: N9 Cleanup Node - Worktree Removal, Lineage Archival, and Learning Summary

**Category:** Runbook / Operational Procedure
**Version:** 1.0
**Last Updated:** 2026-02-25

---

## Purpose

Operational runbook for Implementation Spec: N9 Cleanup Node - Worktree Removal, Lineage Archival, and Learning Summary (Issue #180).

---

## Prerequisites

- Standard AssemblyZero environment
- GitHub CLI authenticated (`gh auth status`)
- Poetry environment active

---

## Procedure

*Procedure steps to be documented.*

---

## Verification

| Check | Command | Expected |
|-------|---------|----------|
| Feature works | `run feature` | Success |

---

## Troubleshooting

### Common Issues

*Document common issues and resolutions here.*

---

## Related Documents

- [Issue #180](https://github.com/issues/180)
- [LLD-180](../lld/active/LLD-180.md)

## Implementation Files

- `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\AssemblyZero\assemblyzero\workflows\testing\state.py`
- `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\AssemblyZero\assemblyzero\workflows\testing\nodes\cleanup_helpers.py`
- `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\AssemblyZero\assemblyzero\workflows\testing\nodes\cleanup.py`
- `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\AssemblyZero\assemblyzero\workflows\testing\nodes\__init__.py`
- `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\AssemblyZero\assemblyzero\workflows\testing\graph.py`
- `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\AssemblyZero\tests\fixtures\mock_lineage\001-lld.md`
- `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\AssemblyZero\tests\fixtures\mock_lineage\005-test-scaffold.py`
- `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\AssemblyZero\tests\fixtures\mock_lineage\052-green-phase.txt`
- `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\AssemblyZero\tests\unit\test_cleanup_helpers.py`
- `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\AssemblyZero\tests\unit\test_cleanup.py`

---

## Revision History

| Version | Date | Changes |
|---------|------|---------|
| 1.0 | 2026-02-25 | Initial version (auto-generated) |
