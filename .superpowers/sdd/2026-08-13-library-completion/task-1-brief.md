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

