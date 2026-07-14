# Staging Review Cards Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the Staging Area into an image-led, actionable review queue and add refinement-backed `suggested_split` items.

**Architecture:** The backend continues to store extensible staging payload JSON but enriches each streamed item with a previewable image path and resolves each supported action explicitly. A small C# view-model translates payloads into per-type cards; the page dispatches only supported operations. Low-quality faces are assigned as manual folder copies and never receive an embedding or alter a subcluster's centroid, exemplars, thresholds, or statistics.

**Tech Stack:** Python 3, SQLAlchemy, gRPC/protobuf, pytest, WinUI 3/C#, xUnit.

## Global Constraints

- Keep the persisted low-quality staging type exactly `uncertain_face`; do not introduce `low_quality`.
- Copy, never move, a manually assigned source photo to `output_dir/<safe-person-name>/` because one photo can contain multiple people.
- A low-quality face must not create an embedding or contribute to a subcluster centroid, exemplars, member count, or intra-cluster statistics.
- Run GitNexus upstream impact analysis before modifying each production symbol; warn and stop for HIGH or CRITICAL risk.
- Preserve unrelated dirty workspace changes and generated artifacts.

---

### Task 1: Generate deterministic refinement split suggestions

**Files:**
- Modify: `backend/facevault/core/refinement_suggester.py`
- Modify: `backend/tests/test_refinement_suggester.py`

**Interfaces:**
- Consumes: `process_refinement_suggestions(uow, proposed_clusters: list[set[int]])`.
- Produces: unresolved `StagingItem(item_type="suggested_split")` with `person_id`, `source_subcluster_id`, and `proposed_face_ids`.

- [ ] **Step 1: Write the failing test**

```python
def test_suggests_split_when_one_person_is_partitioned_into_two_clusters(session_factory):
    # person 1 owns faces 1..4 in one active subcluster.
    # Refinement separates them into {1, 2} and {3, 4}.
    process_refinement_suggestions(uow, proposed_clusters=[{1, 2}, {3, 4}])
    items = session.query(StagingItem).filter_by(item_type="suggested_split").all()
    assert len(items) == 1
    payload = json.loads(items[0].payload_json)
    assert payload == {
        "person_id": 1,
        "source_subcluster_id": 10,
        "proposed_clusters": [[1, 2], [3, 4]],
    }
```

- [ ] **Step 2: Run test to verify it fails**

Run: `conda run -n gpu-envs pytest backend/tests/test_refinement_suggester.py::test_suggests_split_when_one_person_is_partitioned_into_two_clusters -v`

Expected: FAIL because no `suggested_split` item is created.

- [ ] **Step 3: Write the minimal implementation**

```python
def _stage_person_splits(uow, proposed_clusters):
    clusters_by_person: dict[tuple[int, int], list[list[int]]] = {}
    for cluster in proposed_clusters:
        if len(cluster) < 2:
            continue
        memberships = uow.session.query(SubclusterMember).filter(
            SubclusterMember.face_id.in_(sorted(cluster))
        ).all()
        for membership in memberships:
            subcluster = uow.session.get(Subcluster, membership.subcluster_id)
            if subcluster and subcluster.person_id is not None:
                clusters_by_person.setdefault(
                    (subcluster.person_id, subcluster.subcluster_id), []
                ).append(sorted(cluster))
    for (person_id, subcluster_id), clusters in clusters_by_person.items():
        unique_clusters = sorted({tuple(cluster) for cluster in clusters})
        if len(unique_clusters) >= 2:
            payload = {"person_id": person_id, "source_subcluster_id": subcluster_id,
                       "proposed_clusters": [list(cluster) for cluster in unique_clusters]}
            _add_if_missing(uow, "suggested_split", payload)
```

Call `_stage_person_splits` from `process_refinement_suggestions` after merge processing and use a canonical payload comparison in `_add_if_missing` to avoid duplicate unresolved suggestions.

- [ ] **Step 4: Run focused tests**

Run: `conda run -n gpu-envs pytest backend/tests/test_refinement_suggester.py -v`

Expected: PASS.

### Task 2: Expose staging preview data and safe low-quality assignment

**Files:**
- Modify: `backend/facevault/service/photomgmt.proto`
- Regenerate: `backend/facevault/service/photomgmt_pb2.py`, `backend/facevault/service/photomgmt_pb2_grpc.py`, `frontend/Protos/Photomgmt.cs`, `frontend/Protos/PhotomgmtGrpc.cs`
- Modify: `backend/facevault/service/grpc_server.py`
- Modify: `backend/tests/test_grpc_staging.py`

**Interfaces:**
- `StagingItem` adds `string preview_path = 5` and `string summary_json = 6`.
- `ResolveStagingItems` accepts `assign:<person-id>`, `create:<display-name>`, `accepted`, `rejected`, and `ignored`.
- `assign`/`create` for a low-quality `uncertain_face` copies the source photo and logs the action without adding a `SubclusterMember` or embedding.

- [ ] **Step 1: Write failing gRPC tests**

```python
def test_staging_item_exposes_preview_path_and_uncertain_summary(grpc_server, seeded_uncertain_face):
    item = next(grpc_server.GetStagingItems(photomgmt_pb2.GetStagingRequest(filter_type="uncertain_face")))
    assert item.preview_path == seeded_uncertain_face.photo.file_path
    assert json.loads(item.summary_json)["reason"] == "low_quality_face"

def test_assign_low_quality_face_copies_photo_without_mutating_cluster(grpc_server, configured_output_dir, seeded_uncertain_face, person):
    response = grpc_server.ResolveStagingItems(photomgmt_pb2.ResolveRequest(
        staging_ids=[seeded_uncertain_face.staging_id], resolution=f"assign:{person.person_id}"))
    assert response.success
    assert (configured_output_dir / person.display_name / seeded_uncertain_face.photo.name).exists()
    assert no_embedding_or_subcluster_member_was_added(seeded_uncertain_face.face_id)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `conda run -n gpu-envs pytest backend/tests/test_grpc_staging.py -v`

Expected: FAIL because protobuf fields and low-quality copy behavior do not exist.

- [ ] **Step 3: Implement the contract and resolver helpers**

```python
def _staging_display_data(session, item):
    payload = json.loads(item.payload_json)
    photo = session.get(Photo, payload.get("photo_id"))
    return (photo.file_path if photo else "", json.dumps({
        "reason": "low_quality_face" if item.item_type == "uncertain_face" and "quality_score" in payload else item.item_type,
        **payload,
    }))

def _copy_low_quality_photo(session, face_id, person):
    face = session.get(Face, face_id)
    photo = session.get(Photo, face.photo_id) if face else None
    if photo is None or not Path(photo.file_path).is_file():
        raise ValueError("Source photo is unavailable")
    output_dir = Path(Config(session).get("output_dir") or Path.home() / ".facevault" / "organized")
    destination = output_dir / _safe_folder_name(person.display_name) / Path(photo.file_path).name
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(photo.file_path, _unique_destination(destination))
```

For `create:<name>`, create the active `Person`, then invoke the same helper. For `assign:<id>`, validate the active target person then invoke it. Store `assigned_person_id` and copied path in the staging payload's resolution audit data; do not create a new face/embedding/subcluster/member.

- [ ] **Step 4: Regenerate protobuf clients and run focused tests**

Run: `conda run -n gpu-envs python -m grpc_tools.protoc -I backend/facevault/service --python_out=backend/facevault/service --grpc_python_out=backend/facevault/service backend/facevault/service/photomgmt.proto`

Run: `dotnet build frontend/FaceVault.csproj`

Run: `conda run -n gpu-envs pytest backend/tests/test_grpc_staging.py -v`

Expected: build succeeds and tests PASS.

### Task 3: Add type-specific staging card view models and UI actions

**Files:**
- Create: `frontend/ViewModels/StagingItemViewModel.cs`
- Modify: `frontend/Views/StagingPage.xaml`
- Modify: `frontend/Views/StagingPage.xaml.cs`
- Modify: `frontend/Services/IGrpcService.cs`
- Modify: `frontend/Services/GrpcService.cs`
- Modify: `frontend.tests/FaceVault.Tests.csproj`
- Create: `frontend.tests/ViewModels/StagingItemViewModelTests.cs`

**Interfaces:**
- `StagingItemViewModel(StagingItem item)` exposes `Title`, `Description`, `MetricText`, `PreviewPath`, `PrimaryAction`, `SecondaryAction`, `SupportsPersonAssignment`, and typed IDs parsed from `SummaryJson` / `PayloadJson`.
- `StagingPage` loads `PersonItem` choices before displaying assign/create dialogs.

- [ ] **Step 1: Write failing view-model tests**

```csharp
[Fact]
public void UncertainFace_uses_low_quality_copy_and_assign_copy()
{
    var item = new StagingItem { ItemType = "uncertain_face", SummaryJson = "{\"quality_score\":0.12,\"reason\":\"low_quality_face\"}" };
    var viewModel = new StagingItemViewModel(item);
    viewModel.Title.Should().Be("Low-quality face needs a person");
    viewModel.PrimaryAction.Should().Be("Assign person");
    viewModel.SecondaryAction.Should().Be("Create person");
}

[Fact]
public void MergeSuggestion_exposes_merge_action()
{
    var viewModel = new StagingItemViewModel(new StagingItem { ItemType = "suggested_person_merge" });
    viewModel.PrimaryAction.Should().Be("Review merge");
}
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `dotnet test frontend.tests/FaceVault.Tests.csproj --filter StagingItemViewModelTests`

Expected: FAIL because `StagingItemViewModel` does not exist.

- [ ] **Step 3: Implement cards and dialogs**

```csharp
public string Title => ItemType switch
{
    "uncertain_face" => IsLowQuality ? "Low-quality face needs a person" : "Face match needs review",
    "body_hint" => "Body-context identity hint",
    "suggested_person_merge" => "Possible duplicate people",
    "suggested_split" => "One person may contain separate identities",
    "bulk_import_onboarding" => "Imported face cluster needs a person",
    _ => "Review item",
};
```

Replace the raw JSON text card with an image `Image` bound to `PreviewPath`, explanatory text and metric chips, plus per-type buttons. Use a `ContentDialog` with a `ComboBox` of loaded active people for Assign and a `TextBox` for Create. Resolve `uncertain_face` using `assign:<id>` or `create:<name>`. Resolve merge using the existing composite-action preview/apply flow; show split as a safe review card with confirm/ignore until a dedicated split mutation is implemented. Resolve `body_hint` and bulk import with clear confirm/ignore actions.

- [ ] **Step 4: Run frontend tests and build**

Run: `dotnet test frontend.tests/FaceVault.Tests.csproj`

Run: `dotnet build frontend/FaceVault.csproj`

Expected: all tests PASS and build succeeds.

### Task 4: Verify the full staging contract

**Files:**
- Modify: `backend/tests/test_end_to_end_spec.py` only if its staging contract needs the new `suggested_split` assertion.

- [ ] **Step 1: Run backend regression suite**

Run: `conda run -n gpu-envs pytest backend/tests -q`

Expected: all existing and new backend tests PASS.

- [ ] **Step 2: Run frontend regression suite and build**

Run: `dotnet test frontend.tests/FaceVault.Tests.csproj`

Run: `dotnet build frontend/FaceVault.csproj`

Expected: all frontend tests PASS and build succeeds.

- [ ] **Step 3: Inspect affected graph scope**

Run GitNexus `detect_changes({scope: "compare", base_ref: "master"})` and confirm only staging, refinement, gRPC, and view-model flows changed.

- [ ] **Step 4: Commit only intentional source, tests, generated protobuf, and plan files**

```powershell
git add docs/superpowers/plans/2026-07-14-staging-review-cards.md backend/facevault/core/refinement_suggester.py backend/facevault/service/photomgmt.proto backend/facevault/service/photomgmt_pb2.py backend/facevault/service/photomgmt_pb2_grpc.py backend/facevault/service/grpc_server.py backend/tests/test_refinement_suggester.py backend/tests/test_grpc_staging.py frontend/Protos/Photomgmt.cs frontend/Protos/PhotomgmtGrpc.cs frontend/Services/IGrpcService.cs frontend/Services/GrpcService.cs frontend/ViewModels/StagingItemViewModel.cs frontend/Views/StagingPage.xaml frontend/Views/StagingPage.xaml.cs frontend.tests/FaceVault.Tests.csproj frontend.tests/ViewModels/StagingItemViewModelTests.cs
git commit -m "feat: add actionable staging review cards"
```
