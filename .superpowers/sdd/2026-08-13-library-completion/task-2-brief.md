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

