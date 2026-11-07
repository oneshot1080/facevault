# SDD ledger — plan: D:\python\facevault\docs\superpowers\plans\2026-09-13-desktop-release-repair.md

| Tasks | Shared output / consumer | Finding |
|---|---|---|
| 1 → 2 | `requirements.lock` feeds the packaged backend build | Implemented in `173589c`; lock uses the PyTorch XPU index and OpenCV 4.11.0.86. |
| 1 → 6 | Build script consumes the lock | `build.ps1` currently installs the lock into its selected interpreter, which mutates `gpu_env`. |
| 2 → 6 | Backend resolver requires `backend/facevault-backend.exe` in release output | Implemented in `173589c`; final packaged smoke test remains. |
| 3 → 6 | Settings contract must compile and test | Implemented in `d0cb043`. |
| 4 → 6 | Obsolete service/watcher paths must be absent | Implemented in `d0cb043`. |
| 5 → 6 | Versioned schema and cache regression must pass | Implemented in `453d127`. |

Task 1: complete (commit 173589c; focused dependency tests passed)
Task 2: complete except packaged executable smoke test (commit 173589c; resolver and .NET build tests passed)
Task 3: complete (commit d0cb043; focused config tests and .NET build passed)
Task 4: complete (commit d0cb043; focused CLI tests and Python compilation passed)
Task 5: complete (commit 453d127; focused migration/cache tests passed)
Task 6: in review (commit c8e3002; packaged backend smoke test passed, frontend 107/107, backend 225 passed/1 skipped, Python compilation passed, Release build passed with 0 warnings and 0 errors)

Ruling: Retain NumPy 1.26.4 and pin OpenCV 4.11.0.86, rather than the plan's OpenCV 5.0.0.93, because the latter's package metadata requires NumPy 2+ and makes the lock impossible to resolve. Cost if wrong: an environment that specifically needs OpenCV 5 APIs would need a tested NumPy-2 migration.
Ruling: Do not mutate `gpu_env` during release verification. Cost if wrong: packaging cannot proceed until PyInstaller is supplied or the user authorizes installing it.
Ruling: After user authorization, install PyInstaller 6.19.0 only; Torch remained 2.13.0+xpu before and after. Cost if wrong: the selected environment gains a build tool and its small dependencies.
Ruling: Disable Ultralytics autoinstall in the build process because it installed `lap` while PyInstaller analyzed optional tracker modules. Cost if wrong: a missing optional Ultralytics dependency fails the build rather than mutating the selected runtime.
Ruling: Use `C:\fv\<8-char-guid>` as PyInstaller's temporary root because the original path created a 249-character directory and failed Windows' 248-character directory limit. Cost if wrong: another system that cannot write `C:\fv` must provide a similarly short writable build root.
