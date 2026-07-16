# Staging Identity Workflow Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make Staging Area manage unresolved identity decisions reliably while confirmed people receive their files immediately.

**Architecture:** Add typed media state to `StagingItem` and `PhotoIdentityAssignment` for user-confirmed non-face evidence; centralize preview/source recovery in `StagingMediaService`; centralize move/copy decisions in `StagingAllocationService`. gRPC exposes typed case state and filtering, while the WinUI tab renders system tags and replacement-source controls.

**Tech Stack:** Python 3.10+, SQLAlchemy/SQLite, OpenCV, gRPC/protobuf, WinUI 3/.NET 8, pytest, xUnit.

## Global Constraints

- `Unknown` contains a canonical file only when no active identity is confirmed.
- Confirmed identities receive a move/copy at ingest time; unresolved cases never delay them.
- Preserve one canonical managed copy and copy to every additional confirmed person.
- Staging uses system-derived tags only; filters support AND and OR.
- A `body_hint` confirmation creates `PhotoIdentityAssignment` evidence and may allocate media, but never alters face embeddings, subclusters, exemplars, or recognition thresholds.
- Replacement distances: `<= 0.30` accept; `0.30 < d <= 0.40` require confirmation; `> 0.40` reject.
- External replacements are copied, never moved. Dismiss never moves or deletes media.
- Force rescan preserves unresolved cases by remapping or marking `scan_result_changed`.
- Before editing a symbol run GitNexus upstream impact; before each commit run `detect_changes`.

---

### Task 1: Typed Staging media schema and migration

**Files:**
- Modify: `backend/facevault/db/models.py`
- Modify: `backend/facevault/db/migrations/versioned.py`
- Modify: `backend/facevault/config.py`
- Create: `backend/facevault/core/staging_case_migration.py`
- Test: `backend/tests/test_staging_case_migration.py`

**Interfaces:** `normalize_unresolved_staging_cases(session, output_dir, preview_root) -> MigrationSummary`; typed fields `photo_id`, `representative_face_id`, `subcluster_id`, `preview_path`, `source_state`, `tags_json`, `review_state` on `StagingItem`; `PhotoIdentityAssignment(photo_id, person_id, evidence_type, body_id, face_id, assignment_method)`.

- [ ] **Step 1: Write failing migration tests.**

```python
def test_normalize_relinks_and_tags_a_valid_case(session, tmp_path):
    photo = make_missing_photo_with_hash(session, tmp_path / "Unknown" / "a.jpg")
    face = Face(photo_id=photo.photo_id); session.add(face); session.flush()
    item = StagingItem(item_type="uncertain_face", payload_json=json.dumps({"face_id": face.face_id}))
    session.add(item); session.commit()
    normalize_unresolved_staging_cases(session, tmp_path, tmp_path / "previews")
    assert item.photo_id == photo.photo_id
    assert item.source_state == "relinked"
    assert "ambiguous_match" in json.loads(item.tags_json)

def test_normalize_keeps_invalid_payload_open_as_data_error(session, tmp_path):
    item = StagingItem(item_type="uncertain_face", payload_json="{bad")
    session.add(item); session.commit()
    normalize_unresolved_staging_cases(session, tmp_path, tmp_path / "previews")
    assert item.resolution is None
    assert item.source_state == "data_error"
```

- [ ] **Step 2: Run `pytest backend/tests/test_staging_case_migration.py -v`; expect FAIL because the service and columns are absent.**

- [ ] **Step 3: Implement the schema version-2 migration and model fields.**

```python
class StagingItem(Base):
    photo_id = Column(Integer, ForeignKey("photos.photo_id"), nullable=True)
    representative_face_id = Column(Integer, ForeignKey("faces.face_id"), nullable=True)
    subcluster_id = Column(Integer, ForeignKey("subclusters.subcluster_id"), nullable=True)
    preview_path = Column(Text, nullable=True)
    source_state = Column(Text, nullable=False, default="available")
    tags_json = Column(Text, nullable=False, default="[]")
    review_state = Column(Text, nullable=False, default="open")
```

Raise `CURRENT_SCHEMA_VERSION` to `2`; add columns, `photo_identity_assignments`, and indexes idempotently. `normalize_unresolved_staging_cases` parses all six existing case types, selects a surviving group member when needed, relinks only by original hash inside managed output, and never auto-dismisses/deletes a case.

- [ ] **Step 4: Run `pytest backend/tests/test_staging_case_migration.py backend/tests/test_models.py -v`; expect PASS.**
- [ ] **Step 5: Run `detect_changes`, then commit:** `git add backend/facevault/db/models.py backend/facevault/db/migrations/versioned.py backend/facevault/config.py backend/facevault/core/staging_case_migration.py backend/tests/test_staging_case_migration.py && git commit -m "feat: persist staging media state"`.

### Task 2: Durable previews and source recovery

**Files:**
- Create: `backend/facevault/core/staging_media_service.py`
- Modify: `backend/facevault/core/staging_case_migration.py`
- Modify: `backend/facevault/core/event_types.py`
- Test: `backend/tests/test_staging_media_service.py`

**Interfaces:** `StagingMediaService.ensure_preview(item) -> Path | None`; `resolve_source(item) -> SourceResolution`; `check_replacement(item, path) -> ReplacementCheck`; `attach_replacement(item, path, confirmed) -> SourceResolution`.

- [ ] **Step 1: Write failing tests.**

```python
def test_preview_survives_when_canonical_file_is_deleted(service, case):
    preview = service.ensure_preview(case)
    Path(case.photo.file_path).unlink()
    assert preview.is_file()
    assert service.resolve_source(case).state == "missing"

def test_replacement_review_band_requires_confirmation(service, case, replacement):
    service.embedding_distance = lambda *_: 0.35
    check = service.check_replacement(case, replacement)
    assert check.confirmation_required and not check.accepted
```

- [ ] **Step 2: Run `pytest backend/tests/test_staging_media_service.py -v`; expect FAIL.**
- [ ] **Step 3: Implement cache and recovery.**

```python
def resolve_source(self, item):
    photo = self.session.get(Photo, item.photo_id)
    if photo and Path(photo.file_path).is_file():
        return SourceResolution("available", Path(photo.file_path))
    found = self._find_managed_hash(photo.file_hash) if photo else None
    if found:
        photo.file_path, item.source_state = str(found), "relinked"
        return SourceResolution("relinked", found)
    item.source_state = "missing"
    return SourceResolution("missing", None)
```

Generate JPEG face crops, photo thumbnails, and first-decoded video frames under `~/.facevault/staging-previews/<staging_id>/`. A missing original keeps its cache. A different-hash replacement stores case metadata only; it never overwrites the original `Photo.file_hash`/path.

- [ ] **Step 4: Implement threshold checks (`0.30`, `0.40`) and event logs for preview, relink, and replacement.**
- [ ] **Step 5: Run focused tests; then `detect_changes` and commit `feat: add staging preview and source recovery`.**

### Task 3: One allocation planner for ingest and resolution

**Files:**
- Create: `backend/facevault/core/staging_allocation_service.py`
- Modify: `backend/facevault/engine/organizer.py`
- Modify: `backend/facevault/core/assignment.py`
- Modify: `backend/facevault/core/ingestion_service.py`
- Modify: `backend/facevault/core/rescan_service.py`
- Test: `backend/tests/test_staging_allocation_service.py`
- Test: `backend/tests/test_ingestion_service.py`

**Interfaces:** `StagingAllocationService.allocate_photo(photo_id, additional_person_ids=()) -> AllocationResult`; `allocate_group(subcluster_id, person_id) -> list[AllocationResult]`.

- [ ] **Step 1: Write failing behavior tests.**

```python
def test_confirmed_person_gets_file_while_other_face_stays_pending(session, tmp_path):
    photo, nhung, pending = arrange_confirmed_nhung_pending_x(session, tmp_path)
    result = StagingAllocationService(session, tmp_path).allocate_photo(photo.photo_id)
    assert result.canonical_path == tmp_path / "Nhung" / "A.jpg"
    assert pending.resolution is None

def test_later_second_identity_copies_from_existing_canonical(session, tmp_path):
    photo, nhung, ha = arrange_photo_in_nhung(session, tmp_path)
    StagingAllocationService(session, tmp_path).allocate_photo(photo.photo_id, [ha.person_id])
    assert (tmp_path / "Nhung" / "A.jpg").is_file()
    assert (tmp_path / "Ha" / "A.jpg").is_file()
```

- [ ] **Step 2: Run `pytest backend/tests/test_staging_allocation_service.py -v`; expect FAIL.**
- [ ] **Step 3: Implement planner.**

```python
def allocate_photo(self, photo_id, additional_person_ids=()):
    people = self._confirmed_people(photo_id) | set(additional_person_ids)
    source = self.media.resolve_photo_source(photo_id)
    if source.path is None:
        return AllocationResult.failed(photo_id, "replacement_pending")
    folders = self._person_folders(people) or [self.output_dir / "Unknown"]
    canonical = self._preserve_or_move_canonical(photo_id, source.path, folders[0])
    copies = tuple(self._ensure_copy(canonical, folder) for folder in folders[1:])
    return AllocationResult(photo_id, canonical, copies, people, None)
```

Refactor scan organization and all staging resolutions to use this planner. Its confirmed-person query unions active face-subcluster memberships with `PhotoIdentityAssignment` rows. Low-quality, unidentified group, bulk-import, split, and merge resolutions each attach identities first, then allocate every affected distinct photo. A body-hint assign/create inserts a `PhotoIdentityAssignment(evidence_type="body_hint", assignment_method="user_confirmed")`, then allocates its photo; it must not modify face recognition data. Dismiss never calls the planner. Fix bulk-import creation so it cannot silently resolve without assigning its subcluster.

- [ ] **Step 4: Change force rescan from deleting unresolved items to remapping them; otherwise add `scan_result_changed`.**
- [ ] **Step 5: Run `pytest backend/tests/test_staging_allocation_service.py backend/tests/test_grpc_staging.py backend/tests/test_ingestion_service.py -v`; expect PASS.**
- [ ] **Step 6: Run `detect_changes`, then commit `feat: unify staging identity allocation`.**

### Task 4: Typed Staging gRPC, filters, and replacement endpoints

**Files:**
- Modify: `backend/facevault/service/photomgmt.proto`
- Modify: `backend/facevault/service/grpc_server.py`
- Modify: `frontend/Services/IGrpcService.cs`
- Modify: `frontend/Services/GrpcService.cs`
- Test: `backend/tests/test_grpc_staging.py`
- Test: `frontend.Tests/Services/GrpcServiceTests.cs`

**Interfaces:** `GetStagingRequest.tags`, `tag_mode`, and `source_state`; typed `StagingItem` response fields; `CheckStagingReplacement` and `AttachStagingReplacement` RPCs.

- [ ] **Step 1: Write failing contract tests.**

```python
def test_get_staging_filters_tags_with_and_or_and_stable_order(grpc_server, items):
    both = list(grpc_server.GetStagingItems(GetStagingRequest(
        tags=["unidentified", "missing_source"], tag_mode="and", limit=50)))
    either = list(grpc_server.GetStagingItems(GetStagingRequest(
        tags=["unidentified", "missing_source"], tag_mode="or", limit=50)))
    assert [item.id for item in both] == [items.both.id]
    assert {item.id for item in either} == {items.unidentified.id, items.missing.id, items.both.id}
```

- [ ] **Step 2: Run `pytest backend/tests/test_grpc_staging.py -v`; expect FAIL because contract fields/RPCs are absent.**
- [ ] **Step 3: Extend the proto and regenerate client code via the normal frontend build.**

```proto
message GetStagingRequest {
  int32 limit = 1;
  int32 offset = 2;
  string filter_type = 3;
  repeated string tags = 4;
  string tag_mode = 5;      // and | or
  string source_state = 6;
}
message StagingItem {
  int32 id = 1;
  string item_type = 2;
  string payload_json = 3;
  string created_at = 4;
  int32 photo_id = 5;
  int32 representative_face_id = 6;
  string preview_path = 7;
  string source_state = 8;
  repeated string tags = 9;
  string review_state = 10;
}
rpc CheckStagingReplacement(StagingReplacementRequest) returns (StagingReplacementCheck);
rpc AttachStagingReplacement(AttachStagingReplacementRequest) returns (ActionResponse);
```

- [ ] **Step 4: Implement listing and resolve rules.**

Order unresolved cases by `created_at, staging_id`; validate tag mode; apply AND/OR to decoded system tags; page from the requested offset. Return cached `preview_path`, structured source state, and tags. A resolution that requires unavailable source returns `replacement_pending` without resolving/removing the case.

- [ ] **Step 5: Implement replacement check/attach in backend and the two frontend service methods.**
- [ ] **Step 6: Run `pytest backend/tests/test_grpc_staging.py -v` and `dotnet test frontend.Tests/FaceVault.Tests.csproj --no-restore --filter "FullyQualifiedName~GrpcServiceTests"`; expect PASS.**
- [ ] **Step 7: Run `detect_changes`, then commit `feat: expose recoverable staging API`.**

### Task 5: Staging identity-review UI

**Files:**
- Modify: `frontend/Views/StagingPage.xaml`
- Modify: `frontend/Views/StagingPage.xaml.cs`
- Modify: `frontend/Services/StagingPreview.cs`
- Modify: `frontend/Services/StagingResolutionPolicy.cs`
- Create: `frontend/Services/StagingFilterPolicy.cs`
- Test: `frontend.Tests/Services/StagingPreviewTests.cs`
- Test: `frontend.Tests/Services/StagingResolutionPolicyTests.cs`
- Test: `frontend.Tests/Services/StagingFilterPolicyTests.cs`

**Interfaces:** `StagingFilterPolicy.BuildRequest(tags, useOr, sourceState, offset)`; replacement picker invokes Task-4 client calls.

- [ ] **Step 1: Write failing frontend policy tests.**

```csharp
[Fact]
public void BuildRequest_uses_and_mode_for_multiple_system_tags()
{
    var request = StagingFilterPolicy.BuildRequest(
        new[] { "unidentified", "missing_source" }, useOr: false, sourceState: "", offset: 0);
    Assert.Equal("and", request.TagMode);
    Assert.Equal(new[] { "unidentified", "missing_source" }, request.Tags);
}

[Fact]
public void FailureMessage_explains_replacement_pending()
{
    var text = StagingResolutionPolicy.FailureMessage(
        new ActionResponse { Success = false, Message = "replacement_pending" });
    Assert.Contains("provide a source", text, StringComparison.OrdinalIgnoreCase);
}
```

- [ ] **Step 2: Run `dotnet test frontend.Tests/FaceVault.Tests.csproj --no-restore --filter "FullyQualifiedName~Staging"`; expect FAIL.**
- [ ] **Step 3: Render typed cards.**

Use `item.PreviewPath` instead of `payload_json.preview_path`; show non-editable chips for tags and exact states `missing`, `replacement_pending`, `data_error`, and `scan_result_changed`. Dismiss remains available and clearly says it only closes the identity decision.

- [ ] **Step 4: Add controls.**

Add multi-select system-tag filtering, source-state filtering, an AND/OR selector, deterministic Load more paging, and a `Provide source` action for unavailable source. The picker checks similarity, shows distance, requires explicit confirmation only in the review band, then attaches the source. Do not add profile or user-authored tags.

- [ ] **Step 5: Run `dotnet test frontend.Tests/FaceVault.Tests.csproj --no-restore` and `dotnet build frontend/FaceVault.csproj --no-restore`; expect all tests PASS and zero build errors.**
- [ ] **Step 6: Run `detect_changes`, then commit `feat: add staging identity review controls`.**

### Task 6: Migration, rescan, and release regression verification

**Files:**
- Modify: `backend/tests/test_end_to_end_spec.py`
- Modify: `backend/tests/test_grpc_staging.py`
- Modify: `backend/tests/test_ingestion_service.py`
- Modify: `frontend.Tests/Services/GrpcServiceTests.cs`
- Modify: `docs/superpowers/specs/2026-07-16-staging-identity-workflow-design.md`

**Interfaces:** verifies all contracts from Tasks 1-5 without introducing a second source/media/allocation path.

- [ ] **Step 1: Write failing full-flow regressions.**

```python
def test_confirmed_nhung_receives_a_while_x_remains_pending(tmp_path, service):
    case = service.ingest_photo_with_faces("A.jpg", confirmed="Nhung", unresolved="X")
    assert (tmp_path / "Nhung" / "A.jpg").is_file()
    assert case.resolution is None and case.source_state == "available"

def test_force_rescan_marks_unmappable_case_without_deleting_it(service):
    case = service.create_unresolved_case()
    service.force_rescan(case.photo_id, faces=[])
    stored = service.session.get(StagingItem, case.staging_id)
    assert stored.resolution is None
    assert "scan_result_changed" in json.loads(stored.tags_json)
```

- [ ] **Step 2: Run `pytest backend/tests/test_end_to_end_spec.py backend/tests/test_grpc_staging.py backend/tests/test_ingestion_service.py -v`; expect failures until final integration is complete.**
- [ ] **Step 3: Fix only integration gaps revealed by those tests, retaining the Task-2/Task-3 service boundaries.**
- [ ] **Step 4: Run the full verification suite.**

Run: `pytest backend/tests -q`  
Run: `dotnet test frontend.Tests/FaceVault.Tests.csproj --no-restore`  
Run: `dotnet build frontend/FaceVault.csproj --no-restore`  
Expected: backend and frontend tests PASS; build exits `0`.

- [ ] **Step 5: Run `mcp__gitnexus__detect_changes({"repo":"facevault","scope":"all"})`; investigate any changed process outside Staging/media/allocation, ingestion/rescan, protobuf, and Staging UI.**
- [ ] **Step 6: Commit:** `git add backend/tests/test_end_to_end_spec.py backend/tests/test_grpc_staging.py backend/tests/test_ingestion_service.py frontend.Tests/Services/GrpcServiceTests.cs docs/superpowers/specs/2026-07-16-staging-identity-workflow-design.md && git commit -m "test: cover staging identity workflow"`.

## Plan self-review

- All approved requirements map to tasks: immediate confirmed allocation (Task 3), persistent previews/recovery (Task 2), group allocation (Task 3), system tags AND/OR filter (Tasks 1, 4, 5), rescan preservation (Tasks 3, 6), and migration/audit behavior (Tasks 1, 2, 4, 6).
- Types introduced in Tasks 1-4 are named consistently in later tasks.
- No task permits automatic dismissal, user tags, or profile management inside Staging.
