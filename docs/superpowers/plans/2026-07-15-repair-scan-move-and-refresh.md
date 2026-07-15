# Repair Scan Move and Refresh Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make Folder Scan recursively discover supported media, ingest each new file, physically move successfully ingested files into the configured output directory, report truthful counters, and refresh dependent UI views when the scan finishes.

**Architecture:** Keep recognition and persistence in `IngestionService`, but return an explicit ingest outcome instead of overloading `Photo | None`. Adapt `FileOrganizer` to the current `Photo(photo_id, file_path)` schema and invoke it from the gRPC scan orchestration only after ingestion commits successfully. Extend the streaming protobuf contract with `ingested` and `skipped`, then publish one frontend data-change notification after a completed scan so cached pages reload on their next activation.

**Tech Stack:** Python 3.10, SQLAlchemy, pytest, gRPC/protobuf, C# 12, .NET 8, WinUI 3, xUnit.

## Global Constraints

- Run GitNexus `impact({direction: "upstream"})` before modifying every function, class, or method named in this plan; stop and warn the user before any HIGH or CRITICAL change.
- Rebuild the stale GitNexus index before implementation with `node .gitnexus/run.cjs analyze` when Node is available.
- Preserve source files when ingestion, destination creation, move, or database update fails.
- Count `moved` only after `shutil.move` succeeds and the new `Photo.file_path` is committed.
- Treat an already indexed path or hash as `skipped`, not `moved` and not `error`.
- Do not move corrupt/unreadable media.
- Keep the existing cancellation behavior: finish the in-flight inference, then start no additional file.
- Avoid schema migration: use the existing `Photo.photo_id` and `Photo.file_path` columns and the existing `EventLog` table.
- Regenerate both Python and C# protobuf outputs from `backend/facevault/service/photomgmt.proto`; never hand-edit generated files.
- Before any commit, run GitNexus `detect_changes({scope: "compare", base_ref: "main"})` and review the affected symbols and execution flows.

---

## File Map

- `backend/facevault/core/ingestion_service.py`: define explicit `IngestResult` / `IngestDisposition` and return a result for every ingest branch.
- `backend/facevault/engine/organizer.py`: provide the current-schema file move transaction and collision handling.
- `backend/facevault/service/grpc_server.py`: orchestrate discovery, ingest, move, truthful counters, error isolation, and final progress.
- `backend/facevault/config.py`: make recursive scanning the default for fresh installations.
- `backend/facevault/service/photomgmt.proto`: add `ingested` and `skipped` progress fields while retaining existing field numbers.
- `backend/tests/test_ingestion_service.py`: verify explicit new/duplicate/corrupt outcomes.
- `backend/tests/test_organizer.py`: verify move, collision, DB update, history, and failure preservation.
- `backend/tests/test_grpc_ingest.py`: cover recursive discovery and end-to-end scan counters/movement.
- `frontend/Services/AppDataChangeNotifier.cs`: expose a small process-local scan-completed notification.
- `frontend/Views/ScanPage.xaml.cs`: display truthful progress and publish the notification.
- `frontend/Views/PersonsPage.xaml.cs`, `frontend/Views/StagingPage.xaml.cs`, `frontend/Views/DashboardPage.xaml.cs`, `frontend/Views/HistoryPage.xaml.cs`: mark data stale on notification and reload when activated.
- `frontend.tests/Services/AppDataChangeNotifierTests.cs`: verify one notification per completed scan.
- `frontend.tests/Services/ScanProgressPresenterTests.cs`: verify new summary semantics.

---

### Task 1: Make ingestion outcomes explicit

**Files:**
- Modify: `backend/facevault/core/ingestion_service.py`
- Test: `backend/tests/test_ingestion_service.py`

**Interfaces:**
- Produces: `IngestDisposition(str, Enum)` with `INGESTED`, `SKIPPED`, and `CORRUPT`.
- Produces: `IngestResult(photo: Optional[Photo], disposition: IngestDisposition, reason: str)`.
- Produces: `IngestionService.ingest_file(file_path: str, batch_id: str | None = None) -> IngestResult`.
- Consumed later by: `PhotoManagementServicer.IngestPhotos` in Task 4.

- [ ] **Step 1: Run upstream impact analysis**

Run GitNexus impact for `IngestionService.ingest_file` and `_ingest_video`, using their exact UIDs from `context()` if names are ambiguous.

Expected: current index reports LOW risk; direct production caller is `PhotoManagementServicer.IngestPhotos`. Stop if the refreshed index reports HIGH or CRITICAL.

- [ ] **Step 2: Write failing tests for all result branches**

Add assertions equivalent to:

```python
from facevault.core.ingestion_service import IngestDisposition, IngestResult

def test_ingest_new_image_returns_ingested_result(ingestion_service, image_path):
    result = ingestion_service.ingest_file(str(image_path))
    assert isinstance(result, IngestResult)
    assert result.disposition is IngestDisposition.INGESTED
    assert result.photo is not None
    assert result.reason == "new_file"

def test_ingest_existing_path_returns_skipped_result(ingestion_service, image_path):
    ingestion_service.ingest_file(str(image_path))
    result = ingestion_service.ingest_file(str(image_path))
    assert result.disposition is IngestDisposition.SKIPPED
    assert result.photo is None
    assert result.reason == "existing_path"

def test_ingest_corrupt_image_returns_corrupt_result(ingestion_service, tmp_path):
    path = tmp_path / "broken.jpg"
    path.write_bytes(b"not-an-image")
    result = ingestion_service.ingest_file(str(path))
    assert result.disposition is IngestDisposition.CORRUPT
    assert result.photo.status == "corrupt"
```

- [ ] **Step 3: Run the focused tests and confirm the old contract fails**

Run: `python -m pytest backend/tests/test_ingestion_service.py -q`

Expected: FAIL because `IngestResult` and `IngestDisposition` do not exist and `ingest_file` currently returns `Photo | None`.

- [ ] **Step 4: Add the result types and convert every return branch**

Add near the imports:

```python
from dataclasses import dataclass
from enum import Enum

class IngestDisposition(str, Enum):
    INGESTED = "ingested"
    SKIPPED = "skipped"
    CORRUPT = "corrupt"

@dataclass(frozen=True)
class IngestResult:
    photo: Optional[Photo]
    disposition: IngestDisposition
    reason: str
```

Return `SKIPPED/existing_path` for the path lookup, `SKIPPED/existing_hash` for a live duplicate hash, `INGESTED/rebound_missing_path` when repairing a missing stored path, `CORRUPT/decoder_failed` for unreadable images/videos, and `INGESTED/new_file` after a normal commit. Apply the same contract to `_ingest_video`.

- [ ] **Step 5: Run ingestion tests**

Run: `python -m pytest backend/tests/test_ingestion_service.py -q`

Expected: PASS.

- [ ] **Step 6: Check change scope and commit**

Run: GitNexus `detect_changes({scope: "compare", base_ref: "main"})`.

Expected: only ingestion tests, `ingest_file`, `_ingest_video`, and their known gRPC ingest processes are affected.

```bash
git add backend/facevault/core/ingestion_service.py backend/tests/test_ingestion_service.py
git commit -m "refactor: make scan ingestion outcomes explicit"
```

---

### Task 2: Adapt FileOrganizer to the current Photo schema

**Files:**
- Modify: `backend/facevault/engine/organizer.py`
- Create: `backend/tests/test_organizer.py`

**Interfaces:**
- Consumes: current `Photo.photo_id` and `Photo.file_path` fields.
- Produces: `MoveResult(moved: bool, source: Path, destination: Optional[Path], error: Optional[str])`.
- Produces: `FileOrganizer.move_ingested_photo(session: Session, photo: Photo, destination_dir: Path, batch_id: str | None = None) -> MoveResult`.

- [ ] **Step 1: Run upstream impact analysis**

Run impact for `FileOrganizer`, `move_file`, and `record_move`.

Expected: LOW risk; `record_move` is the only indexed caller of `move_file`, and neither participates in the active scan flow.

- [ ] **Step 2: Write failing organizer tests**

Create tests that use the real test database and temporary filesystem:

```python
def test_move_ingested_photo_updates_file_path_and_logs_event(session, photo, tmp_path):
    destination_dir = tmp_path / "organized"
    result = FileOrganizer(tmp_path).move_ingested_photo(session, photo, destination_dir, "batch-1")
    session.commit()
    assert result.moved is True
    assert not result.source.exists()
    assert result.destination.is_file()
    assert photo.file_path == str(result.destination)
    assert session.query(EventLog).filter_by(event_type="photo_moved", target_id=photo.photo_id).one()

def test_move_ingested_photo_resolves_name_collision(session, two_photos_named_same, tmp_path):
    first, second = two_photos_named_same
    organizer = FileOrganizer(tmp_path)
    first_result = organizer.move_ingested_photo(session, first, tmp_path / "organized")
    second_result = organizer.move_ingested_photo(session, second, tmp_path / "organized")
    assert first_result.destination.name == "photo.jpg"
    assert second_result.destination.name == "photo_1.jpg"

def test_move_failure_preserves_source_and_database_path(session, photo, tmp_path, monkeypatch):
    monkeypatch.setattr("shutil.move", lambda *_: (_ for _ in ()).throw(OSError("denied")))
    original = photo.file_path
    result = FileOrganizer(tmp_path).move_ingested_photo(session, photo, tmp_path / "organized")
    assert result.moved is False
    assert Path(original).is_file()
    assert photo.file_path == original
    assert result.error == "denied"
```

- [ ] **Step 3: Run tests to verify the schema mismatch**

Run: `python -m pytest backend/tests/test_organizer.py -q`

Expected: FAIL because `MoveResult` and `move_ingested_photo` do not exist; existing `record_move` references obsolete attributes.

- [ ] **Step 4: Implement the current-schema move operation**

Add:

```python
@dataclass(frozen=True)
class MoveResult:
    moved: bool
    source: Path
    destination: Optional[Path]
    error: Optional[str] = None
```

Implement `move_ingested_photo` so it computes a collision-free destination, calls `move_file`, updates only `photo.file_path`, and adds an `EventLog` with `event_type="photo_moved"`, `target_type="photo"`, `target_id=photo.photo_id`, the old/new paths in JSON, and the supplied `batch_id`. Do not call `session.commit()` inside the organizer; the scan orchestrator owns the transaction boundary.

- [ ] **Step 5: Remove or rewrite obsolete schema references**

Replace `photo.current_path`, `photo.original_path`, `photo.id`, and `OperationHistory` usage in the scan-facing path. Keep `undo_operation` outside this task unless a live caller is found; dead legacy code must not be connected to Scan.

- [ ] **Step 6: Run organizer tests and commit**

Run: `python -m pytest backend/tests/test_organizer.py -q`

Expected: PASS, including collision and failure-preservation cases.

Run GitNexus `detect_changes({scope: "compare", base_ref: "main"})`, then:

```bash
git add backend/facevault/engine/organizer.py backend/tests/test_organizer.py
git commit -m "feat: move ingested photos with current schema"
```

---

### Task 3: Extend the progress contract with truthful counters

**Files:**
- Modify: `backend/facevault/service/photomgmt.proto`
- Regenerate: `backend/facevault/service/photomgmt_pb2.py`
- Regenerate: `backend/facevault/service/photomgmt_pb2_grpc.py`
- Regenerate: `frontend/Protos/Photomgmt.cs`
- Regenerate: `frontend/Protos/PhotomgmtGrpc.cs`
- Test: `backend/tests/test_grpc_ingest.py`

**Interfaces:**
- Produces: `ProgressUpdate.ingested` field number 8.
- Produces: `ProgressUpdate.skipped` field number 9.
- Retains: `moved` field number 3 for wire compatibility.

- [ ] **Step 1: Add contract-level failing assertions**

Add:

```python
def test_progress_update_exposes_ingested_and_skipped():
    update = photomgmt_pb2.ProgressUpdate(ingested=2, skipped=3)
    assert update.ingested == 2
    assert update.skipped == 3
```

- [ ] **Step 2: Run the contract test**

Run: `python -m pytest backend/tests/test_grpc_ingest.py::test_progress_update_exposes_ingested_and_skipped -q`

Expected: FAIL because the fields are unknown.

- [ ] **Step 3: Add fields without renumbering existing fields**

Change only the tail of `ProgressUpdate`:

```proto
message ProgressUpdate {
  int32 total = 1;
  int32 processed = 2;
  int32 moved = 3;
  int32 errors = 4;
  string current_file = 5;
  bool finished = 6;
  string status_message = 7;
  int32 ingested = 8;
  int32 skipped = 9;
}
```

- [ ] **Step 4: Regenerate protobuf outputs using the repository's established generation command**

First locate the checked-in generation command with:

`Get-ChildItem -Recurse -File README*,*.ps1,*.md | Select-String "grpc_tools|protoc"`

Run that exact repository command. If none exists, use:

```powershell
python -m grpc_tools.protoc -I backend/facevault/service --python_out=backend/facevault/service --grpc_python_out=backend/facevault/service backend/facevault/service/photomgmt.proto
dotnet tool run grpc_csharp_plugin --proto_path=backend/facevault/service --csharp_out=frontend/Protos --grpc_out=frontend/Protos backend/facevault/service/photomgmt.proto
```

Expected: generated Python and C# types contain `Ingested`/`Skipped`; no existing field numbers change.

- [ ] **Step 5: Run contract tests and commit**

Run: `python -m pytest backend/tests/test_grpc_ingest.py::test_progress_update_exposes_ingested_and_skipped -q`

Expected: PASS.

Run GitNexus `detect_changes({scope: "compare", base_ref: "main"})`, then commit the proto and generated outputs together:

```bash
git add backend/facevault/service/photomgmt.proto backend/facevault/service/photomgmt_pb2.py backend/facevault/service/photomgmt_pb2_grpc.py frontend/Protos/Photomgmt.cs frontend/Protos/PhotomgmtGrpc.cs backend/tests/test_grpc_ingest.py
git commit -m "feat: report ingested and skipped scan counts"
```

---

### Task 4: Orchestrate ingest, move, and failure recovery in IngestPhotos

**Files:**
- Modify: `backend/facevault/service/grpc_server.py`
- Test: `backend/tests/test_grpc_ingest.py`

**Interfaces:**
- Consumes: `IngestResult` from Task 1.
- Consumes: `FileOrganizer.move_ingested_photo(...)` from Task 2.
- Produces: progress where `processed == ingested + skipped + errors`, and `moved <= ingested`.

- [ ] **Step 1: Run exact impact analysis**

Run impact with the UID for `PhotoManagementServicer.IngestPhotos` and for helper `_iter_scan_files`.

Expected: LOW risk in the current graph. Stop on refreshed HIGH/CRITICAL results.

- [ ] **Step 2: Write failing end-to-end scan tests**

Add tests which configure `output_dir` to `tmp_path / "output"` and assert:

```python
def test_scan_ingests_and_moves_new_image(grpc_client, configured_output, image_path):
    updates = list(grpc_client.IngestPhotos(photomgmt_pb2.IngestRequest(paths=[str(image_path)])))
    final = updates[-1]
    destination = configured_output / image_path.name
    assert final.finished is True
    assert (final.processed, final.ingested, final.moved, final.skipped, final.errors) == (1, 1, 1, 0, 0)
    assert destination.is_file()
    assert not image_path.exists()

def test_rescan_reports_existing_hash_as_skipped(grpc_client, configured_output, copied_duplicate):
    final = list(grpc_client.IngestPhotos(photomgmt_pb2.IngestRequest(paths=[str(copied_duplicate)])))[-1]
    assert (final.processed, final.ingested, final.moved, final.skipped, final.errors) == (1, 0, 0, 1, 0)
    assert copied_duplicate.is_file()

def test_move_failure_keeps_ingested_source_and_reports_error(grpc_client, image_path, monkeypatch):
    monkeypatch.setattr("facevault.engine.organizer.shutil.move", failing_move)
    final = list(grpc_client.IngestPhotos(photomgmt_pb2.IngestRequest(paths=[str(image_path)])))[-1]
    assert final.processed == 1
    assert final.ingested == 1
    assert final.moved == 0
    assert final.errors == 1
    assert image_path.is_file()
```

- [ ] **Step 3: Run tests and confirm current false-moved behavior**

Run: `python -m pytest backend/tests/test_grpc_ingest.py -q`

Expected: FAIL because `moved` currently means active DB insert and no filesystem move occurs.

- [ ] **Step 4: Implement the orchestration with one batch ID per scan**

Create `batch_id = uuid.uuid4().hex`, instantiate `FileOrganizer(output_dir)`, and branch on `result.disposition`. For `INGESTED`, increment `ingested`; if the photo is active, call `move_ingested_photo`, commit on success, increment `moved`, and rollback plus increment `errors` on failure. Increment `skipped` for `SKIPPED`; increment `errors` for `CORRUPT` and exceptions. Increment `processed` exactly once in `finally` for every discovered file attempted.

- [ ] **Step 5: Emit a distinct terminal update**

After the loop, emit a final update with `finished=True` and:

```python
status_message = (
    f"Scan completed: {ingested} ingested, {moved} moved, "
    f"{skipped} skipped, {errors} errors."
)
```

Do not rely on the last per-file update to represent terminal status.

- [ ] **Step 6: Run backend scan and ingestion suites**

Run:

```powershell
python -m pytest backend/tests/test_grpc_ingest.py backend/tests/test_ingestion_service.py backend/tests/test_organizer.py -q
```

Expected: PASS; no source file disappears on error; counters obey their invariants.

- [ ] **Step 7: Review scope and commit**

Run GitNexus `detect_changes({scope: "compare", base_ref: "main"})` and inspect every affected IngestPhotos execution flow.

```bash
git add backend/facevault/service/grpc_server.py backend/tests/test_grpc_ingest.py
git commit -m "fix: move files after successful folder scan"
```

---

### Task 5: Make recursive scanning the fresh-install default

**Files:**
- Modify: `backend/facevault/config.py`
- Modify: `backend/tests/test_grpc_ingest.py`
- Test: `backend/tests/test_config.py`

**Interfaces:**
- Produces: default `scan_depth == "all"` for a database without an explicit setting.
- Preserves: user-configured `"0"`, positive integer strings, and `"all"`.

- [ ] **Step 1: Run impact analysis for `Config.scan_depth` and `_parse_scan_depth`**

Expected: callers include gRPC scan discovery and settings; review both before editing.

- [ ] **Step 2: Write failing default and recursive-discovery tests**

```python
def test_scan_depth_defaults_to_all(empty_config):
    assert empty_config.scan_depth == "all"

def test_default_scan_discovers_nested_media(grpc_client, nested_image):
    updates = list(grpc_client.IngestPhotos(photomgmt_pb2.IngestRequest(paths=[str(nested_image.parents[1])])))
    assert updates[-1].processed == 1
```

- [ ] **Step 3: Run tests and verify the default-zero failure**

Run: `python -m pytest backend/tests/test_config.py backend/tests/test_grpc_ingest.py -q`

Expected: nested-default test FAIL because `DEFAULTS["scan_depth"]` is currently `"0"`.

- [ ] **Step 4: Change only the fresh default**

Set `DEFAULTS["scan_depth"] = "all"` and change the property fallback to `self.get("scan_depth", "all") or "all"`. Do not rewrite an existing stored value.

- [ ] **Step 5: Run tests and commit**

Run: `python -m pytest backend/tests/test_config.py backend/tests/test_grpc_ingest.py -q`

Expected: PASS, including explicit-depth tests already present.

Run `detect_changes`, then:

```bash
git add backend/facevault/config.py backend/tests/test_config.py backend/tests/test_grpc_ingest.py
git commit -m "fix: scan nested folders by default"
```

---

### Task 6: Display truthful scan progress in WinUI

**Files:**
- Modify: `frontend/Views/ScanPage.xaml.cs`
- Modify: `frontend/Services/ScanProgressPresenter.cs`
- Test: `frontend.tests/Services/ScanProgressPresenterTests.cs`

**Interfaces:**
- Consumes: generated `ProgressUpdate.Ingested`, `.Moved`, `.Skipped`, and `.Errors`.
- Produces: `ScanProgressPresenter.FormatSummary(ProgressUpdate update) -> string`.

- [ ] **Step 1: Run impact analysis for `StartScanButton_Click`, `AppendLog`, and `ScanProgressPresenter`**

Expected: frontend-only callers; stop if refreshed graph reports elevated risk.

- [ ] **Step 2: Write a failing summary-format test**

```csharp
[Fact]
public void FormatSummary_ShowsTruthfulScanCounters()
{
    var update = new ProgressUpdate { Processed = 8, Ingested = 4, Moved = 3, Skipped = 2, Errors = 2 };
    Assert.Equal("Processed: 8 | Ingested: 4 | Moved: 3 | Skipped: 2 | Errors: 2",
        ScanProgressPresenter.FormatSummary(update));
}
```

- [ ] **Step 3: Run the frontend test**

Run: `dotnet test frontend.tests/FaceVault.Tests.csproj --filter FormatSummary_ShowsTruthfulScanCounters`

Expected: FAIL because `FormatSummary` does not exist.

- [ ] **Step 4: Implement and use the formatter**

Add the static formatter to `ScanProgressPresenter` and replace the interpolated `SummaryText.Text` assignment in `ScanPage` with `ScanProgressPresenter.FormatSummary(update)`. Set `StatusLabel` to `Completed with errors` when the terminal update has `Errors > 0`; otherwise set it to `Completed`.

- [ ] **Step 5: Run frontend tests and commit**

Run: `dotnet test frontend.tests/FaceVault.Tests.csproj --filter ScanProgressPresenterTests`

Expected: PASS.

Run `detect_changes`, then:

```bash
git add frontend/Views/ScanPage.xaml.cs frontend/Services/ScanProgressPresenter.cs frontend.tests/Services/ScanProgressPresenterTests.cs
git commit -m "fix: show truthful folder scan results"
```

---

### Task 7: Refresh dependent UI data after a completed scan

**Files:**
- Create: `frontend/Services/AppDataChangeNotifier.cs`
- Modify: `frontend/Views/ScanPage.xaml.cs`
- Modify: `frontend/Views/PersonsPage.xaml.cs`
- Modify: `frontend/Views/StagingPage.xaml.cs`
- Modify: `frontend/Views/DashboardPage.xaml.cs`
- Modify: `frontend/Views/HistoryPage.xaml.cs`
- Create: `frontend.tests/Services/AppDataChangeNotifierTests.cs`

**Interfaces:**
- Produces: `AppDataChangeNotifier.ScanCompleted` event.
- Produces: `AppDataChangeNotifier.PublishScanCompleted()`.
- Consumers: the four data-backed pages mark themselves stale and reload through their existing load method when navigated/activated.

- [ ] **Step 1: Run impact analysis for each page load method before editing it**

Use `context()` to identify exact methods (`LoadPersons`, staging load, dashboard load, and history load), then run upstream impact for each exact UID.

- [ ] **Step 2: Write a failing notifier test**

```csharp
[Fact]
public void PublishScanCompleted_RaisesExactlyOneEvent()
{
    var count = 0;
    EventHandler handler = (_, _) => count++;
    AppDataChangeNotifier.ScanCompleted += handler;
    try
    {
        AppDataChangeNotifier.PublishScanCompleted();
        Assert.Equal(1, count);
    }
    finally
    {
        AppDataChangeNotifier.ScanCompleted -= handler;
    }
}
```

- [ ] **Step 3: Run the notifier test**

Run: `dotnet test frontend.tests/FaceVault.Tests.csproj --filter AppDataChangeNotifierTests`

Expected: FAIL because the notifier does not exist.

- [ ] **Step 4: Implement the notifier**

```csharp
namespace FaceVault.Services;

public static class AppDataChangeNotifier
{
    public static event EventHandler? ScanCompleted;
    public static void PublishScanCompleted() => ScanCompleted?.Invoke(null, EventArgs.Empty);
}
```

- [ ] **Step 5: Publish only after a non-cancelled terminal update**

In `ScanPage`, track the final `ProgressUpdate`. After the stream ends, call `PublishScanCompleted()` only when `finalUpdate?.Finished == true` and its status does not start with `Scan cancelled`.

- [ ] **Step 6: Subscribe pages without leaking page instances**

Subscribe in each page's `Loaded` handler and unsubscribe in `Unloaded`. The event handler sets `_dataStale = true`; the next `Loaded`/navigation activation invokes the page's existing async reload method and resets `_dataStale = false`. If a page is visible when the event fires, dispatch the reload immediately on its `DispatcherQueue`.

- [ ] **Step 7: Run frontend tests and build**

Run:

```powershell
dotnet test frontend.tests/FaceVault.Tests.csproj
dotnet build frontend/FaceVault.csproj -c Release -p:Platform=x64
```

Expected: all tests PASS and Release build succeeds without event-nullability or generated-protobuf errors.

- [ ] **Step 8: Review scope and commit**

Run `detect_changes({scope: "compare", base_ref: "main"})` and confirm only scan completion and the four data refresh paths are affected.

```bash
git add frontend/Services/AppDataChangeNotifier.cs frontend/Views/ScanPage.xaml.cs frontend/Views/PersonsPage.xaml.cs frontend/Views/StagingPage.xaml.cs frontend/Views/DashboardPage.xaml.cs frontend/Views/HistoryPage.xaml.cs frontend.tests/Services/AppDataChangeNotifierTests.cs
git commit -m "feat: refresh application data after scan"
```

---

### Task 8: Full regression and manual acceptance verification

**Files:**
- Modify only if a verification failure identifies a root cause in files already covered by Tasks 1-7.

**Interfaces:**
- Verifies the complete `ScanPage -> IngestPhotos -> ingest_file -> move_ingested_photo -> UI refresh` flow.

- [ ] **Step 1: Run all backend tests**

Run: `python -m pytest backend/tests -q`

Expected: PASS with zero failures.

- [ ] **Step 2: Run all frontend tests and Release build**

Run:

```powershell
dotnet test frontend.tests/FaceVault.Tests.csproj
dotnet build frontend/FaceVault.csproj -c Release -p:Platform=x64
```

Expected: PASS and build success.

- [ ] **Step 3: Perform manual scan acceptance with isolated folders**

Create an input tree containing: one direct JPEG, one nested JPEG, one duplicate copy, one corrupt JPEG, and two files with the same basename in different directories. Configure an empty temporary `output_dir`, start the application, select the input root, and scan once.

Expected:

- Both direct and nested supported files are discovered.
- New valid files appear under `output_dir` and disappear from input.
- Same-name files receive deterministic `_1` collision suffixes.
- Duplicate and corrupt sources remain in input.
- UI counters distinguish ingested, moved, skipped, and errors.
- Persons, Staging, Dashboard, and History refresh without restarting the application.

- [ ] **Step 4: Rescan the remaining input**

Expected: no already indexed item is reported as moved; duplicates are skipped; corrupt items are errors; no extra database rows are created.

- [ ] **Step 5: Verify cancellation**

Start a scan with several valid files, cancel during processing, and wait for the current inference to return.

Expected: status is `Cancelled`; no subsequent file starts; every already moved file has a matching DB path and `photo_moved` event.

- [ ] **Step 6: Run final GitNexus regression review**

Run:

```text
detect_changes({scope: "compare", base_ref: "main"})
```

Expected: affected flows are limited to scan discovery, ingestion, file organization, progress presentation, and UI data refresh. Investigate any unrelated process before proceeding.

- [ ] **Step 7: Commit verification-only adjustments if any**

If no files changed, do not create an empty commit. If an in-scope correction was required, rerun the failing test plus the full suites, run `detect_changes`, then commit only that correction with a message describing the verified behavior.

---

## Self-Review Record

- Spec coverage: file movement, truthful counters, duplicate handling, recursive default, failure preservation, UI refresh, cancellation, generated contracts, and full verification each map to an explicit task.
- Placeholder scan: no TBD/TODO/follow-up placeholders remain; each implementation task contains concrete interfaces, tests, commands, and expected results.
- Type consistency: `IngestResult`, `IngestDisposition`, `MoveResult`, protobuf `ingested/skipped`, and `AppDataChangeNotifier` names are consistent across producers and consumers.
- Scope: one integrated Scan contract; no unrelated clustering, recognition threshold, staging-resolution, or watcher-service refactor is included.
