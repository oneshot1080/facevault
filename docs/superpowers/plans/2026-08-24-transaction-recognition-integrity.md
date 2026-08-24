# FaceVault Transaction and Recognition Integrity Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Prevent database/filesystem divergence, keep exemplar IDs aligned with vectors, and reject invalid or overlapping backend mutations.

**Architecture:** Extend the existing filesystem journal instead of adding a transaction framework. Represent exemplar selection as an explicit result containing the accepted/replaced index. Keep validation and the refinement lock at the shared backend boundary.

**Tech Stack:** Python 3.10, SQLAlchemy/SQLite, NumPy, gRPC, pytest.

**Spec:** `docs/superpowers/specs/2026-08-24-codebase-remediation-design.md`

## Global Constraints

- Complete `docs/superpowers/plans/2026-08-13-library-completion.md` first.
- Never overwrite a different hash or delete the last valid media copy.
- Journal filesystem intent before mutation and compensate after database failure.
- Exemplar IDs and vectors change at the same index in one transaction.
- Validate RPC mutation invariants before any ORM or filesystem mutation.
- Run upstream impact before production edits and `detect_changes()` before commits.

---

### Task 1: Retain unresolved filesystem conflicts

**Files:**
- Modify: `backend/facevault/core/filesystem_operation.py:14-137`
- Test: `backend/tests/test_staging_allocation_service.py`

**Interfaces:**
- Produces: `FilesystemOperation.conflict: str | None`.
- Produces: persisted `conflict` in `FilesystemOperationJournal.export()` and `reconcile_file()`.

- [ ] **Step 1: Run impact**

Run GitNexus upstream impact for `FilesystemOperation`, `FilesystemOperationJournal.rollback`, `FilesystemOperationJournal.reconcile_file`, and `FilesystemOperationJournal.export`. Current class-level risk is LOW with two direct dependents; stop if refreshed analysis becomes HIGH/CRITICAL.

- [ ] **Step 2: Add the failing conflict test**

```python
def test_reconcile_keeps_source_destination_conflict(tmp_path):
    source = tmp_path / "source.jpg"
    destination = tmp_path / "destination.jpg"
    source.write_bytes(b"source")
    destination.write_bytes(b"destination")
    path = tmp_path / ".journal.json"
    journal = FilesystemOperationJournal(path)
    journal.prepare(source, destination)

    FilesystemOperationJournal.reconcile_file(path)

    entries = json.loads(path.read_text(encoding="utf-8"))
    assert entries[0]["conflict"] == "source_and_destination_exist"
    assert source.read_bytes() == b"source"
    assert destination.read_bytes() == b"destination"
```

- [ ] **Step 3: Prove the current code loses the entry**

Run:

```powershell
cd backend
& 'C:\Users\Admin\miniconda3\envs\gpu_env\python.exe' -m pytest tests/test_staging_allocation_service.py -k source_destination_conflict -q --basetemp D:\tmp\pytest-facevault-journal
```

Expected: FAIL because `rollback()` clears the operation when both paths exist.

- [ ] **Step 4: Persist the conflict instead of clearing it**

Add `conflict: str | None = None` to `FilesystemOperation`. In `rollback()`, handle `source.exists() and destination.exists()` before the current early return:

```python
if source is not None and destination is not None and source.exists() and destination.exists():
    operation.conflict = "source_and_destination_exist"
    unresolved.append(operation)
    continue
```

Read and write `conflict` in `reconcile_file()` and `export()`. Clear it only after a later reconciliation successfully restores or a committed operation is explicitly removed.

- [ ] **Step 5: Run journal regression tests**

Run `pytest tests/test_staging_allocation_service.py -q --basetemp D:\tmp\pytest-facevault-journal`. Expected: PASS.

- [ ] **Step 6: Review and commit**

Run `detect_changes(scope:"all")`; expected scope is filesystem journal and allocation recovery tests. Commit:

```powershell
git add backend/facevault/core/filesystem_operation.py backend/tests/test_staging_allocation_service.py
git commit -m "fix: retain unresolved filesystem conflicts"
```

### Task 2: Make photo Undo and UndoBatch atomic

**Files:**
- Modify: `backend/facevault/core/undo_service.py:25-122`
- Modify: `backend/facevault/service/grpc_server.py:1070-1085,1373-1396`
- Test: `backend/tests/test_undo.py`
- Test: `backend/tests/test_grpc_spec.py`

**Interfaces:**
- Produces: `UndoService.undo_event_and_commit(event_id: int) -> UndoResult`.
- Produces: `UndoService.undo_batch_and_commit(batch_id: str) -> list[UndoResult]`.
- Uses the shared allocation journal at `<output_dir>/.facevault-allocation-journal.json`.

- [ ] **Step 1: Run impact**

Run upstream impact for `UndoService`, `UndoService._restore`, `PhotoManagementServicer.Undo`, and `PhotoManagementServicer.UndoBatch`. Current results are LOW; review direct RPC callers first.

- [ ] **Step 2: Add a failing commit-compensation test**

```python
def test_photo_undo_commit_failure_restores_managed_file(session, tmp_path, monkeypatch):
    original = tmp_path / "source.jpg"
    managed = tmp_path / "library" / "Alice" / "source.jpg"
    managed.parent.mkdir(parents=True)
    managed.write_bytes(b"managed")
    photo = Photo(file_path=str(managed), file_hash=sha256_file(managed), status="active")
    session.add(photo)
    session.flush()
    event = EventLog(
        event_type="photo_canonical_moved",
        actor="system",
        target_type="photo",
        target_id=photo.photo_id,
        before_state=json.dumps({"file_path": str(original)}),
        after_state=json.dumps({"file_path": str(managed)}),
        trigger_reason=json.dumps({"action": "move"}),
    )
    session.add(event)
    session.commit()
    service = UndoService(
        session,
        EventLogRepository(session),
        FilesystemOperationJournal(tmp_path / "library" / ".facevault-allocation-journal.json"),
    )
    monkeypatch.setattr(session, "commit", lambda: (_ for _ in ()).throw(RuntimeError("commit failed")))

    result = service.undo_event_and_commit(event.event_id)

    assert result.status == "database_error"
    assert managed.read_bytes() == b"managed"
    assert not original.exists()
```

Add a batch equivalent with two photo events and assert both files return to their managed paths when the single commit fails.

- [ ] **Step 3: Run the focused tests**

Run `pytest tests/test_undo.py -k "commit_failure" -q --basetemp D:\tmp\pytest-facevault-undo`. Expected: FAIL because the atomic methods do not exist.

- [ ] **Step 4: Add the journal to UndoService**

Extend the constructor with `journal: FilesystemOperationJournal | None = None`. Before moving a photo from `expected` to `original`, require a journal and call `prepare(expected, original)`. Add `undo_event_and_commit()` which:

```python
try:
    result = self.undo_event(event_id)
    if not result.restored:
        self.session.rollback()
        self.journal.rollback()
        return result
    self.session.commit()
    self.journal.mark_complete()
    return result
except Exception as exc:
    self.session.rollback()
    self.journal.rollback()
    return UndoResult(event_id, None, False, "database_error", str(exc))
```

Implement `undo_batch_and_commit()` as one transaction: collect the reversible events, apply them in reverse event order, commit once, mark complete once, and compensate every prepared move if any application or commit fails. Keep `undo_event()` as the mutation-only helper for unit tests and batch composition.

- [ ] **Step 5: Route both RPCs through the atomic methods**

Create the journal from `Config(session).output_dir / ".facevault-allocation-journal.json"`. Remove `session.commit()` and duplicate rollback ownership from the handlers; serialize the returned statuses exactly as today.

- [ ] **Step 6: Verify Undo behavior**

Run:

```powershell
cd backend
& 'C:\Users\Admin\miniconda3\envs\gpu_env\python.exe' -m pytest tests/test_undo.py tests/test_grpc_spec.py -q --basetemp D:\tmp\pytest-facevault-undo
```

Expected: missing files remain `filesystem_conflict`, repeated Undo remains `already_reverted`, and commit failures restore physical paths.

- [ ] **Step 7: Review and commit**

Run `detect_changes(scope:"all")`; expected scope is Undo, UndoBatch, journal, event log, and tests. Commit the four files with `git commit -m "fix: make undo filesystem transactions atomic"`.

### Task 3: Persist exemplar selection as paired IDs and vectors

**Files:**
- Modify: `backend/facevault/core/exemplars.py`
- Modify: `backend/facevault/core/assignment.py:48-73`
- Modify: `backend/facevault/service/grpc_server.py:946-1001`
- Test: `backend/tests/test_exemplars.py`
- Test: `backend/tests/test_assignment.py`
- Test: `backend/tests/test_grpc_persons.py`

**Interfaces:**
- Produces: `ExemplarUpdate(vectors: tuple[np.ndarray, ...], accepted: bool, index: int | None)`.
- Changes: `update_exemplars(...) -> ExemplarUpdate`.
- `index` is the appended/replaced position; `None` means the candidate was rejected.

- [ ] **Step 1: Run impact**

Run upstream impact for `update_exemplars`, `assign_face_to_subclusters`, and `PhotoManagementServicer.AddSample`. `assign_face_to_subclusters` and `AddSample` are currently LOW risk; use text search as well because GitNexus did not resolve `update_exemplars` in the prior index.

- [ ] **Step 2: Specify selection results with failing tests**

```python
def test_rejected_candidate_reports_no_index():
    unit = lambda index: np.eye(3, dtype=np.float32)[index]
    existing = [unit(0), unit(1), unit(2)]
    result = update_exemplars(existing, existing[0].copy(), max_exemplars=3)
    assert result.accepted is False
    assert result.index is None
    assert len(result.vectors) == 3

def test_diversity_replacement_reports_exact_index():
    existing = [np.array([1.0, 0.0]), np.array([0.99, 0.01]), np.array([0.0, 1.0])]
    candidate = np.array([0.7, 0.7])
    result = update_exemplars(existing, candidate, max_exemplars=3)
    assert result.accepted
    assert np.allclose(result.vectors[result.index], candidate)
```

- [ ] **Step 3: Run the focused exemplar tests**

Run `pytest tests/test_exemplars.py -q --basetemp D:\tmp\pytest-facevault-exemplars`. Expected: FAIL because the function returns a list.

- [ ] **Step 4: Return an explicit selection result**

Add the frozen dataclass and retain the current diversity algorithm. For an append, return the old length as `index`. For a replacement, retain the best index while evaluating candidates. Return `accepted=False, index=None` when no candidate improves diversity. Do not infer the index afterward by comparing floating-point arrays.

- [ ] **Step 5: Update both persistence callers**

In assignment and AddSample, load `exemplar_face_ids` and vectors in matching order, call `update_exemplars`, and apply the ID only at `result.index`:

```python
if update.accepted:
    if update.index == len(exemplar_ids):
        exemplar_ids.append(face_id)
    else:
        exemplar_ids[update.index] = face_id
subcluster.exemplar_face_ids = json.dumps(exemplar_ids)
vectors = list(update.vectors)
```

Compute centroid, `intra_mean`, and `intra_std` from `vectors`. A rejected candidate still becomes a member but does not become an exemplar.

- [ ] **Step 6: Verify assignment and sample flows**

Add assertions that persisted IDs identify the same embeddings used for statistics after append, rejection, and a nonzero-index replacement. Run `pytest tests/test_exemplars.py tests/test_assignment.py tests/test_grpc_persons.py -q --basetemp D:\tmp\pytest-facevault-exemplars`. Expected: PASS.

- [ ] **Step 7: Review and commit**

Run `detect_changes(scope:"all")`; expected scope is exemplar selection, auto-assignment, AddSample, and their tests. Commit with `git commit -m "fix: keep exemplar ids aligned with vectors"`.

### Task 4: Enforce backend mutation invariants

**Files:**
- Modify: `backend/facevault/service/grpc_server.py:723-768,1537-1551`
- Test: `backend/tests/test_grpc_persons.py`
- Test: `backend/tests/test_grpc_spec.py`

**Interfaces:**
- Merge rejects identical, missing, or inactive source/target people.
- Folder updates call `Config.set(..., commit=False)` twice and `session.commit()` once.

- [ ] **Step 1: Run impact**

Run upstream impact for `MergePersons` and `UpdateFolders`. Both are currently LOW risk; review `ApplyCompositeAction` as the direct MergePersons caller.

- [ ] **Step 2: Add failing RPC tests**

```python
@pytest.mark.parametrize("source_status,target_status", [("merged", "active"), ("active", "deleted")])
def test_merge_rejects_inactive_people(grpc_client, source_status, target_status):
    session = get_session()
    source = Person(display_name="Source", status=source_status)
    target = Person(display_name="Target", status=target_status)
    session.add_all([source, target])
    session.commit()
    response = grpc_client.MergePersons(MergeRequest(source_person_id=source.person_id, target_person_id=target.person_id))
    session.close()
    assert not response.success

def test_merge_rejects_same_person_without_mutation(grpc_client):
    session = get_session()
    person = Person(display_name="Same", status="active")
    session.add(person)
    session.commit()
    person_id = person.person_id
    session.close()
    response = grpc_client.MergePersons(MergeRequest(source_person_id=person_id, target_person_id=person_id))
    assert not response.success
    session = get_session()
    assert session.get(Person, person_id).status == "active"
    session.close()
```

Add an UpdateFolders test that forces the second `Config.set` to raise and asserts neither value changes.

- [ ] **Step 3: Run focused tests and observe mutation**

Run `pytest tests/test_grpc_persons.py tests/test_grpc_spec.py -k "merge_rejects or folders_atomic" -q --basetemp D:\tmp\pytest-facevault-rpc`. Expected: FAIL.

- [ ] **Step 4: Validate before mutation and commit folders once**

Return `ActionResponse(success=False, message="Source and target must be distinct active people")` unless both people exist, differ, and have `status == "active"`. In UpdateFolders, validate both lists, call both `cfg.set(..., commit=False)`, then `session.commit()`; add `except` rollback and return a failed response.

- [ ] **Step 5: Run RPC regression tests**

Run `pytest tests/test_grpc_persons.py tests/test_grpc_spec.py tests/test_config.py -q --basetemp D:\tmp\pytest-facevault-rpc`. Expected: PASS.

- [ ] **Step 6: Review and commit**

Run `detect_changes(scope:"all")`, then commit the handler and tests with `git commit -m "fix: enforce backend mutation invariants"`.

### Task 5: Serialize manual and scheduled refinement

**Files:**
- Modify: `backend/facevault/core/refinement_scheduler_runner.py`
- Modify: `backend/facevault/service/grpc_server.py:324-340,1316-1364`
- Test: `backend/tests/test_refinement_scheduler_runner.py`
- Test: `backend/tests/test_grpc_spec.py`

**Interfaces:**
- Produces: one process-wide `threading.Lock` passed to both scheduler and servicer.
- A concurrent manual trigger returns one finished update with `status_message="Refinement already running"`.

- [ ] **Step 1: Run impact**

Run upstream impact for `RefinementSchedulerRunner.run_once`, `PhotoManagementServicer.__init__`, and `TriggerRefinement`. Current TriggerRefinement risk is LOW.

- [ ] **Step 2: Add a failing concurrency test**

Use a blocking fake `RefinementService.run`. Start scheduled `run_once()` on a thread, invoke TriggerRefinement while it is blocked, and assert the manual call returns `Refinement already running` without a second service invocation.

- [ ] **Step 3: Run focused refinement tests**

Run `pytest tests/test_refinement_scheduler_runner.py tests/test_grpc_spec.py -k "already_running or single_flight" -q --basetemp D:\tmp\pytest-facevault-refinement`. Expected: FAIL because the scheduler releases `_run_lock` before `service.run()` and the handler uses another service.

- [ ] **Step 4: Hold one lock for the complete job**

Create one lock in `serve()`, pass it to `PhotoManagementServicer(refinement_lock=lock)` and `RefinementSchedulerRunner(..., run_lock=lock)`. Both paths acquire non-blocking immediately before candidate collection and release in `finally` after `service.run()` or failure. Do not add a queue or worker framework.

- [ ] **Step 5: Run all refinement tests**

Run `pytest tests/test_refinement_*.py tests/test_grpc_spec.py -q --basetemp D:\tmp\pytest-facevault-refinement`. Expected: PASS.

- [ ] **Step 6: Review and commit**

Run `detect_changes(scope:"all")`; expected scope is refinement scheduler, manual RPC, background job, and tests. Commit with `git commit -m "fix: serialize refinement jobs"`.

### Task 6: Stop null-primary-key staging lookups

**Files:**
- Modify: `backend/facevault/service/grpc_server.py:149-180`
- Test: `backend/tests/test_grpc_staging.py`

**Interfaces:**
- `_staging_payload_for_display()` calls `Session.get(Photo, value)` only when `value` is a non-null photo ID.

- [ ] **Step 1: Run impact**

Run upstream impact for `_staging_payload_for_display`. Review GetStagingItems as its direct RPC flow.

- [ ] **Step 2: Add a failing no-warning test**

Create a StagingItem payload with neither a usable face ID nor `photo_id`, call
GetStagingItems under `warnings.simplefilter("error", SAWarning)`, and assert it
returns a preview-unavailable item instead of raising SQLAlchemy's null-primary-
key warning.

- [ ] **Step 3: Run the focused test**

Run `pytest tests/test_grpc_staging.py -k null_photo_id -q --basetemp D:\tmp\pytest-facevault-staging`. Expected: FAIL with `SAWarning` from `session.get(Photo, None)`.

- [ ] **Step 4: Guard the lookup once**

Store `photo_id = payload.get("photo_id")` and use
`session.get(Photo, photo_id) if photo_id is not None else None`. Preserve the
suggested-person-merge fallback.

- [ ] **Step 5: Verify and commit**

Run `pytest tests/test_grpc_staging.py -q --basetemp D:\tmp\pytest-facevault-staging`, then `detect_changes(scope:"all")`. Commit with `git commit -m "fix: avoid null staging lookups"`.

## Plan Self-Review

- Journal conflicts remain recoverable, and Undo compensates database commit failure.
- Every exemplar caller consumes the explicit accepted/index result.
- RPC validation occurs before mutation.
- The refinement lock covers the actual job, not only candidate collection.
- Staging payloads never call SQLAlchemy with a null primary key.
- No new transaction manager, queue, or recognition abstraction is introduced.
