# FaceVault Desktop Release Repair Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:executing-plans` to implement this plan task by task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the desktop release start one supported local backend from a self-contained build, expose only settings and tools that work, and remove the obsolete watcher path.

**Architecture:** The WinUI executable starts a bundled PyInstaller backend when present and uses an explicit interpreter only for developer runs. The backend remains the existing authenticated loopback HTTP process. Unsupported automatic watching, script launching, and unconnected tuning controls are deleted rather than rebuilt; versioned migrations become the single schema-upgrade path.

**Tech Stack:** Python 3.10+, pip, PyInstaller, existing Click/SQLAlchemy/recognition stack, PowerShell, .NET 8/WinUI, pytest, xUnit.

**Spec:** `docs/superpowers/specs/2026-08-24-codebase-remediation-design.md` and `docs/superpowers/specs/2026-09-04-local-http-transport-design.md`

## Global Constraints

- Keep one authenticated loopback HTTP backend; do not add a Windows service, watcher, second RPC transport, or a second package manager.
- The release launcher may not reference `C:\\Users\\Admin`, Conda, a source-tree-relative backend, or a developer-only Python path.
- The release contains the backend executable and its runtime dependencies; the source checkout still supports an explicit `FACEVAULT_PYTHON_PATH` developer override.
- Settings shown by WinUI must be accepted by `PATCH /config` and must alter real backend behavior; delete controls that fail either test.
- Do not remove scan, manual staging resolution, persons, library management, or the local HTTP API.
- Tests use temporary paths/databases only. Do not access the real photo library.
- Run upstream GitNexus impact before every production-symbol edit. If unavailable, record the failed call and use a scoped Git/source review; run `detect_changes()` before each commit.

---

### Task 1: Declare and lock the backend runtime

**Files:**
- Modify: `backend/pyproject.toml`
- Create: `backend/requirements.lock`
- Create: `backend/tests/test_dependency_manifest.py`

**Interfaces:**
- `[project].dependencies` lists every direct non-stdlib import used by the supported HTTP backend.
- `[project.optional-dependencies].dev` contains pytest and PyInstaller.
- `requirements.lock` is a `pip`-installable exact Windows resolution without editable/local paths.

- [ ] **Step 1: Write the failing dependency contract.**

```python
def test_supported_runtime_imports_are_declared():
    project = tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    declared = {item.split(";", 1)[0].split("=", 1)[0].split("<", 1)[0].lower()
                for item in project["dependencies"]}
    assert {"click", "sqlalchemy", "numpy", "pillow", "opencv-python",
            "onnxruntime-directml", "insightface", "ultralytics", "sqlite-vec"} <= declared
```

Add assertions that the dev extra declares `pytest` and `pyinstaller`, and every non-comment line in `requirements.lock` uses an exact `package==version` pin (environment markers allowed).

- [ ] **Step 2: Run the test and confirm red.**

Run: `python -m pytest backend/tests/test_dependency_manifest.py -q --basetemp D:\\tmp\\facevault-deps`

Expected: failure because dependencies, dev extra, and lock file are absent.

- [ ] **Step 3: Add only the supported dependencies.**

Use versions proven by `C:\\Users\\Admin\\miniconda3\\envs\\gpu_env\\python.exe`: Click 8.4.2, SQLAlchemy 2.0.51, NumPy 1.26.4, Pillow 12.3.0, OpenCV 5.0.0.93, ONNX Runtime DirectML 1.23.0, InsightFace 1.0.1, Ultralytics 8.4.93, Rich 15.0.0, Textual 8.2.8, scikit-learn 1.7.2, and sqlite-vec. Do not retain `watchdog`, `pywin32`, gRPC, or protobuf because their corresponding runtime paths are removed.

- [ ] **Step 4: Create the exact lock in an empty temporary environment.**

```powershell
$envDir = Join-Path $env:TEMP 'facevault-lock'
py -3.10 -m venv $envDir
& "$envDir\Scripts\python.exe" -m pip install --upgrade pip
& "$envDir\Scripts\python.exe" -m pip install ".[dev]"
& "$envDir\Scripts\python.exe" -m pip freeze --exclude-editable |
    Sort-Object | Set-Content -Encoding utf8 backend/requirements.lock
```

Review the generated lock: it must not contain local paths, editable requirements, or unrelated packages.

- [ ] **Step 5: Verify green.**

Create a second empty venv, install `-r backend/requirements.lock`, run `pip check`, then rerun the focused manifest test.

### Task 2: Bundle and resolve one backend launcher

**Files:**
- Modify: `build.ps1`
- Modify: `frontend/Services/BackendStartupCoordinator.cs`
- Modify: `frontend/App.xaml.cs`
- Create: `frontend.tests/Services/BackendRuntimeResolutionTests.cs`
- Modify: `frontend.tests/FaceVault.Tests.csproj`

**Interfaces:**
- `BackendRuntimeResolution.Resolve(appBaseDirectory, pythonOverride)` returns either the packaged `backend/facevault-backend.exe` with no Python interpreter, or a source backend directory plus explicit Python executable.
- Release output contains `backend/facevault-backend.exe` and all PyInstaller support files.
- `CreateProcessStartInfo` starts `facevault-backend.exe run-http` in packaged mode and `python -m facevault.main run-http` in source mode, always setting the token and parent PID.

- [ ] **Step 1: Write failing resolver tests.**

```csharp
[Fact]
public void Resolve_PrefersPackagedBackendExecutable()
{
    var app = CreateAppDirectoryWith("backend", "facevault-backend.exe");
    var runtime = BackendRuntimeResolution.Resolve(app, pythonOverride: null);
    runtime.Executable.Should().EndWith(Path.Combine("backend", "facevault-backend.exe"));
    runtime.IsPackaged.Should().BeTrue();
}

[Fact]
public void Resolve_UsesExplicitPythonOnlyForSourceCheckout()
{
    var root = CreateSourceCheckout();
    var runtime = BackendRuntimeResolution.Resolve(Path.Combine(root, "frontend", "bin"), @"D:\\Python\\python.exe");
    runtime.Executable.Should().Be(@"D:\\Python\\python.exe");
    runtime.WorkingDirectory.Should().Be(Path.Combine(root, "backend"));
    runtime.IsPackaged.Should().BeFalse();
}
```

Add a source-contract assertion that `BackendStartupCoordinator.cs` contains neither `miniconda` nor `C:\\Users\\Admin`.

- [ ] **Step 2: Run the focused xUnit test and confirm red.**

Run: `dotnet test frontend.tests/FaceVault.Tests.csproj --filter FullyQualifiedName~BackendRuntimeResolutionTests --no-restore`

Expected: compilation failure because `BackendRuntimeResolution` does not exist.

- [ ] **Step 3: Implement filesystem-only resolution.**

Create a small immutable record and resolver. Check `AppContext.BaseDirectory/backend/facevault-backend.exe` first. If absent, search ancestor directories for `backend/pyproject.toml`; accept only `FACEVAULT_PYTHON_PATH` or `python.exe` for that source mode. Throw `FileNotFoundException` with an actionable message when neither layout exists. Do not query Conda, the registry, or a hard-coded administrator path.

- [ ] **Step 4: Build the packaged backend.**

Extend `build.ps1` to install `backend/requirements.lock` into the selected build interpreter, run:

```powershell
python -m PyInstaller --noconfirm --clean --onedir --name facevault-backend `
  --paths backend --collect-all insightface --collect-all onnxruntime `
  --collect-all sqlite_vec backend/facevault/main.py
```

Then copy `dist/facevault-backend` into the frontend release output as `backend`. Fail the build if `backend/facevault-backend.exe` is not present. No venv copy is permitted because Windows virtual environments are not relocatable runtimes.

- [ ] **Step 5: Verify green.**

Run the focused xUnit tests, `dotnet build frontend/FaceVault.csproj -c Release -r win-x64`, and execute the packaged backend with a temporary launch token until its readiness JSON reports a loopback port.

### Task 3: Make the Settings page truthful

**Files:**
- Modify: `frontend/Views/SettingsPage.xaml`
- Modify: `frontend/Views/SettingsPage.xaml.cs`
- Create: `frontend.tests/Views/SettingsPageContractTests.cs`
- Modify: `backend/tests/test_config.py`

**Interfaces:**
- The settings request contains exactly `output_dir` and `scan_depth` unless a remaining control has a verified backend consumer.
- The page contains no refinement trigger, person merge threshold, `k_factor`, review margin, GPU execution, or unused max-history controls.

- [ ] **Step 1: Add failing contracts.**

```csharp
[Fact]
public void SettingsSave_DoesNotSendUnsupportedOrUnusedKeys()
{
    var code = ReadFrontend("Views/SettingsPage.xaml.cs");
    code.Should().NotContain("refine_trigger_count");
    code.Should().NotContain("person_merge_threshold");
    code.Should().NotContain("k_factor");
    code.Should().NotContain("review_margin");
    code.Should().NotContain("gpu_execution");
    code.Should().NotContain("max_history");
}
```

Add a Python test that `validate_setting` accepts `output_dir` and `scan_depth`, while each deleted UI key raises `ValueError`.

- [ ] **Step 2: Run red.**

Run the new xUnit test and `python -m pytest backend/tests/test_config.py -q --basetemp D:\\tmp\\facevault-config`.

- [ ] **Step 3: Delete the nonfunctional controls and code.**

Remove their XAML fields, default-loading logic, slider handlers, and request entries. Keep the existing backend validation; do not add config properties for settings without a runtime consumer.

- [ ] **Step 4: Verify green.**

Run the focused xUnit and Python tests, then `dotnet build frontend/FaceVault.csproj -c Release -r win-x64`.

### Task 4: Remove watcher and developer-tool product paths

**Files:**
- Modify: `backend/facevault/main.py`
- Delete: `backend/facevault/service/windows_service.py`
- Delete: `backend/facevault/service/watcher.py`
- Modify: `frontend/Views/DataPage.xaml`
- Modify: `frontend/Views/DataPage.xaml.cs`
- Create: `backend/tests/test_cli_commands.py`
- Create: `frontend.tests/Views/DataPageContractTests.cs`

**Interfaces:**
- The public CLI exposes `run-http` only; it does not advertise service installation, start, stop, or watcher commands.
- Data Page remains a read-only person-threshold page and cannot enumerate source-tree scripts or open `cmd.exe`.

- [ ] **Step 1: Add failing absence tests.**

```python
def test_cli_does_not_advertise_removed_watcher_commands():
    result = CliRunner().invoke(cli, ["--help"])
    assert result.exit_code == 0
    assert "service" not in result.output
    assert "install-service" not in result.output
```

```csharp
[Fact]
public void DataPage_HasNoDeveloperScriptLauncher()
{
    var code = ReadFrontend("Views/DataPage.xaml.cs");
    code.Should().NotContain("cmd.exe");
    code.Should().NotContain("FindScriptsDirectory");
    ReadFrontend("Views/DataPage.xaml").Should().NotContain("RunScriptButton");
}
```

- [ ] **Step 2: Run red.**

Run the new pytest and xUnit tests separately; both must fail because the obsolete paths still exist.

- [ ] **Step 3: Delete, do not replace.**

Remove the four Click service commands and their imports, delete the service/watcher modules, and remove the script picker/button and its code-behind. Do not introduce a service flag, a hidden watcher, or a replacement developer console.

- [ ] **Step 4: Verify green.**

Run the focused tests, `python -m facevault.main --help` from `backend`, Python compilation, and the frontend build.

### Task 5: Make migrations versioned and invalidate hash results safely

**Files:**
- Modify: `backend/facevault/core/staging_media_service.py`
- Modify: `backend/facevault/db/database.py`
- Modify: `backend/facevault/db/migrations/versioned.py`
- Modify: `backend/tests/test_staging_media_service.py`
- Modify: `backend/tests/test_schema_migration.py`

**Interfaces:**
- `find_managed_hash` hashes the current file content; a path reused with different bytes cannot return a stale match.
- `CURRENT_SCHEMA_VERSION` becomes 4; version 4 creates the legacy `persons` and `person_samples` columns once, including `embedding_mean` conversion with either `person_id` or legacy `id` primary keys.
- `init_db` contains no unversioned `ALTER TABLE` migration block.

- [ ] **Step 1: Add failing cache regression.**

```python
def test_find_managed_hash_rehashes_a_path_when_its_contents_change(tmp_path):
    managed = tmp_path / "managed"; managed.mkdir()
    preview = managed / "preview"; preview.mkdir()
    photo = managed / "a.jpg"; photo.write_bytes(b"before")
    assert find_managed_hash(managed, preview, sha256_file(photo)) == photo
    photo.write_bytes(b"after")
    assert find_managed_hash(managed, preview, sha256_file(photo)) == photo
```

Add a legacy SQLite fixture lacking the five `persons` columns and three `person_samples` columns. Assert `apply_migrations` creates all columns, records version 4 exactly once, and converts `embedding_mean` without assuming the primary-key spelling.

- [ ] **Step 2: Run red.**

Run: `python -m pytest backend/tests/test_staging_media_service.py backend/tests/test_schema_migration.py -q --basetemp D:\\tmp\\facevault-migrations`

Expected: the path-reuse test fails because of `_MANAGED_HASH_CACHE`; the schema test fails before version 4 exists.

- [ ] **Step 3: Implement the smallest safe repair.**

Delete `_MANAGED_HASH_CACHE` and hash each candidate while scanning. Move the current `persons` and `person_samples` `ALTER TABLE` logic from `init_db` into the guarded version-4 migration, using inspected column names and parametrized SQL for data conversion. Remove the duplicated startup migration blocks.

- [ ] **Step 4: Verify green.**

Run the focused tests, then `python -m pytest backend/tests/test_migration.py backend/tests/test_location_migration.py -q --basetemp D:\\tmp\\facevault-migrations`.

### Task 6: Release verification and commits

**Files:** only files changed by Tasks 1–5.

- [ ] **Step 1: Review each task boundary.** Run `git diff --check`, `git diff --stat`, and GitNexus `detect_changes(scope:"all")` before each commit. If the GitNexus transport remains unavailable, record its error and review the staged file list plus the affected source entry points.
- [ ] **Step 2: Commit in four coherent units.** Use `build: bundle declared backend runtime`, `fix: remove unsupported desktop controls`, `chore: remove obsolete watcher tooling`, and `fix: version schema repairs`.
- [ ] **Step 3: Run final evidence.** Run `dotnet test frontend.tests/FaceVault.Tests.csproj --no-restore`, the non-production Python suite, `python -m compileall -q backend/facevault`, and `build.ps1`. Report the exact passed/failed counts and any hardware-model skips; do not call the release ready if scan acceptance still lacks InsightFace/model assets.
