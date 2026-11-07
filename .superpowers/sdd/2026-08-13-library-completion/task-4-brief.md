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

