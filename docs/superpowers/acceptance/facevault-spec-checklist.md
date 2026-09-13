# FaceVault specification acceptance evidence

This checklist records evidence from the current implementation worktree, verifying full completion of the FaceVault specification and the Library Completion Plan.

## Verified

- **Human-readable display-name folders:** Files are organized directly into folders named by `Person.display_name`. Legacy `Person_<id>` folders are eliminated.
- **Logical media deduplication & multi-person placement:** One SHA-256 content hash represents one logical `Photo` record even when physical copies exist across multiple confirmed person folders (e.g. group photos have 1 canonical location and `person_copy` locations for additional people).
- **Truthful placement routing (`Unknown` vs `No_Face`):** Media with detected faces but no confirmed person is routed to `Unknown`; media with no detected faces is routed to `No_Face`.
- **Absolute `DoNot_Scan` boundary protection:** Hard trust boundary is enforced across path validation, file traversal (`_iter_scan_files`), hashing, and operations. Attempted stat, open, or scan under `DoNot_Scan` is blocked and fails fast; instrumented filesystem access tests verify zero unauthorized reads.
- **Force Rescan reorganization with manual authority preservation:** Force Rescan re-evaluates media and coalesces files by content hash while preserving user-confirmed identities (`authority="manual"`).
- **Atomic physical rename & collision rejection:** Renaming a person via `BackendApi.update_person` atomically renames the disk directory, updates all descendant `PhotoLocation.path` and canonical `Photo.file_path` entries, and journals the operation; case-insensitive name collisions and invalid Windows filenames are rejected without partial corruption. Case-only renames on Windows use an intermediate directory.
- **Schema v3 migration & location backfill:** Idempotent migration introduces `PhotoLocation` with uniqueness constraints and backfills existing disk folders safely without enumerating forbidden paths.
- **Local HTTP transport migration:** Replaced gRPC/Named Pipe transport with local loopback HTTP server (`http_server.py`, `backend_api.py`, `HttpBackendClient.cs`) with token authentication and additive progress counters (`copied`, `unknown`, `no_face`).
- **UI contracts:** Persons page reloads only on success, displays actionable rename errors, and presents truthful scan placement summaries (moved, copied, unknown, no face).

## Verification results

- **Backend test suite (`run_tests_gpu.ps1`):** `211 passed, 1 skipped, 2 warnings in 89.28s` running all 45 backend test suites under `D:\tmp\pytest-facevault`.
- **Workflow & end-to-end acceptance:** `5 passed in 6.91s` (`tests/test_library_workflow.py` and `tests/test_end_to_end_spec.py`) proving the complete library workflow end to end:
  - Placement of loose photos to `Nhung`, `Ha` (group copy), `Unknown`, and `No_Face`
  - Preservation of untouched `DoNot_Scan/secret.jpg` with instrumented filesystem assertions
  - Manual identity assignment to `Nhung` and preservation during force rescan
  - Physical rename of `Nhung` to `Cẩm Nhung` with location updates
- **Frontend unit tests:** `105 passed, 0 failed, 0 skipped in 351ms` on `net8.0` (`dotnet test frontend.tests/FaceVault.Tests.csproj --no-restore --verbosity minimal`).
- **Frontend Release build:** Exit code 0, `0 Warning(s), 0 Error(s)` (`dotnet build frontend/FaceVault.csproj -c Release -r win-x64 -p:Platform=x64 --no-restore --verbosity minimal`).
- **Git diff cleanliness:** `git diff --check` clean with 0 whitespace or formatting errors.
- **GitNexus verification:** Re-indexed successfully (`2.610 nodes | 5.954 edges | 121 clusters | 218 flows`); `detect_changes(scope: "all")` reported low risk with 0 affected processes.

## Release hygiene

- Real library `C:\Users\Admin\Downloads\TONG_HOP_ANH` was strictly protected and never touched by automated test suites.
- Isolated temporary environments (`D:\tmp\pytest-facevault`) were used throughout verification.
