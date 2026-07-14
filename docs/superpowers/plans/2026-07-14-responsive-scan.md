# Responsive Folder Scan Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a persistent scan-depth setting and make lengthy folder scans discover, report progress, and cancel without making the WinUI app unresponsive.

**Architecture:** The backend normalizes `scan_depth`, walks directory trees incrementally with an active cancellation event, and streams discovery/inference status. The frontend exposes the setting, limits visible logging, and cancels through the server immediately.

**Tech Stack:** Python 3.10, gRPC, pytest, WinUI 3/.NET 8, xUnit.

## Global Constraints

- `0` scans the selected directory only; positive integers include that many subdirectory levels; `all` is unlimited.
- Excluded folders always win over scan depth.
- Only one active scan is controlled by `StopScan`.
- Existing user worktree changes are preserved; no commit is created from the dirty worktree.

---

### Task 1: Depth-aware cancellable backend traversal

**Files:**
- Modify: `backend/facevault/service/grpc_server.py`
- Test: `backend/tests/test_grpc_ingest.py`

**Interfaces:**
- Produces `_parse_scan_depth(value: str | None) -> int | None` where `None` means unlimited.
- Produces depth-aware `IngestPhotos` stream and working `StopScan` cancellation.

- [ ] **Step 1: Write failing backend tests** for parsing `0`, `2`, `all`, and for a nested tree whose depth excludes deeper files.
- [ ] **Step 2: Run `python -m pytest tests/test_grpc_ingest.py -q` and verify RED.**
- [ ] **Step 3: Implement depth parsing, bounded traversal, discovery updates, and an active cancellation event.**
- [ ] **Step 4: Run the ingestion test module and verify GREEN.**

### Task 2: Persistent Settings control

**Files:**
- Modify: `frontend/Views/SettingsPage.xaml`
- Modify: `frontend/Views/SettingsPage.xaml.cs`
- Test: `frontend.tests/Services/ScanDepthPolicyTests.cs`

**Interfaces:**
- Produces a `ScanDepthPolicy` mapping display choices to the backend values `0`, `1`… and `all`.
- Settings load/save includes `scan_depth`.

- [ ] **Step 1: Write failing frontend mapping tests.**
- [ ] **Step 2: Run frontend tests and verify RED.**
- [ ] **Step 3: Add settings UI and load/save integration.**
- [ ] **Step 4: Run frontend tests and verify GREEN.**

### Task 3: Responsive Scan Page

**Files:**
- Create: `frontend/Services/ScanProgressPresenter.cs`
- Modify: `frontend/Views/ScanPage.xaml.cs`
- Test: `frontend.tests/Services/ScanProgressPresenterTests.cs`

**Interfaces:**
- `ScanProgressPresenter` owns a 200-line log buffer and produces throttled display snapshots.
- Scan page calls `StopScanAsync` from the Cancel button immediately and renders discovery/inference states without per-file layout churn.

- [ ] **Step 1: Write failing presenter tests for bounded log and discovery status.**
- [ ] **Step 2: Run frontend tests and verify RED.**
- [ ] **Step 3: Implement the presenter and integrate it into ScanPage.**
- [ ] **Step 4: Run frontend tests and verify GREEN.**

### Task 4: End-to-end verification

- [ ] **Step 1: Run backend ingestion tests.**
- [ ] **Step 2: Run all frontend tests.**
- [ ] **Step 3: Build Release frontend with pinned SDK.**
- [ ] **Step 4: Inspect the diff and run GitNexus `detect_changes` before handoff.**
