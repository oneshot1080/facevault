# Backend Single-Instance Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ensure one shared backend owns port 50051/Named Pipe, while every frontend reuses it safely.

**Architecture:** A backend-owned Windows mutex rejects duplicate `run-grpc` launches. A testable frontend coordinator serializes ping/spawn/readiness work so only one child process is created per frontend and a running backend is reused.

**Tech Stack:** Python 3.10+, pywin32, gRPC, .NET 8, WinUI 3, xUnit.

## Global Constraints

- Run GitNexus upstream impact analysis before modifying existing symbols; report HIGH/CRITICAL risk before editing.
- Use TDD: write and observe each failing test before production implementation.
- Do not stage build/cache/generated protobuf artifacts.
- Keep Named Pipe as the production frontend endpoint; TCP remains internal to the backend proxy.

---

### Task 1: Backend-owned mutex

**Files:**
- Create: `backend/facevault/service/backend_instance.py`
- Modify: `backend/facevault/main.py`
- Test: `backend/tests/test_backend_instance.py`

**Interfaces:**
- `BackendInstanceLock.acquire(name: str = "Local\\FaceVault.Backend") -> BackendInstanceLock`
- `lock.acquired: bool`; `lock.close() -> None`.

- [ ] **Step 1: Write failing tests** for first acquisition, duplicate rejection, and releasing the owned mutex.
- [ ] **Step 2: Run** `python -m pytest backend/tests/test_backend_instance.py -q`; expect import/attribute failure.
- [ ] **Step 3: Implement** a pywin32 mutex wrapper with no-op fallback only on non-Windows test hosts.
- [ ] **Step 4: Modify `run_grpc`** to acquire before `serve()`, return without binding on duplicate, and release in `finally`.
- [ ] **Step 5: Run targeted tests** and `backend/tests/test_grpc_spec.py -q`.
- [ ] **Step 6: Commit** `fix: prevent duplicate backend instances`.

### Task 2: Frontend startup coordinator

**Files:**
- Create: `frontend/Services/BackendStartupCoordinator.cs`
- Modify: `frontend/App.xaml.cs`
- Modify: `frontend.tests/FaceVault.Tests.csproj`
- Test: `frontend.tests/Services/BackendStartupCoordinatorTests.cs`

**Interfaces:**
- `Task<bool> EnsureReadyAsync(Func<Task<bool>> ping, Func<Process?> spawn, TimeSpan timeout)`.
- A single coordinator instance serializes concurrent callers and returns true only after a Ping succeeds.

- [ ] **Step 1: Write failing xUnit tests** proving an existing backend is reused, concurrent requests spawn once, and timeout reports false.
- [ ] **Step 2: Run** `dotnet test frontend.tests/FaceVault.Tests.csproj --filter BackendStartupCoordinator`; expect compile failure.
- [ ] **Step 3: Implement** coordinator with `SemaphoreSlim`, bounded readiness polling, and injected delegates.
- [ ] **Step 4: Refactor `App`** so launch/restart call the coordinator; only the spawned child is retained as `_backendProcess`.
- [ ] **Step 5: Run frontend tests and Release build.**
- [ ] **Step 6: Commit** `fix: reuse ready backend before spawning`.

### Task 3: Fast, ownership-safe shutdown and runtime proof

**Files:**
- Modify: `frontend/App.xaml.cs`
- Modify: `docs/superpowers/acceptance/facevault-spec-checklist.md`
- Test: `frontend.tests/Services/BackendStartupCoordinatorTests.cs`

- [ ] **Step 1: Write a failing coordinator/lifecycle test** for a bounded shutdown grace duration.
- [ ] **Step 2: Implement** a five-second shutdown deadline; request graceful shutdown only when `_backendProcess` is the child this frontend spawned, then force-kill it after the deadline.
- [ ] **Step 3: Verify** full frontend tests, Release build, backend normal suite, and a runtime two-frontend smoke (one port listener, both clients Ping).
- [ ] **Step 4: Run GitNexus `detect_changes(scope:"staged")`, review expected lifecycle flows, and commit** `fix: make backend lifecycle single-instance safe`.
