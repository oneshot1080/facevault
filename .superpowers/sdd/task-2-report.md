# Task 2 report

## Impact

GitNexus upstream impact was run for `IngestPhotosAsync`, `StopScanAsync`, `AppendLog`, and `PublishScanCompleted`. Results were MEDIUM/LOW for the ambiguous interface/service candidates (maximum 5 impacted symbols, MEDIUM); no HIGH or CRITICAL risk was reported. `PublishScanCompleted` was exact LOW risk (2 direct callers).

## TDD evidence

- RED: filtered test command failed to compile because `ScanSessionCoordinator` did not exist.
- GREEN: `dotnet test frontend.tests/FaceVault.Tests.csproj --filter ScanSessionCoordinatorTests --no-restore` — 8 passed.
- Full suite: `dotnet test frontend.tests/FaceVault.Tests.csproj --no-restore` — 37 passed.

## Implementation

Added application-independent stream ownership with durable snapshots, late-reader state visibility, serialized starts, cancellation, terminal completion-once behavior, error snapshots, and bounded presenter logs.

## Verification and commit

Staged GitNexus `detect_changes` reported 2 changed files, low risk, and no indexed affected processes. Commit: `9f84dbd` (`feat: own folder scans at application scope`).

## Concerns

The repository contains unrelated generated/binary and Python cache modifications; they were not staged. GitNexus currently reports no changed symbols because the new coordinator is not yet indexed.

## Review Fix (a048050..9f84dbd)

### Findings addressed

- `CancelAsync` previously published `IsRunning=false` when `StopScanAsync` threw, even though the ingest stream was still active. The coordinator now retains `IsRunning=true`, clears the cancelling flag, and publishes the explicit status `Cancel failed; scan still running` for both RPC exceptions and unsuccessful (`Success == false`) responses. Stream updates remain authoritative for eventual terminal ownership.
- Added a focused cancellation-RPC failure regression test.
- Added coordinator/presenter integration coverage proving streamed logs remain capped at the presenter's 200-line limit.

### TDD evidence

- RED: `dotnet test frontend.tests/FaceVault.Tests.csproj --filter ScanSessionCoordinatorTests --no-restore` failed the new cancellation test (`Expected ... IsRunning true, but found False`), demonstrating the prior incorrect state transition. The log-cap test passed against the existing presenter behavior.
- GREEN: the same filtered command passed: 10 passed, 0 failed.
- Full suite: `dotnet test frontend.tests/FaceVault.Tests.csproj --no-restore` passed: 39 passed, 0 failed.

### Impact and verification

GitNexus upstream impact was attempted for `ScanSessionCoordinator`, `CancelAsync`, `RunScanAsync`, and `Publish`; the existing index does not contain the newly added coordinator symbols, so each returned UNKNOWN risk with zero indexed dependents (no HIGH/CRITICAL warning). Changes are limited to the coordinator cancellation path, its two regression tests, and this report.

### Review Fix (stale cancellation failure after terminal stream)

- RED: Added `CancelAsync_StaleFailureAfterStreamFinished_DoesNotRepublishRunningState`; focused coordinator tests failed with `Expected ... IsRunning false, but found True` when the delayed cancellation RPC failed after a streamed Finished update.
- GREEN: `CancelAsync` now republishes cancellation failure only while `Current.IsRunning`; terminal stream snapshots remain authoritative. Focused tests passed: 11/11.

### Review Fix (synchronized terminal publication)

- RED: Added `TerminalSnapshot_WinsWhenStopFailureOverlapsPublication`, which holds the terminal state callback while a delayed failing stop RPC completes and asserts the terminal snapshot remains authoritative.
- GREEN: `TryPublish` now serializes every `Current` transition under `_gate`, evaluates cancellation-failure guards against the same locked snapshot, and invokes `StateChanged` after releasing the lock. Focused coordinator tests passed: 12/12.
- GitNexus impact for the coordinator methods returned UNKNOWN/0 because these C# symbols are absent from the current index; no HIGH/CRITICAL warning was reported.
