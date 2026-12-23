# Test Report: #5160 AGENTS.md for Codex

## Coverage

`tests/unit/test_agents_md_5160.py` reads the real files and mocks nothing. It checks that `AGENTS.md` exists at the root, opens by saying it is written for Codex, is at most 16,000 bytes, and does not hold the whole text of `CLAUDE.md`. That it contradicts no rule there is checked by reading, not by the test.

## Runs

| Run | Result | Output file, in the primary checkout |
|---|---|---|
| `poetry run pytest tests/unit/test_agents_md_5160.py` | 4 passed, 1 warning | `data/5160-test-a.txt` |
| `poetry run ruff check tests/unit/test_agents_md_5160.py` | All checks passed | `data/5160-ruff-a.txt` |
