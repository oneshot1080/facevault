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

