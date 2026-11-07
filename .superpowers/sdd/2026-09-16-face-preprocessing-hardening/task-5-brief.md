### Task 5: Regression and release verification

**Files:**
- Modify only tests if a regression test is missing; do not change production behavior in this task.

- [ ] Run `python -m pytest backend/tests -q` with `PYTHONPATH=D:\python\facevault\backend` in `gpu_env`.
- [ ] Run the production-model test with `FACEVAULT_RUN_PRODUCTION_E2E=1` when local `buffalo_l` weights are present; record an explicit skip otherwise.
- [ ] Run `powershell -ExecutionPolicy Bypass -File .\build.ps1` without editing it.
- [ ] Run GitNexus `detect_changes({scope: "compare", base_ref: "5c8835c5", repo: "facevault"})` and verify only preprocessing, ingestion, tests, spec, and plan flows changed.
- [ ] Inspect `git status --short` and confirm the pre-existing `build.ps1` modification remains unstaged/uncommitted.
- [ ] Commit any test-only addition as `test: cover preprocessing regressions`; create no empty commit.
