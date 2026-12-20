---
name: testing
description: Choose and run meaningful checks for code changes, regressions, and integration behavior.
---

Use the repository's documented test commands and existing test conventions.
Choose checks that could catch the actual failure: public behavior, persisted
state, error paths, or integration boundaries. For a bug, reproduce the failure
before fixing it when practical. Avoid tests that merely restate implementation.
Use disposable directories or fixtures for side effects. Report which checks
passed, which failed, and which could not run; a skipped check is not a pass.
