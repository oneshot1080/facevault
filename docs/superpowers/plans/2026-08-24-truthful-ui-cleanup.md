# FaceVault Truthful UI and Dead-Code Cleanup Implementation Plan

> [!NOTE]
> **SUPERSEDED (Transport portions only):** The gRPC/protobuf transport references and Task 6 (build-owned protobuf generation) have been superseded by `docs/superpowers/plans/2026-09-04-local-http-transport.md`, which completely eliminated gRPC and protobuf in favor of JSON-over-HTTP. The nontransport cleanup and truthful UI tasks remain valid.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Remove unsupported behavior and ensure every dashboard, analytics, GPU, CLI, and build surface reports only real functionality.

**Architecture:** Correct data at its backend source, delete fake RPC contracts rather than decorating them, and let pages call the existing `IGrpcService` directly. Make protobuf generation build-owned so checked-in generated sources cannot be compiled twice.

**Tech Stack:** Python/gRPC/protobuf, WinUI 3/.NET 8, Click, pytest, xUnit.

**Spec:** `docs/superpowers/specs/2026-08-24-codebase-remediation-design.md`

## Global Constraints

- Do not invent analytics or hardware status when measurements are unavailable.
- Delete the Windows Service/watcher instead of repairing it.
- Keep `IGrpcService` as the single frontend test seam; add no replacement bus or DI container.
- Generated protobuf code has one build owner and is not checked in.
- Run upstream impact before production edits and `detect_changes()` before commits.

---

### Task 1: Correct dashboard movement events

**Files:**
- Modify: `backend/facevault/core/event_types.py`
- Modify: `backend/facevault/service/grpc_server.py:396-439`
- Test: `backend/tests/test_grpc_spec.py`

**Interfaces:**
- `DashboardData.moved_today` counts canonical move/organization audit events from the current UTC date.
- It does not count person creation, face deletion, or exemplar replacement.

- [ ] **Step 1: Run impact**

Run upstream impact for `PhotoManagementServicer.GetDashboard`. Current risk is LOW with one direct RPC consumer.

- [ ] **Step 2: Add a failing event-filter test**

```python
def test_dashboard_moved_today_counts_only_media_placement(grpc_client, session):
    for name in [
        "photo_canonical_moved", "person_copy_created",
        "photo_placed_unknown", "photo_placed_no_face",
        "person_created", "face_deleted", "exemplar_replaced",
    ]:
        session.add(EventLog(
            event_type=name,
            actor="system",
            target_type="photo",
            target_id=1,
            before_state="{}",
            after_state="{}",
            trigger_reason="{}",
            ts=datetime.utcnow(),
        ))
    session.commit()
    response = grpc_client.GetDashboard(photomgmt_pb2.Empty())
    assert response.moved_today == 4
```

- [ ] **Step 3: Run the focused test**

Run `pytest tests/test_grpc_spec.py -k moved_today -q --basetemp D:\tmp\pytest-facevault-dashboard`. Expected: FAIL because unrelated recognition/person events are counted.

- [ ] **Step 4: Filter the canonical placement events**

Add the four exact placement event names above to `EVENT_TYPES`. Replace the
current dashboard filter with those four constants. Keep the UTC date
predicate. Do not infer movement from filenames or current folder paths.

- [ ] **Step 5: Verify and commit**

Run `pytest tests/test_grpc_spec.py tests/test_event_log_contract.py -q --basetemp D:\tmp\pytest-facevault-dashboard`, then `detect_changes(scope:"all")`. Commit with `git commit -m "fix: report real media movements"`.

### Task 2: Remove fake, no-op, and unused destructive RPCs

**Files:**
- Modify: `backend/facevault/service/photomgmt.proto:44,52-53,230-253`
- Modify: `backend/facevault/service/grpc_server.py:1087-1097,1621-1640`
- Regenerate: `backend/facevault/service/photomgmt_pb2.py`
- Regenerate: `backend/facevault/service/photomgmt_pb2_grpc.py`
- Modify: `frontend/Services/IGrpcService.cs:29,42-43`
- Modify: `frontend/Services/GrpcService.cs:192-194,293-301`
- Modify: `frontend/Views/DataPage.xaml.cs:88-104`
- Modify: `frontend/Views/DataPage.xaml`
- Test: `backend/tests/test_grpc_spec.py`
- Test: `frontend.tests/Services/GrpcServiceTests.cs`

**Interfaces:**
- Removes `ResetDatabase`, `Launch3DSphereVisualizer`, and `GetEerThresholds` from the protobuf service.
- DataPage displays `Not measured` for EER/FAR/FRR without making an RPC.

- [ ] **Step 1: Run impact**

Run upstream impact for `ResetDatabase`, `Launch3DSphereVisualizer`,
`GetEerThresholds`, `IGrpcService.GetEerThresholdsAsync`, and
`GrpcService.GetEerThresholdsAsync`. Text search must confirm ResetDatabase has
no frontend caller before deletion. Use protobuf consumer search because
generated symbols may not be fully indexed.

- [ ] **Step 2: Add failing contract tests**

```python
def test_rpc_surface_has_no_fake_analytics_or_visualizer():
    methods = photomgmt_pb2.DESCRIPTOR.services_by_name["PhotoManagement"].methods_by_name
    assert "ResetDatabase" not in methods
    assert "Launch3DSphereVisualizer" not in methods
    assert "GetEerThresholds" not in methods
```

In the frontend test, assert `IGrpcService` exposes neither method and DataPage source contains `Not measured` but not `GetEerThresholdsAsync`.

- [ ] **Step 3: Run focused tests**

Run the backend descriptor test and `dotnet test ... --filter "FullyQualifiedName~GrpcServiceTests"`. Expected: FAIL.

- [ ] **Step 4: Delete the false contract and regenerate**

Remove all three RPC declarations and server handlers, the unused
`EerThresholdsResponse` message, and the matching client/interface methods.
Regenerate Python and C# sources from `photomgmt.proto`; do not hand-edit
generated files. Set the three DataPage values to `Not measured` during page
load and remove the backend analytics call.

- [ ] **Step 5: Verify protobuf and UI contracts**

Run `pytest tests/test_grpc_spec.py -q`, full frontend tests, and the Release build. Expected: no reference to the removed RPCs outside historical docs.

- [ ] **Step 6: Review and commit**

Run `detect_changes(scope:"all")`; expected scope is protobuf, generated clients, DataPage, and tests. Commit with `git commit -m "fix: remove fabricated analytics surfaces"`.

### Task 3: Report the actual benchmark backend and device

**Files:**
- Modify: `backend/facevault/service/grpc_server.py:1553-1619`
- Modify: `frontend/Views/GpuTestPage.xaml.cs:33-68`
- Test: `backend/tests/test_grpc_spec.py`
- Create: `frontend.tests/Services/GpuPageContractTests.cs`
- Modify: `frontend.tests/FaceVault.Tests.csproj`

**Interfaces:**
- `GpuBenchmarkResponse.backend_used` is the active backend returned by FaceEngine.
- `device_name` is `Unknown GPU` when Windows device discovery returns no name.
- UI repeats `backend_used`; it never prints fixed DirectML or capacity claims.

- [ ] **Step 1: Run impact**

Run upstream impact for `RunGpuBenchmark`. Current risk is LOW with one direct RPC consumer.

- [ ] **Step 2: Add failing backend and source-contract tests**

Mock an engine with `_active_backend="cpu"` and empty device discovery, then assert the response is `cpu`/`Unknown GPU`. Add a frontend source test asserting `GpuTestPage.xaml.cs` contains `benchmark.BackendUsed` and contains neither `DirectML (Direct3D 12)` nor `100% capacity`.

- [ ] **Step 3: Run focused tests**

Run the backend GPU test and `dotnet test ... --filter FullyQualifiedName~GpuPageContractTests`. Expected: FAIL because the backend fabricates an Intel Arc fallback and the UI hard-codes DirectML/capacity.

- [ ] **Step 4: Remove assumptions**

Invoke PowerShell without `shell=True` using a string argument list. Select the first nonempty reported device name or `Unknown GPU`. Format the UI result with the returned `DeviceName`, `BackendUsed`, and measured iterations per second only. Remove the artificial one-second delay and Arc-specific wording.

- [ ] **Step 5: Verify and commit**

Run focused tests, full frontend tests, and `detect_changes(scope:"all")`. Commit with `git commit -m "fix: show measured gpu benchmark results"`.

### Task 4: Delete Windows Service, watcher, and legacy organizer history

**Files:**
- Delete: `backend/facevault/service/windows_service.py`
- Delete: `backend/facevault/service/watcher.py`
- Modify: `backend/facevault/main.py:78-116`
- Modify: `backend/facevault/engine/organizer.py:16-19,362-458`
- Create: `backend/tests/test_cli_surface.py`
- Modify: `backend/tests/test_organizer.py`

**Interfaces:**
- CLI keeps only supported desktop/backend commands.
- `FileOrganizer` has no `OperationHistory` import, `undo_operation`, or cleanup API; UndoService is the only undo implementation.

- [ ] **Step 1: Run impact**

Run upstream impact for `cli`, `service`, `install_service`, `start_service`, `stop_service`, `remove_service`, `FileOrganizer.undo_operation`, and the legacy cleanup method. Verify text search finds no production caller of the organizer legacy methods.

- [ ] **Step 2: Add the failing CLI surface test**

```python
def test_cli_does_not_advertise_removed_service_commands(cli_runner):
    result = cli_runner.invoke(cli, ["--help"])
    assert result.exit_code == 0
    for command in ("service", "install-service", "start-service", "stop-service", "remove-service"):
        assert command not in result.output
```

- [ ] **Step 3: Run focused tests**

Run `pytest tests/test_cli_surface.py tests/test_organizer.py -q --basetemp D:\tmp\pytest-facevault-cli`. Expected: FAIL because the commands remain registered.

- [ ] **Step 4: Delete the unsupported paths**

Delete the two service modules and five Click commands. Remove the optional `OperationHistory` import and the complete legacy undo/cleanup tail from organizer. Remove only tests that exclusively assert deleted behavior; retain current journal-backed organizer tests.

- [ ] **Step 5: Verify imports and CLI**

Run `rg -n "windows_service|FolderWatcher|OperationHistory|undo_operation" backend` and expect no production matches. Run `python -m compileall -q facevault` and the focused tests.

- [ ] **Step 6: Review and commit**

Run `detect_changes(scope:"all")`; expected deletions are isolated from current ingestion because the watcher has no valid flow. Commit with `git commit -m "refactor: remove unsupported watcher service"`.

### Task 5: Remove pass-through MediatR and trivial policies

**Files:**
- Delete: `frontend/Services/UserActionCommands.cs`
- Delete: `frontend/Services/BackendLifecyclePolicy.cs`
- Delete: `frontend/Services/ScanPageDispatchPolicy.cs`
- Delete: `frontend/Services/ScanSessionRegistration.cs`
- Delete: `frontend/Services/StagingFilterPolicy.cs`
- Modify: `frontend/App.xaml.cs`
- Modify: `frontend/Views/PersonsPage.xaml.cs`
- Modify: `frontend/Views/SettingsPage.xaml.cs`
- Modify: `frontend/Views/StagingPage.xaml.cs`
- Modify: `frontend/Views/ScanPage.xaml.cs`
- Modify: `frontend/FaceVault.csproj`
- Modify: `frontend.tests/FaceVault.Tests.csproj`
- Modify: `frontend.tests/Services/BackendStartupCoordinatorTests.cs` to remove only its lifecycle-constant test
- Delete: `frontend.tests/Services/ScanPageDispatchPolicyTests.cs`
- Delete: `frontend.tests/Services/ScanSessionRegistrationTests.cs`
- Modify: `frontend.tests/Services/GrpcServiceTests.cs`
- Modify: `frontend.tests/Services/ScanSessionCoordinatorTests.cs:440`

**Interfaces:**
- Pages call existing `IGrpcService` methods directly.
- App constructs `new ScanSessionCoordinator(App.GrpcService, AppDataChangeNotifier.PublishScanCompleted)`.
- Shutdown grace is `TimeSpan.FromSeconds(5)` inline at its sole caller.
- ScanPage uses `if (!DispatcherQueue.HasThreadAccess)` directly.

- [ ] **Step 1: Run impact**

Run upstream impact for `UserActionCommandBus`, `ScanSessionRegistration.Create`, `ScanPageDispatchPolicy.ShouldEnqueue`, and `BackendLifecyclePolicy.ShutdownGracePeriod`. Confirm `StagingFilterPolicy` has no caller.

- [ ] **Step 2: Replace bus tests with direct-service tests**

Delete MediatR-specific assertions. Retain NSubstitute contract tests for `IGrpcService`. Add source-contract assertions that PersonsPage calls `RenamePersonAsync`, `DeletePersonAsync`, `PreviewCompositeActionAsync`, and `ApplyCompositeActionAsync` directly.

- [ ] **Step 3: Change callers before deleting helpers**

Replace each `_commandBus` call with the corresponding `_grpcService` method and preserve existing arguments. Inline the three one-line policies exactly as listed in Interfaces. Run frontend tests; expected behavior remains green before file deletion.

- [ ] **Step 4: Delete helpers and dependencies**

Delete the five service files and obsolete tests/compile links. Remove `MediatR` and `Microsoft.Extensions.DependencyInjection` package references from frontend and frontend.tests if no remaining code imports them. Do not add another command bus or DI package.

Delete the unreachable `yield break` after the unconditional exception in
`ScanSessionCoordinatorTests.Throwing`; the iterator remains valid because it
already contains `await Task.Yield()` before the throw.

- [ ] **Step 5: Verify no abstraction remains**

Run:

```powershell
rg -n "MediatR|UserActionCommandBus|BackendLifecyclePolicy|ScanPageDispatchPolicy|ScanSessionRegistration|StagingFilterPolicy" frontend frontend.tests
dotnet test frontend.tests/FaceVault.Tests.csproj --no-restore
```

Expected: no code matches and all tests pass.

- [ ] **Step 6: Review and commit**

Run `detect_changes(scope:"all")`; expected scope is only the same UI mutation, scan dispatch, and lifecycle flows with fewer intermediate symbols. Commit with `git commit -m "refactor: call grpc services directly"`.

### Task 6: Make protobuf generation build-owned

**Files:**
- Modify: `frontend/FaceVault.csproj`
- Modify: `frontend.tests/FaceVault.Tests.csproj`
- Delete: `frontend/Protos/Photomgmt.cs`
- Delete: `frontend/Protos/PhotomgmtGrpc.cs`

**Interfaces:**
- Both projects generate client-only protobuf sources into their own `$(IntermediateOutputPath)Protos` directory.
- No generated C# protobuf file is tracked or auto-included from `frontend/Protos`.

- [ ] **Step 1: Run impact**

Run upstream impact/text search for `Photomgmt.cs`, `PhotomgmtGrpc.cs`, and the `<Protobuf>` item. Generated files have broad consumer impact; treat the Release build and all frontend tests as the required blast-radius check.

- [ ] **Step 2: Capture the warning before the change**

Run `dotnet build frontend/FaceVault.csproj -c Release -r win-x64 -p:Platform=x64 --no-restore --verbosity minimal`. Record the duplicate `Photomgmt.cs` and `PhotomgmtGrpc.cs` warnings.

- [ ] **Step 3: Generate only under obj**

Change the frontend `<Protobuf>` item to `OutputDir="$(IntermediateOutputPath)Protos" GrpcOutputDir="$(IntermediateOutputPath)Protos"`. Add the same client-only `<Protobuf>` item to frontend.tests and remove its two linked generated-source `<Compile>` items. Delete the checked-in generated C# files; retain the `.proto` source link and `Grpc.Tools` as `PrivateAssets="All"`.

- [ ] **Step 4: Clean and verify from scratch**

Run `dotnet clean` for both projects, then frontend tests and the Release build. Expected: generated clients exist only under each `obj` tree, all tests pass, and duplicate-source warnings are absent.

- [ ] **Step 5: Review and commit**

Run `detect_changes(scope:"all")` and `git diff --check`. Commit with `git commit -m "build: generate protobuf clients once"`.

## Plan Self-Review

- Dashboard, analytics, and GPU UI use real data or explicitly say unavailable.
- Unsupported service/watcher and no-op RPC paths are deleted.
- Existing `IGrpcService` remains the only UI mutation seam.
- MediatR, trivial wrappers, and duplicate generated files are removed without replacement abstractions.
- Protobuf regeneration remains deterministic and client-only.
