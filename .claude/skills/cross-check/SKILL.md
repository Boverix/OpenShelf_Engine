---
name: cross-check
description: Cross-check the whole OpenShelf codebase for design, security and best practices, and report verified findings. Use when asked for a review, audit or cross-check of the project (not only of a diff).
---

# Cross-check

Review the whole repository as it is now. The argument, if any, narrows the area.

1. Read `CLAUDE.md`, `PLAN.md`, `ARCHITECTURE.md`.
2. Run the baseline and note failures: `python3 -m unittest` (start PostgreSQL first
   if it is down), `ruff check openshelf tests --select E,F,W,B,S,UP,SIM --line-length 120`.
3. Apply `design-check`, `security-audit` and `practices-check`, in that order.
4. Verify before reporting: reproduce each finding with a small script or test in the
   scratchpad. Label anything not reproduced "unverified". Drop false positives.
5. Report findings, most severe first: severity (high, medium, low), `file:line`,
   what goes wrong with a concrete input or state, and the fix. Then list what was
   checked and found sound, and what was not checked.

Do not change code unless asked. The repository is public: never commit a report
that describes an unfixed security problem.
