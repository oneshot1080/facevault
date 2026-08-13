# FaceVault Library Completion Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Complete FaceVault so one logical media item is organized into human-readable person folders, `Unknown`, or `No_Face`, while `DoNot_Scan` remains untouchable and user decisions survive every rescan.

**Architecture:** Keep the current Python ingestion/recognition pipeline, gRPC surface, WinUI client, Staging services, and filesystem journal. Add a normalized `PhotoLocation` model, route every desired-path calculation through one allocation service, and replace the `Person_<id>` folder rule at its shared source. Normal Scan and Force Rescan share allocation but differ only in traversal and recognition replacement policy.

**Tech Stack:** Python 3.10, SQLAlchemy/SQLite, pytest, OpenCV/InsightFace/YOLO, gRPC/protobuf, C#/.NET 8 WinUI 3, xUnit, GitNexus.

## Global Constraints

- One SHA-256 content hash is one logical `Photo`, regardless of physical copy count.
- Final person directories use `Person.display_name`; never create `Person_<id>` output directories.
- Rename moves the physical directory and rejects case-insensitive collisions without merging.
- Multiple confirmed people receive complete physical copies.
- `Unknown` means a face exists but no identity is confirmed.
- `No_Face` means no face was detected.
- `DoNot_Scan` and every descendant are forbidden to enumeration, hashing, previewing, indexing, moving, copying, renaming, and deletion, including Force Rescan.
- Normal Scan excludes all managed output directories at every `scan_depth`; Force Rescan may enter explicitly selected managed directories except `DoNot_Scan`.
- Manual decisions are authoritative and survive Normal Scan and Force Rescan.
- Every filesystem mutation uses the existing durable journal and is idempotent.
- Generated protobuf files are regenerated from `backend/facevault/service/photomgmt.proto`; never hand-edit them.
- Backend tests run with `C:\Users\Admin\miniconda3\envs\gpu_env\python.exe` and an external writable `--basetemp D:\tmp\pytest-facevault`.
- Before editing any existing symbol, run GitNexus upstream `impact`; stop and warn on HIGH or CRITICAL risk.
- Before each commit, run GitNexus `detect_changes`; commit only the task's files.

---

## File and Interface Map

| File | Responsibility after completion |
| --- | --- |
| `backend/facevault/core/library_paths.py` | Windows-safe person names, managed directory discovery, and the absolute `DoNot_Scan` guard. |
| `backend/facevault/db/models.py` | `PhotoLocation` persistence model and uniqueness constraints. |
| `backend/facevault/db/migrations/versioned.py` | Schema version 3 for physical locations. |
| `backend/facevault/core/location_migration.py` | Idempotent backfill of legacy canonical paths and existing same-hash copies. |
| `backend/facevault/core/staging_allocation_service.py` | Single desired-location planner and physical-location reconciler. |
| `backend/facevault/engine/organizer.py` | Journal-backed filesystem execution only; no independent identity policy. |
| `backend/facevault/service/grpc_server.py` | Scan traversal/orchestration, rename RPC transaction, and progress transport. |
| `backend/facevault/core/rescan_service.py` | Replace AI-derived recognition while preserving manual evidence and physical locations. |
| `frontend/Services/ScanProgressPresenter.cs` | Truthful move/copy/placement summary. |
| `frontend/Views/PersonsPage.xaml.cs` | Rename error display and Force Rescan projection. |

### Shared interfaces

- `SYSTEM_DIRECTORIES: frozenset[str] = frozenset({"Unknown", "No_Face", "DoNot_Scan"})`
- `validate_person_directory_name(name: str, existing_names: Iterable[str] = ()) -> str`
- `is_forbidden_path(path: Path, output_dir: Path) -> bool`
- `managed_scan_exclusions(session: Session, output_dir: Path) -> Sequence[Path]`
- `PhotoLocation(location_id, photo_id, path, role, person_id, content_hash, created_at)` where role is `canonical`, `person_copy`, or `replacement`.
- `DesiredLocation(role: str, directory: Path, person_id: int | None = None)` as a frozen dataclass.
- `StagingAllocationService.desired_locations(photo_id: int, additional_person_ids: Iterable[int] = ()) -> Sequence[DesiredLocation]`
- `StagingAllocationService.allocate_photo(photo_id: int, additional_person_ids: Iterable[int] = ()) -> AllocationResult`

---

### Task 1: Isolate tests and enforce library path policy

**Files:**
- Create: `backend/facevault/core/library_paths.py`
- Modify: `backend/tests/conftest.py`
- Modify: `backend/facevault/config.py`
- Test: `backend/tests/test_library_paths.py`
- Test: `backend/tests/test_pytest_runtime.py`

**Interfaces:**
- Produces `validate_person_directory_name`, `is_forbidden_path`, and `managed_scan_exclusions` for every later filesystem and traversal task.
- Ensures test sessions always set `output_dir` below `tmp_path`; no test inherits `C:\Users\Admin\Downloads\TONG_HOP_ANH`.

- [ ] **Step 1: Run impact before edits**

Run GitNexus upstream impact for `validate_folder_sets`, `Config.output_dir`, and the shared session fixture in `backend/tests/conftest.py`. Record callers and warn before continuing if any result is HIGH or CRITICAL.

- [ ] **Step 2: Write failing path-policy tests**

```python
def test_do_not_scan_is_forbidden_at_every_depth(tmp_path):
    output = tmp_path / "library"
    assert is_forbidden_path(output / "DoNot_Scan", output)
    assert is_forbidden_path(output / "DoNot_Scan" / "nested" / "a.jpg", output)
    assert not is_forbidden_path(output / "Nhung" / "a.jpg", output)


def test_person_name_rejects_system_and_casefold_collisions():
    with pytest.raises(ValueError, match="reserved"):
        validate_person_directory_name("Unknown")
    with pytest.raises(ValueError, match="already exists"):
        validate_person_directory_name("NHUNG", ["Nhung"])


def test_backend_fixture_never_uses_real_library(session, tmp_path):
    assert Config(session).output_dir.is_relative_to(tmp_path)
```

- [ ] **Step 3: Run tests to verify failure**

Run:

```powershell
$env:PYTHONPATH='.'
& 'C:\Users\Admin\miniconda3\envs\gpu_env\python.exe' -m pytest tests/test_library_paths.py tests/test_pytest_runtime.py -q --basetemp D:\tmp\pytest-facevault
```

Expected: import failure for `library_paths` and/or fixture output pointing outside `tmp_path`.

- [ ] **Step 4: Implement the minimal shared policy**

```python
SYSTEM_DIRECTORIES = frozenset({"Unknown", "No_Face", "DoNot_Scan"})
WINDOWS_RESERVED = frozenset({"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))})

def validate_person_directory_name(name, existing_names=()):
    value = (name or "").strip()
    if not value or re.search(r'[<>:"/\\|?*]', value) or value.endswith((".", " ")):
        raise ValueError("invalid Windows person folder name")
    if value.upper() in WINDOWS_RESERVED or value.casefold() in {v.casefold() for v in SYSTEM_DIRECTORIES}:
        raise ValueError("reserved person folder name")
    if value.casefold() in {str(v).casefold() for v in existing_names}:
        raise ValueError("person folder already exists")
    return value

def is_forbidden_path(path, output_dir):
    forbidden = normalized_path(output_dir) / "DoNot_Scan"
    candidate = normalized_path(path)
    return candidate == forbidden or candidate.is_relative_to(forbidden)
```

Add a test-only autouse fixture that inserts `AppConfig(key="output_dir", value=str(tmp_path / "library"))` into each isolated database session. Do not introduce environment-dependent defaults into production code.

- [ ] **Step 5: Run focused and previously failing backend tests**

Run the Task-1 suite, then:

```powershell
& 'C:\Users\Admin\miniconda3\envs\gpu_env\python.exe' -m pytest tests/test_ingestion_service.py tests/test_staging_allocation_service.py -q --basetemp D:\tmp\pytest-facevault
```

Expected: no test accesses `TONG_HOP_ANH`; remaining failures are product-contract failures, not permission failures.

- [ ] **Step 6: Review scope and commit**

Run `detect_changes(scope:"all")`, then commit only Task-1 files:

```powershell
git add backend/facevault/core/library_paths.py backend/facevault/config.py backend/tests/conftest.py backend/tests/test_library_paths.py backend/tests/test_pytest_runtime.py
git commit -m "test: isolate library paths and protect do not scan"
```

---

### Task 2: Add one-logical-media physical locations

**Files:**
- Modify: `backend/facevault/db/models.py`
- Modify: `backend/facevault/db/migrations/versioned.py`
- Modify: `backend/facevault/db/migrations/__init__.py` only if the version constant is re-exported there
- Test: `backend/tests/test_models.py`
- Test: `backend/tests/test_schema_migration.py`

**Interfaces:**
- Produces `PhotoLocation` and schema version `3`.
- Keeps `Photo.file_path` as the canonical compatibility projection.

- [ ] **Step 1: Run impact before edits**

Run upstream impact for `Photo`, `apply_migrations`, and `init_db`. The migration may have broad callers; stop only for an unexpected HIGH/CRITICAL process outside database startup and tests.

- [ ] **Step 2: Write failing model and migration tests**

```python
def test_photo_has_one_canonical_and_multiple_person_locations(session, tmp_path):
    photo = Photo(file_path=str(tmp_path / "Nhung" / "a.jpg"), file_hash="hash-a", status="active")
    session.add(photo); session.flush()
    session.add_all([
        PhotoLocation(photo_id=photo.photo_id, path=photo.file_path, role="canonical", person_id=1, content_hash="hash-a"),
        PhotoLocation(photo_id=photo.photo_id, path=str(tmp_path / "Ha" / "a.jpg"), role="person_copy", person_id=2, content_hash="hash-a"),
    ])
    session.commit()
    assert session.query(PhotoLocation).filter_by(photo_id=photo.photo_id).count() == 2


def test_schema_v3_adds_photo_locations_without_losing_photos(tmp_path):
    engine = make_v2_database(tmp_path, photo_path="legacy.jpg", file_hash="hash-a")
    apply_migrations(engine)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM photos")).scalar_one() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM schema_versions WHERE version=3")).scalar_one() == 1
```

- [ ] **Step 3: Run tests to verify failure**

Run `pytest tests/test_models.py tests/test_schema_migration.py -q --basetemp D:\tmp\pytest-facevault` with the configured interpreter. Expected: `PhotoLocation` is absent and schema version remains 2.

- [ ] **Step 4: Add the model and idempotent schema**

```python
class PhotoLocation(Base):
    __tablename__ = "photo_locations"
    __table_args__ = (
        Index("ux_photo_locations_path", "path", unique=True),
        Index("ix_photo_locations_photo", "photo_id"),
        Index("ux_photo_locations_person", "photo_id", "person_id", unique=True),
    )
    location_id = Column(Integer, primary_key=True)
    photo_id = Column(Integer, ForeignKey("photos.photo_id"), nullable=False)
    path = Column(Text, nullable=False)
    role = Column(Text, nullable=False)
    person_id = Column(Integer, ForeignKey("persons.person_id"), nullable=True)
    content_hash = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
```

Increment `CURRENT_SCHEMA_VERSION` to `3`. Migration 3 creates the table and indexes with `CREATE TABLE/INDEX IF NOT EXISTS`, inserts exactly one schema-version row, and emits one `schema_migration` event. Do not hash or enumerate the filesystem inside `apply_migrations`; Task 3 owns data backfill.

- [ ] **Step 5: Verify migration idempotency**

Run `pytest tests/test_models.py tests/test_schema_migration.py tests/test_migration.py -q --basetemp D:\tmp\pytest-facevault`. Expected: all pass after calling `apply_migrations()` twice.

- [ ] **Step 6: Review and commit**

Run `detect_changes(scope:"all")`, verify only model/migration/startup flows, then commit:

```powershell
git add backend/facevault/db/models.py backend/facevault/db/migrations backend/tests/test_models.py backend/tests/test_schema_migration.py
git commit -m "feat: track physical locations for logical media"
```

---

### Task 3: Backfill existing locations without touching `DoNot_Scan`

**Files:**
- Create: `backend/facevault/core/location_migration.py`
- Modify: `backend/facevault/db/database.py`
- Test: `backend/tests/test_location_migration.py`

**Interfaces:**
- Produces `backfill_photo_locations(session: Session, output_dir: Path) -> LocationMigrationSummary`.
- Consumes Task-1 path policy and Task-2 `PhotoLocation`.

- [ ] **Step 1: Run impact before edits**

Run upstream impact for `init_db` and `Photo.file_path`. Treat the reported startup blast radius as expected; warn if unrelated service processes appear.

- [ ] **Step 2: Write failing backfill tests**

```python
def test_backfill_groups_same_hash_paths_under_one_photo(session, tmp_path):
    output = tmp_path / "library"
    nhung = output / "Nhung" / "a.jpg"
    ha = output / "Ha" / "a.jpg"
    write_same_bytes(nhung, ha)
    person_nhung, person_ha = add_people(session, "Nhung", "Ha")
    photo = add_photo(session, nhung, sha256_file(nhung))
    summary = backfill_photo_locations(session, output)
    locations = session.query(PhotoLocation).filter_by(photo_id=photo.photo_id).all()
    assert {(Path(row.path).parent.name, row.role) for row in locations} == {
        ("Nhung", "canonical"), ("Ha", "person_copy")}
    assert summary.created == 2


def test_backfill_never_enumerates_do_not_scan(session, tmp_path, monkeypatch):
    forbidden = tmp_path / "library" / "DoNot_Scan"
    forbidden.mkdir(parents=True)
    (forbidden / "secret.jpg").write_bytes(b"secret")
    monkeypatch.setattr(Path, "rglob", fail_if_called_for(forbidden))
    backfill_photo_locations(session, tmp_path / "library")
```

- [ ] **Step 3: Run tests to verify failure**

Run `pytest tests/test_location_migration.py -q --basetemp D:\tmp\pytest-facevault`. Expected: import failure for `location_migration`.

- [ ] **Step 4: Implement bounded, idempotent backfill**

For each existing `Photo`, create a canonical `PhotoLocation` from `file_path` only when the path exists and is outside `DoNot_Scan`. Inspect only immediate files in active person directories, `Unknown`, and `No_Face`; do not recursively scan arbitrary output content. Hash candidates, attach same-hash paths to the existing `Photo`, and choose the canonical deterministically: existing `Photo.file_path`, otherwise lowest active person ID, otherwise `Unknown`, otherwise `No_Face`, otherwise lexicographic normalized path.

Return exact counters:

```python
@dataclass(frozen=True)
class LocationMigrationSummary:
    created: int = 0
    skipped: int = 0
    missing: int = 0
    conflicts: int = 0
```

Record ambiguous `Person_<id>`, missing, and hash-conflict cases as `data_error` event rows; do not move files. Call the backfill once from `init_db` after schema migrations and before staging normalization.

- [ ] **Step 5: Verify idempotency and startup**

Run the location migration twice and assert the second `created == 0`; then run `pytest tests/test_location_migration.py tests/test_schema_migration.py tests/test_staging_case_migration.py -q --basetemp D:\tmp\pytest-facevault`.

- [ ] **Step 6: Review and commit**

Run `detect_changes(scope:"all")`, then commit only Task-3 files:

```powershell
git add backend/facevault/core/location_migration.py backend/facevault/db/database.py backend/tests/test_location_migration.py
git commit -m "feat: backfill logical media locations safely"
```

---

### Task 4: Make allocation the single identity-to-path decision

**Files:**
- Modify: `backend/facevault/core/staging_allocation_service.py`
- Modify: `backend/facevault/engine/organizer.py`
- Modify: `backend/facevault/core/filesystem_operation.py`
- Modify: `backend/facevault/core/event_types.py`
- Test: `backend/tests/test_staging_allocation_service.py`
- Test: `backend/tests/test_organizer.py`

**Interfaces:**
- Produces `DesiredLocation` and `StagingAllocationService.desired_locations()`.
- `FileOrganizer` receives explicit desired locations and executes them; it no longer chooses `Person_<id>`, `Unknown`, or `No_Face` itself.

- [ ] **Step 1: Run impact before edits**

Run upstream impact for `StagingAllocationService.allocate_photo`, `FileOrganizer.organize_scanned_photo`, `FileOrganizer._person_directory`, `FilesystemOperationJournal.prepare`, and `EVENT_TYPES`. Warn before proceeding on HIGH/CRITICAL results.

- [ ] **Step 2: Replace old folder-contract tests with approved behavior**

```python
def test_confirmed_person_uses_display_name_directory(session, tmp_path):
    photo, nhung = arrange_confirmed_photo(session, tmp_path, "Nhung")
    result = StagingAllocationService(session, tmp_path / "library").allocate_photo(photo.photo_id)
    assert result.primary_destination == tmp_path / "library" / "Nhung" / "incoming.jpg"
    assert not (tmp_path / "library" / f"Person_{nhung.person_id}").exists()


def test_no_face_and_unidentified_have_distinct_destinations(session, tmp_path):
    no_face = add_photo_without_faces(session, tmp_path / "a.jpg")
    unknown = add_photo_with_unidentified_face(session, tmp_path / "b.jpg")
    service = StagingAllocationService(session, tmp_path / "library")
    assert service.desired_locations(no_face.photo_id)[0].directory.name == "No_Face"
    assert service.desired_locations(unknown.photo_id)[0].directory.name == "Unknown"


def test_multiple_people_create_complete_copies_and_location_rows(session, tmp_path):
    photo, nhung, ha = arrange_two_person_photo(session, tmp_path)
    result = StagingAllocationService(session, tmp_path / "library").allocate_photo(photo.photo_id)
    assert Path(result.primary_destination).read_bytes() == Path(result.copied_destinations[0]).read_bytes()
    assert session.query(PhotoLocation).filter_by(photo_id=photo.photo_id).count() == 2
```

- [ ] **Step 3: Run focused tests to prove current failures**

Run `pytest tests/test_staging_allocation_service.py tests/test_organizer.py -q --basetemp D:\tmp\pytest-facevault`. Expected: current `Person_<id>` assertions/behavior and `Unknown` fallback fail the approved contract.

- [ ] **Step 4: Implement desired locations in the allocation service**

`desired_locations()` unions active face/subcluster memberships, active `PhotoIdentityAssignment` rows, and explicit additional person IDs. Order confirmed people by stable `person_id`; build directories from validated `display_name`. With no confirmed people, inspect whether the photo has any `Face` row and return `Unknown` or `No_Face` accordingly.

```python
if people:
    return tuple(DesiredLocation("canonical" if i == 0 else "person_copy",
                                 output_dir / person.display_name,
                                 person.person_id)
                 for i, person in enumerate(people))
system = "Unknown" if face_count else "No_Face"
return (DesiredLocation("canonical", output_dir / system),)
```

- [ ] **Step 5: Make organizer execute and reconcile explicit locations**

Extend the existing journal record with obsolete locations. Create or move the canonical destination, create missing same-hash copies, persist `PhotoLocation`, update `Photo.file_path`, then remove obsolete managed copies only after the caller commits and calls `complete_allocations()`. Reject every source/destination for which `is_forbidden_path()` is true. Reuse `_copy_file`, collision suffixing, and journal reconciliation; do not add a second filesystem engine.

Add event types `photo_location_created`, `photo_location_removed`, and `person_directory_renamed`. Each location event includes `photo_id`, `path`, `role`, `person_id`, `content_hash`, `operation_id`, and batch ID.

- [ ] **Step 6: Verify rollback and retry**

Run the focused suite including existing crash/copy/commit failure tests. Add one assertion that a retry creates no additional suffix copy when the same hash already exists at the desired path.

- [ ] **Step 7: Review and commit**

Run `detect_changes(scope:"all")`; expected flows are allocation, organization, journal reconciliation, Staging, and event logging. Commit:

```powershell
git add backend/facevault/core/staging_allocation_service.py backend/facevault/engine/organizer.py backend/facevault/core/filesystem_operation.py backend/facevault/core/event_types.py backend/tests/test_staging_allocation_service.py backend/tests/test_organizer.py
git commit -m "feat: allocate logical media by display name"
```

---

### Task 5: Make Normal Scan exclude managed output and use shared allocation

**Files:**
- Modify: `backend/facevault/service/grpc_server.py`
- Modify: `backend/facevault/core/ingestion_service.py` only if it currently allocates independently after commit
- Test: `backend/tests/test_grpc_ingest.py`
- Test: `backend/tests/test_ingestion_service.py`

**Interfaces:**
- Consumes Task-1 `managed_scan_exclusions` and Task-4 `allocate_photo`.
- Normal Scan never traverses managed directories; `scan_depth` still applies to every other directory.

- [ ] **Step 1: Run impact before edits**

Run upstream impact for `_iter_scan_files`, `PhotoManagementServicer.IngestPhotos`, and `IngestionService.ingest_file`. `IngestPhotos` is a central flow; warn if risk is HIGH/CRITICAL before editing.

- [ ] **Step 2: Write failing traversal and routing tests**

```python
def test_normal_scan_excludes_managed_directories_at_all_depths(session, tmp_path):
    library = build_library(tmp_path, people=["Nhung"], loose=["root.jpg"])
    files = list(_iter_scan_files([library], managed_scan_exclusions(session, library), None, None))
    assert [path.name for path in files] == ["root.jpg"]


def test_normal_scan_never_opens_do_not_scan(tmp_path, monkeypatch):
    library = build_library(tmp_path, forbidden_file="DoNot_Scan/secret.jpg")
    assert list(_iter_scan_files([library], [library / "DoNot_Scan"], None, None)) == []


def test_ingested_no_face_moves_to_no_face(grpc_client, tmp_path, fake_no_face_engine):
    updates = list(grpc_client.IngestPhotos(IngestRequest(paths=[str(tmp_path / "plain.jpg")])))
    assert (tmp_path / "library" / "No_Face" / "plain.jpg").is_file()
    assert updates[-1].errors == 0
```

- [ ] **Step 3: Run tests to verify current failure**

Run `pytest tests/test_grpc_ingest.py tests/test_ingestion_service.py -q --basetemp D:\tmp\pytest-facevault`. Expected: managed person folders are enumerated and no-face media routes to `Unknown` or duplicate allocation occurs.

- [ ] **Step 4: Build exclusions once per scan**

For a normal request, union configured excludes, request excludes, and `managed_scan_exclusions(session, output_dir)`. For Force Rescan, use configured/request excludes plus `DoNot_Scan` only. Validate all explicit request paths before yielding the first progress event.

- [ ] **Step 5: Route successful ingestion through one allocator**

Remove both independent allocation paths: the post-ingestion `StagingAllocationService(self.uow.session).allocate_photo(photo.photo_id)` call at the end of `IngestionService.ingest_file` and the separate `FileOrganizer(output_dir).organize_scanned_photo()` call in `IngestPhotos`. `ingest_file` returns recognition/database results only. `IngestPhotos` reloads the committed photo and calls `StagingAllocationService(move_session, output_dir).allocate_photo(photo_id)` exactly once, then `move_session.commit()` and `complete_allocations([result])`; on failure it calls `rollback_allocations([result])`. Preserve current progress/cancellation semantics.

- [ ] **Step 6: Verify scan depth, video, cancellation, and full ingestion suite**

Run `pytest tests/test_grpc_ingest.py tests/test_ingestion_service.py tests/test_face_engine_video.py -q --basetemp D:\tmp\pytest-facevault`. Expected: managed exclusions, `No_Face`, `Unknown`, videos, cancel, duplicate hash, and counters all pass.

- [ ] **Step 7: Review and commit**

Run `detect_changes(scope:"all")`; expected affected flows start at `IngestPhotos` and end in ingestion/allocation. Commit:

```powershell
git add backend/facevault/service/grpc_server.py backend/facevault/core/ingestion_service.py backend/tests/test_grpc_ingest.py backend/tests/test_ingestion_service.py
git commit -m "fix: keep normal scans outside managed media"
```

---

### Task 6: Preserve manual authority and reorganize Force Rescan

**Files:**
- Modify: `backend/facevault/db/models.py`
- Modify: `backend/facevault/db/migrations/versioned.py`
- Modify: `backend/facevault/core/rescan_service.py`
- Modify: `backend/facevault/core/ingestion_service.py`
- Modify: `backend/facevault/service/grpc_server.py`
- Test: `backend/tests/test_rescan_service.py`
- Test: `backend/tests/test_ingestion_service.py`
- Test: `backend/tests/test_grpc_ingest.py`

**Interfaces:**
- Adds `PhotoIdentityAssignment.authority` with values `manual | inferred`; existing user-created assignments migrate to `manual`.
- Converts existing `SubclusterMember.assignment_method == "manual"` evidence into media-level manual assignments before AI-derived face rows are replaced.
- Force Rescan groups input paths by SHA-256 and invokes recognition/allocation once per logical media.

- [ ] **Step 1: Run impact before edits**

Run upstream impact for `PhotoIdentityAssignment`, `remove_existing_photo`, `remap_staging_references`, `IngestionService.ingest_file`, and `IngestPhotos`. Warn before HIGH/CRITICAL edits.

- [ ] **Step 2: Write failing authority and coalescing tests**

```python
def test_force_rescan_preserves_manual_assignment_and_reorganizes(session, tmp_path):
    photo, nhung = arrange_manual_assignment(session, tmp_path / "Unknown" / "a.jpg")
    force_rescan(photo, detector_result="different-ai-person")
    assert manual_people(photo) == {nhung.person_id}
    assert (tmp_path / "Nhung" / "a.jpg").is_file()


def test_force_rescan_same_hash_copies_run_once(grpc_client, tmp_path, monkeypatch):
    first, second = write_same_bytes(tmp_path / "Nhung" / "a.jpg", tmp_path / "Ha" / "a.jpg")
    calls = spy_on_ingest(monkeypatch)
    list(grpc_client.IngestPhotos(IngestRequest(paths=[str(first), str(second)], force_reprocess=True)))
    assert calls.hashes == [sha256_file(first)]


def test_force_rescan_rejects_do_not_scan_before_hashing(grpc_client, tmp_path, monkeypatch):
    secret = tmp_path / "DoNot_Scan" / "secret.jpg"
    hash_spy = spy_on_hash(monkeypatch)
    updates = list(grpc_client.IngestPhotos(IngestRequest(paths=[str(secret)], force_reprocess=True)))
    assert not hash_spy.called
    assert updates[-1].errors == 1
```

- [ ] **Step 3: Run focused tests to verify failure**

Expected failures: manual assignments are not explicitly protected, same-hash copies are processed twice, and explicit Force Rescan paths can bypass the hard boundary.

- [ ] **Step 4: Persist assignment authority**

Add nullable `authority` through a small follow-up migration within schema version 3 only if version 3 has not shipped; otherwise increment to version 4. Backfill `authority='manual'` for existing `PhotoIdentityAssignment` because those rows originate from explicit Staging/user actions. Before deleting replaceable face rows, query `SubclusterMember.assignment_method == "manual"`, join through `Face.photo_id` and `Subcluster.person_id`, and upsert `PhotoIdentityAssignment(photo_id, person_id, evidence_type="face", face_id=None, assignment_method="user_confirmed", authority="manual")`. This preserves the user's media-to-person decision even though the old face ID is rebuildable. AI subcluster memberships remain in `SubclusterMember` and are rebuilt normally.

- [ ] **Step 5: Rework rescan snapshot and replacement**

`remove_existing_photo()` must no longer delete the logical `Photo`, its `PhotoLocation` rows, or manual `PhotoIdentityAssignment` rows. Delete only AI-derived faces, bodies, embeddings, inferred assignments, and memberships after the manual-membership conversion above; retain the logical hash/path identity. Snapshot and restore these records on failure using the existing Unit of Work transaction.

Before invoking ingestion, coalesce discovered paths by SHA-256. Use the existing logical `photo_id` and available canonical location as the replacement target. After recognition and Staging remap, invoke Task-4 allocation to reconcile all physical copies.

- [ ] **Step 6: Verify Force Rescan rollback and all rescan cases**

Run:

```powershell
& 'C:\Users\Admin\miniconda3\envs\gpu_env\python.exe' -m pytest tests/test_rescan_service.py tests/test_ingestion_service.py tests/test_grpc_ingest.py tests/test_grpc_staging.py -q --basetemp D:\tmp\pytest-facevault
```

Expected: manual authority survives, AI state rebuilds, same-hash media is processed once, file destinations change to the new desired set, and unresolved cases remain open.

- [ ] **Step 7: Review and commit**

Run `detect_changes(scope:"all")`; investigate any flow outside rescan, ingestion, Staging remap, allocation, and scan progress. Commit:

```powershell
git add backend/facevault/db/models.py backend/facevault/db/migrations/versioned.py backend/facevault/core/rescan_service.py backend/facevault/core/ingestion_service.py backend/facevault/service/grpc_server.py backend/tests/test_rescan_service.py backend/tests/test_ingestion_service.py backend/tests/test_grpc_ingest.py
git commit -m "feat: reorganize force rescans without overriding users"
```

---

### Task 7: Rename person folders atomically

**Files:**
- Modify: `backend/facevault/service/grpc_server.py`
- Modify: `backend/facevault/core/filesystem_operation.py`
- Modify: `backend/facevault/core/library_paths.py`
- Test: `backend/tests/test_grpc_persons.py`
- Test: `backend/tests/test_staging_allocation_service.py`

**Interfaces:**
- Produces `rename_person_directory(session, person: Person, new_name: str, output_dir: Path) -> Path`.
- Reuses the journal and Task-1 name validation; collision always returns failure and never merges.

- [ ] **Step 1: Run impact before edits**

Run upstream impact for `_validate_person_name`, `PhotoManagementServicer.RenamePerson`, `FilesystemOperationJournal`, and `PhotoLocation.path`.

- [ ] **Step 2: Write failing rename tests**

```python
def test_rename_person_moves_folder_and_updates_all_locations(grpc_client, session, tmp_path):
    person, photo = arrange_person_media(session, tmp_path / "library" / "Nhung")
    response = grpc_client.RenamePerson(RenameRequest(person_id=person.person_id, new_name="Cẩm Nhung"))
    assert response.success
    assert not (tmp_path / "library" / "Nhung").exists()
    assert (tmp_path / "library" / "Cẩm Nhung").is_dir()
    assert all("Cẩm Nhung" in row.path for row in locations_for(session, person.person_id))


def test_rename_collision_rejects_without_partial_change(grpc_client, session, tmp_path):
    nhung, _ = arrange_person_media(session, tmp_path / "library" / "Nhung")
    (tmp_path / "library" / "Ha").mkdir()
    response = grpc_client.RenamePerson(RenameRequest(person_id=nhung.person_id, new_name="HA"))
    assert not response.success
    assert (tmp_path / "library" / "Nhung").is_dir()
    assert session.get(Person, nhung.person_id).display_name == "Nhung"
```

- [ ] **Step 3: Run tests to verify current failure**

Expected: current RPC changes only `display_name`; folder and locations remain unchanged.

- [ ] **Step 4: Implement one journaled directory rename**

Validate all active person names and actual destination directories case-insensitively before mutation. If the old directory does not exist, update metadata only when no `PhotoLocation` references it. Otherwise journal one directory rename, call `Path.rename()`, update every descendant `PhotoLocation.path`, update `Photo.file_path` for affected canonicals, add `person_directory_renamed`, commit, and mark complete. On any exception, rollback database and rename the directory back.

Case-only renames on Windows use an intermediate name inside `output_dir`, also recorded in the same operation.

- [ ] **Step 5: Verify conflict, commit failure, and retry**

Add tests for invalid Windows names, reserved system names, case-only rename, simulated database commit failure, and journal reconciliation. Run `pytest tests/test_grpc_persons.py tests/test_staging_allocation_service.py -q --basetemp D:\tmp\pytest-facevault`.

- [ ] **Step 6: Review and commit**

Run `detect_changes(scope:"all")`; expected scope is person RPC, journal, locations, audit. Commit:

```powershell
git add backend/facevault/service/grpc_server.py backend/facevault/core/filesystem_operation.py backend/facevault/core/library_paths.py backend/tests/test_grpc_persons.py backend/tests/test_staging_allocation_service.py
git commit -m "feat: rename person folders atomically"
```

---

### Task 8: Expose truthful placement progress and rename errors in WinUI

**Files:**
- Modify: `backend/facevault/service/photomgmt.proto`
- Modify: `backend/facevault/service/grpc_server.py`
- Modify generated: `backend/facevault/service/photomgmt_pb2.py`
- Modify generated: `backend/facevault/service/photomgmt_pb2_grpc.py`
- Regenerate: `frontend/Protos/Photomgmt.cs`
- Regenerate: `frontend/Protos/PhotomgmtGrpc.cs`
- Modify: `frontend/Services/ScanProgressPresenter.cs`
- Modify: `frontend/Services/ScanPageStateMapper.cs`
- Modify: `frontend/Views/PersonsPage.xaml.cs`
- Test: `backend/tests/test_grpc_spec.py`
- Test: `frontend.tests/Services/ScanProgressPresenterTests.cs`
- Test: `frontend.tests/Services/PersonsPageForceRescanContractTests.cs`
- Test: `frontend.tests/Services/GrpcServiceTests.cs`

**Interfaces:**
- Extends `ProgressUpdate` with additive fields `copied`, `unknown`, and `no_face`.
- Existing `moved` remains canonical moves; no field is repurposed.

- [ ] **Step 1: Run impact before edits**

Run upstream impact/API impact for `IngestPhotos`, `ProgressUpdate`, `ScanProgressPresenter.FormatSummary`, and `PersonsPage.RenamePersonHelperAsync`. Warn before HIGH/CRITICAL changes.

- [ ] **Step 2: Write failing transport and presenter tests**

```python
def test_progress_contract_has_distinct_placement_counters():
    update = photomgmt_pb2.ProgressUpdate(moved=1, copied=2, unknown=3, no_face=4)
    assert (update.moved, update.copied, update.unknown, update.no_face) == (1, 2, 3, 4)
```

```csharp
[Fact]
public void FormatSummary_shows_move_copy_unknown_and_no_face()
{
    var text = ScanProgressPresenter.FormatSummary(new ProgressUpdate {
        Processed = 4, Moved = 1, Copied = 2, Unknown = 3, NoFace = 4 });
    text.Should().Contain("Moved: 1").And.Contain("Copied: 2")
        .And.Contain("Unknown: 3").And.Contain("No face: 4");
}
```

- [ ] **Step 3: Run tests to verify fields are absent**

Run focused Python and xUnit tests. Expected: generated messages do not expose the additive counters.

- [ ] **Step 4: Extend proto and regenerate normally**

Add fields 10–12 to `ProgressUpdate` and matching fields to `ScanProgressResponse` only if polling UI consumes them. Run the repository's established Python grpc-tools command and `dotnet build frontend/FaceVault.csproj` to regenerate C# client-only sources. Confirm `PhotomgmtGrpc.cs` contains the client surface expected by `GrpcService`; do not restore server-side C# bindings that the frontend does not use.

- [ ] **Step 5: Wire counters and actionable rename errors**

Increment counters from `AllocationResult`: canonical move, count of copies, `unknown`, and `no_face`. Update the presenter text without changing the scan-session throttle. In `RenamePersonHelperAsync`, keep the original edit text on failure and display the backend collision/Windows-name message; reload people only after success.

- [ ] **Step 6: Verify frontend and generated source cleanliness**

Run:

```powershell
dotnet test frontend.tests/FaceVault.Tests.csproj --no-restore --verbosity minimal
dotnet build frontend/FaceVault.csproj -c Release -r win-x64 -p:Platform=x64 --no-restore --verbosity minimal
git diff --check
```

Expected: tests pass; build has zero errors; generated files contain only deterministic regeneration changes.

- [ ] **Step 7: Review and commit**

Run `detect_changes(scope:"all")`, review gRPC consumers and scan UI flows, then commit:

```powershell
git add backend/facevault/service/photomgmt.proto backend/facevault/service/photomgmt_pb2.py backend/facevault/service/photomgmt_pb2_grpc.py backend/facevault/service/grpc_server.py frontend/Protos frontend/Services/ScanProgressPresenter.cs frontend/Services/ScanPageStateMapper.cs frontend/Views/PersonsPage.xaml.cs backend/tests/test_grpc_spec.py frontend.tests
git commit -m "feat: show truthful library placement results"
```

---

### Task 9: Prove the complete library workflow and release readiness

**Files:**
- Create: `backend/tests/test_library_workflow.py`
- Modify: `backend/tests/test_end_to_end_spec.py`
- Modify: `docs/superpowers/acceptance/facevault-spec-checklist.md`
- Modify: `docs/superpowers/specs/2026-08-13-library-completion-design.md` only if verified behavior requires a factual clarification

**Interfaces:**
- Consumes every previous task.
- Produces one deterministic end-to-end acceptance fixture; does not operate on the real `TONG_HOP_ANH` directory.

- [ ] **Step 1: Run impact before existing test/doc edits**

Run upstream impact for the end-to-end test entry points only if production symbols require final corrections. Do not edit production code in this task without a focused failing test and a new impact report.

- [ ] **Step 2: Write the full library fixture test**

```python
def test_complete_library_workflow(app, tmp_path):
    library = build_library_tree(tmp_path, {
        "loose-nhung.jpg": b"nhung",
        "loose-group.jpg": b"nhung-ha",
        "loose-unknown.jpg": b"unknown-face",
        "loose-scenery.jpg": b"no-face",
        "DoNot_Scan/secret.jpg": b"must-not-open",
    })
    app.normal_scan(library, scan_depth="all")
    assert (library / "Nhung" / "loose-nhung.jpg").is_file()
    assert (library / "Nhung" / "loose-group.jpg").is_file()
    assert (library / "Ha" / "loose-group.jpg").is_file()
    assert (library / "Unknown" / "loose-unknown.jpg").is_file()
    assert (library / "No_Face" / "loose-scenery.jpg").is_file()
    assert (library / "DoNot_Scan" / "secret.jpg").read_bytes() == b"must-not-open"
    assert app.logical_media_count("loose-group.jpg") == 1

    app.assign_unknown_to("loose-unknown.jpg", "Nhung")
    app.force_rescan(library / "Nhung")
    assert app.manual_identity("loose-unknown.jpg") == "Nhung"

    app.rename_person("Nhung", "Cẩm Nhung")
    assert not (library / "Nhung").exists()
    assert (library / "Cẩm Nhung").is_dir()
```

Instrument filesystem access so any stat/open/hash below `DoNot_Scan` fails the test, rather than merely checking final bytes.

- [ ] **Step 3: Run focused end-to-end acceptance**

Run:

```powershell
$env:PYTHONPATH='.'
& 'C:\Users\Admin\miniconda3\envs\gpu_env\python.exe' -m pytest tests/test_library_workflow.py tests/test_end_to_end_spec.py -q --basetemp D:\tmp\pytest-facevault
```

Expected: all workflow cases pass without reading the real library.

- [ ] **Step 4: Run complete backend verification**

Run the repository runner:

```powershell
.\backend\scripts\run_tests_gpu.ps1
```

If it does not already use `D:\tmp\pytest-facevault`, fix the runner in the task that introduced the regression, not in this final task. Record passed, failed, skipped, warning counts and total duration.

- [ ] **Step 5: Run complete frontend and Release verification**

```powershell
dotnet test frontend.tests/FaceVault.Tests.csproj --no-restore --verbosity minimal
dotnet build frontend/FaceVault.csproj -c Release -r win-x64 -p:Platform=x64 --no-restore --verbosity minimal
git diff --check
```

Expected: zero test failures and zero build errors.

- [ ] **Step 6: Run final GitNexus review**

Refresh the stale index using the bundled Node runtime, then run `detect_changes(scope:"compare", base_ref:"fe62790")`. Review every changed symbol and process. Expected scope: path policy, schema/migration, locations, ingestion/scan, allocation/journal, rescan, person rename, protobuf, scan/person UI, tests, and acceptance docs. Investigate anything else.

- [ ] **Step 7: Update acceptance evidence**

Replace historical test counts in `facevault-spec-checklist.md` with the fresh command outputs. Explicitly document:

- human-readable display-name folders;
- one logical media with multiple full copies;
- `Unknown` versus `No_Face`;
- absolute `DoNot_Scan` protection;
- Force Rescan reorganization with manual-authority preservation;
- atomic physical rename and collision rejection;
- schema/backfill version and migration exceptions.

- [ ] **Step 8: Commit final acceptance**

Run `detect_changes(scope:"all")` once more, then commit only acceptance tests/docs:

```powershell
git add backend/tests/test_library_workflow.py backend/tests/test_end_to_end_spec.py docs/superpowers/acceptance/facevault-spec-checklist.md docs/superpowers/specs/2026-08-13-library-completion-design.md
git commit -m "chore: verify facevault library completion"
```

Do not run FaceVault against the real `C:\Users\Admin\Downloads\TONG_HOP_ANH` as part of automated verification. A real-library scan is a separate explicit operational action after this plan passes and the user requests it.

---

## Execution Order and Review Gates

1. Tasks 1–3 establish safety and persistence; no media reorganization is accepted before these pass.
2. Task 4 is the single allocation-policy gate. Review it before scan or rescan integration.
3. Task 5 ships a correct Normal Scan independently.
4. Task 6 adds destructive Force Rescan only after Normal Scan is green.
5. Task 7 adds physical rename after location reconciliation is stable.
6. Task 8 exposes existing backend truth to the UI; it does not invent policy.
7. Task 9 is the release gate and must use fresh full-suite evidence.

## Plan Self-Review

- **Spec coverage:** Every approved invariant maps to at least one task and an executable test. `DoNot_Scan` is checked at policy, traversal, hashing, allocation, Force Rescan, migration, and end-to-end layers.
- **Minimality:** The plan reuses `Photo`, `PhotoIdentityAssignment`, `StagingAllocationService`, `FileOrganizer`, `FilesystemOperationJournal`, `IngestPhotos`, and the existing WinUI pages. Only three production modules are new: path policy, physical-location model support, and location backfill.
- **No duplicate policy:** Identity-to-path decisions live only in `StagingAllocationService.desired_locations`; organizer performs filesystem operations only.
- **Migration safety:** Schema creation is separate from filesystem-aware backfill; both are idempotent. `DoNot_Scan` is never inventoried.
- **Manual authority:** Existing explicit assignments migrate to `manual`; AI data remains rebuildable.
- **Operational safety:** The plan never runs automated tests against the real library and never adds the rejected dry-run feature.
