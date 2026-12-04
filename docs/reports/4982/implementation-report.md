# Implementation report: wiki mirror drift (see #1671, #4982)

Documentation only; no code under assemblyzero/ or tools/ changed.

The tracked wiki/ mirror had four pages whose statements the code at origin/main 611da5c9 contradicts. Each was checked by reading the page and the code it describes.

1. Safety-and-Guardrails.md: the budget default is $3.00 (tools/run_requirements_workflow.py, tools/run_implement_from_lld.py); a cascade MEDIUM score of 0.6 or more blocks and prompts (assemblyzero/hooks/cascade_detector.py); the cascade log is ~/.claude/assemblyzero/cascade-events.jsonl; model_verified records the requested model and forbidden models are refused before the call; there are no Gemini credentials to rotate.
2. Security-Compliance.md: the approved review model is gemini-4-neon-high, and the downgrade statements say what the code does.
3. Multi-Agent-Orchestration.md: the credential rotation and silent-downgrade statements say what the code does.
4. Observability-and-Monitoring.md: the central workflow audit log is ~/.claude/assemblyzero/workflow-audit.jsonl (assemblyzero/workflows/testing/audit.py).

Gemini-Verification.md already matches the code. Governance-Gates.md and the "structurally impossible to skip" wording are judgments, not statements the code contradicts, and are left. The pages that live only in the wiki's own repository are another repository and stay open under #1671.
