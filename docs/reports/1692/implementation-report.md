# Implementation report: docs batch (see #1692, see #4958, #4972)

Documentation only; no code under assemblyzero/ or tools/ changed.

1. Standard 0017 line 143 names `tests/unit/test_gate_tool.py`, the file that exists (#4972).
2. Runbook 0903 line 198 names the agy rules wrapper log at the Ubuntu Projects root, the one line #4958 proves moved. Twenty lines wait on the operator's answer (see #4958).
3. The repository half of #1692: the RAG tail in system-overview.md, workflow-interactions.md, ADR 0210 and 0003-file-inventory.md now says the Librarian, Hex and Brutha are retired (ADR-0223), each statement checked against the tip (assemblyzero/rag/, LibrarianNode and tools/rebuild_knowledge_base.py are absent). The wiki half is in another repository and is left (see #1692).
