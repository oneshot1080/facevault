# Repair & Rescan Staging Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Repair stale photo paths from the watched source folders before staging review, and expose that repair as a Staging Area action.

**Architecture:** The ingestion service keeps its hash-based deduplication, but rebinds an existing `Photo.file_path` when that stored file no longer exists and the matching incoming source file does. The Staging page calls the existing `IngestPhotos` gRPC stream for configured watched folders, then reloads unresolved staging items.

**Tech Stack:** Python 3.10, SQLAlchemy, gRPC, WinUI 3/.NET 8, xUnit, pytest.

## Global Constraints

- Scan only watched folders; backend exclusion rules remain authoritative.
- Never scan the configured output folder from the Staging action.
- A duplicate hash must not create another `Photo` record, `Face`, or staging item.
- Only replace a stored path when it is unavailable and the incoming file exists.

---

### Task 1: Rebind stale duplicate-photo paths

**Files:**
- Modify: `backend/facevault/core/ingestion_service.py:42-60`
- Modify: `backend/tests/test_ingestion_service.py`

**Interfaces:**
- Consumes: `IngestionService.ingest_file(file_path: str, batch_id: str | None = None)`.
- Produces: Existing `Photo` with `file_path` rebound to a live source path when its SHA-256 hash matches and its previous path is missing.

- [x] **Step 1: Write the failing test**

```python
def test_ingest_rebinds_a_missing_duplicate_photo_path(tmp_path):
    source = tmp_path / "source.jpg"
    source.write_bytes(b"same-image")
    stale = tmp_path / "missing.jpg"
    photo = Photo(file_path=str(stale), file_hash=sha256(source.read_bytes()).hexdigest(), status="active")
    session.add(photo)
    session.commit()

    rebound = service.ingest_file(str(source))

    assert rebound.photo_id == photo.photo_id
    assert rebound.file_path == str(source)
    assert session.query(Photo).count() == 1
```

- [x] **Step 2: Run the focused pytest test and verify RED**

Run: `C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest backend/tests/test_ingestion_service.py -k rebind -q`

Expected: assertion fails because `ingest_file` returns `None` for any hash duplicate.

- [x] **Step 3: Implement the minimal rebind branch**

```python
existing = self.uow.session.query(Photo).filter_by(file_hash=file_hash).first()
if existing:
    if not Path(existing.file_path).is_file() and Path(file_path).is_file():
        existing.file_path = file_path
        self.uow.commit()
        return existing
    return None
```

- [x] **Step 4: Run focused pytest and then the ingestion test module**

Run: `C:\Users\Admin\miniconda3\envs\gpu_env\python.exe -m pytest backend/tests/test_ingestion_service.py -q`

Expected: all tests pass.

### Task 2: Add Repair & Rescan Staging action

**Files:**
- Modify: `frontend/Views/StagingPage.xaml`
- Modify: `frontend/Views/StagingPage.xaml.cs`

**Interfaces:**
- Consumes: `IGrpcService.GetFoldersAsync()` and `IGrpcService.IngestPhotosAsync(List<string>)`.
- Produces: A Staging header action that scans only non-empty watched folders, reports progress/errors, and reloads the item list when the stream completes.

- [x] **Step 1: Add the Staging header button**

```xml
<Button x:Name="RepairRescanButton"
        Content="Repair paths &amp; rescan sources"
        Click="RepairRescanButton_Click" />
```

- [x] **Step 2: Add the asynchronous handler**

```csharp
var folders = await _grpcService.GetFoldersAsync();
var sources = folders.WatchedFolders.Where(Directory.Exists).Distinct().ToList();
if (sources.Count == 0) { /* show explanatory ContentDialog */ return; }
await foreach (var progress in _grpcService.IngestPhotosAsync(sources)) { /* update button text */ }
await LoadItemsAsync();
```

- [x] **Step 3: Build the frontend using the pinned SDK**

Run from `frontend`: `dotnet build .\FaceVault.csproj --configuration Release --runtime win-x64 --no-restore`

Expected: build succeeds with no errors.

### Task 3: Repair current source paths and verify end-to-end behavior

**Files:**
- No source edits.

- [x] **Step 1: Run the existing ingestion stream for configured watched folders**

Expected: missing duplicate paths are rebound; duplicate hashes do not create new photos or staging items.

- [ ] **Step 2: Reopen Staging Area and retry Assign** (requires the user to choose the target person; the repaired path for item #1 has been verified through gRPC.)

Expected: preview loads from the source file; a successful Assign copies it to the chosen person folder and removes the card.

- [x] **Step 3: Run frontend tests**

Run: `dotnet test .\frontend.tests\FaceVault.Tests.csproj --no-restore`

Expected: all tests pass.
