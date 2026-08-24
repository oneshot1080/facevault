# FaceVault Reproducible Release Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make a fresh Windows checkout installable, startable, testable, and releasable without administrator-specific paths or undocumented packages.

**Architecture:** Declare direct dependencies in `pyproject.toml`, resolve them once into a standard pip lock file, and centralize frontend backend-launch path resolution in one small service. CI runs the CPU-safe contract; the existing GPU runner remains the explicit hardware acceptance gate.

**Tech Stack:** Python 3.10/pip, PowerShell, .NET 8/WinUI 3, pytest, xUnit, GitHub Actions, GitNexus.

**Spec:** `docs/superpowers/specs/2026-08-24-codebase-remediation-design.md`

## Global Constraints

- Do not add a second Python package manager.
- `backend/requirements.lock` contains exact resolved Windows versions.
- Runtime startup contains no `C:\Users\Admin` path.
- Automated tests never access the real media library or require production model weights.
- The full configured GPU suite remains a local release gate.
- Run upstream impact before production edits and `detect_changes()` before commits.

---

### Task 1: Declare Python runtime and development dependencies

**Files:**
- Modify: `backend/pyproject.toml`
- Create: `backend/requirements.lock`
- Create: `backend/tests/test_dependency_manifest.py`

**Interfaces:**
- Project requires Python `>=3.10,<3.13`.
- Runtime dependencies: `click`, `grpcio`, `protobuf`, `sqlalchemy`, `numpy`, `opencv-python`, `pillow`, `rich`, `textual`, `onnxruntime-directml`, `insightface`, `ultralytics`, `scikit-learn`, and `pywin32` on Windows.
- `dev` extra: `pytest`, `grpcio-tools`, and `tomli` on Python below 3.11.

- [ ] **Step 1: Record the verified direct versions**

Use these versions from the current passing GPU environment:

```text
click==8.4.2
grpcio==1.82.1
protobuf==7.35.1
SQLAlchemy==2.0.51
numpy==1.26.4
opencv-python==5.0.0.93
pillow==12.3.0
rich==15.0.0
textual==8.2.8
onnxruntime-directml==1.23.0
insightface==1.0.1
ultralytics==8.4.93
scikit-learn==1.7.2
pywin32==312
pytest==9.1.1
grpcio-tools==1.82.1
tomli==2.4.1
```

- [ ] **Step 2: Add a failing manifest test**

```python
def test_pyproject_declares_every_direct_runtime_import():
    import re
    import tomli
    backend = Path(__file__).resolve().parents[1]
    project = tomli.loads((backend / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    declared = {re.split(r"[<>=; ]", value, maxsplit=1)[0].lower() for value in project["dependencies"]}
    assert {
        "click", "grpcio", "protobuf", "sqlalchemy", "numpy", "opencv-python",
        "pillow", "rich", "textual", "onnxruntime-directml", "insightface",
        "ultralytics", "scikit-learn", "pywin32",
    } <= declared
```

Add an assertion for `[project.optional-dependencies].dev` and for every non-comment lock line matching `name==version` plus optional environment markers.

- [ ] **Step 3: Run the focused test**

Run `pytest tests/test_dependency_manifest.py -q --basetemp D:\tmp\pytest-facevault-deps`. Expected: FAIL because `[project]` dependencies and the lock file are absent.

- [ ] **Step 4: Populate project metadata**

Keep the existing package/build configuration. Add the exact versions from
Step 1 to `[project].dependencies`; write pywin32 as
`pywin32==312; platform_system == 'Windows'`. Add pytest and grpcio-tools to
the `dev` extra, plus `tomli==2.4.1; python_version < '3.11'`. Remove watchdog
because the watcher was deleted.

- [ ] **Step 5: Resolve an exact clean-environment lock with pip**

Create a temporary Python 3.10 venv outside the repository, upgrade pip, install `-e ".[dev]"`, then run:

```powershell
python -m pip freeze --exclude-editable | Sort-Object | Set-Content -Encoding utf8 requirements.lock
```

Run this from `backend`. Review the lock for local paths, editable references, and unrelated packages; none are allowed. Do not use `pip freeze` directly from the long-lived GPU environment.

- [ ] **Step 6: Prove the lock installs**

Create a second empty temporary venv, run `python -m pip install -r backend/requirements.lock`, then run `python -m pip check` and the dependency-manifest test. Network/download approval may be required; do not weaken the test if installation fails.

- [ ] **Step 7: Review and commit**

Run `detect_changes(scope:"all")`; only project metadata and manifest tests should change. Commit with `git commit -m "build: declare and lock backend dependencies"`.

### Task 2: Resolve backend launch paths without machine-specific constants

**Files:**
- Create: `frontend/Services/BackendLaunchResolver.cs`
- Modify: `frontend/App.xaml.cs:132-179`
- Modify: `frontend/Views/DataPage.xaml.cs:41-80,126-164`
- Modify: `backend/facevault/main.py:42-75`
- Create: `frontend.tests/Services/BackendLaunchResolverTests.cs`
- Modify: `frontend.tests/FaceVault.Tests.csproj`
- Create: `backend/tests/test_cli_runtime.py`

**Interfaces:**
- Produces: `BackendLaunchInfo(string PythonExecutable, string WorkingDirectory)`.
- Produces: `BackendLaunchResolver.Resolve(string appBaseDirectory, string? pythonOverride = null, string? backendOverride = null) -> BackendLaunchInfo`.
- Resolution order: explicit argument/environment override, repo-local `backend/.venv/Scripts/python.exe`, packaged `backend/python.exe`, then `python.exe` from PATH.
- Working directory order: explicit override, packaged/repo ancestor containing `backend/pyproject.toml`.

- [ ] **Step 1: Run impact**

Run upstream impact for `App.StartBackend`, `DataPage.FindScriptsDirectory`, `DataPage.RunScriptButton_Click`, and backend `cli`. Review all process-launch call sites.

- [ ] **Step 2: Add failing path-resolution tests**

```csharp
[Fact]
public void Resolve_PrefersRepoLocalVirtualEnvironment()
{
    var root = Path.Combine(Path.GetTempPath(), Guid.NewGuid().ToString("N"));
    var app = Path.Combine(root, "frontend", "bin");
    var backend = Path.Combine(root, "backend");
    var python = Path.Combine(backend, ".venv", "Scripts", "python.exe");
    Directory.CreateDirectory(Path.GetDirectoryName(python)!);
    Directory.CreateDirectory(app);
    File.WriteAllText(python, "");
    File.WriteAllText(Path.Combine(backend, "pyproject.toml"), "[project]");
    try {
        var result = BackendLaunchResolver.Resolve(app);
        result.PythonExecutable.Should().Be(python);
        result.WorkingDirectory.Should().Be(backend);
    } finally { Directory.Delete(root, recursive: true); }
}

[Fact]
public void Resolve_UsesPathPythonWhenNoBundledInterpreterExists()
{
    var root = Path.Combine(Path.GetTempPath(), Guid.NewGuid().ToString("N"));
    var app = Path.Combine(root, "frontend", "bin");
    var backend = Path.Combine(root, "backend");
    Directory.CreateDirectory(app);
    Directory.CreateDirectory(backend);
    File.WriteAllText(Path.Combine(backend, "pyproject.toml"), "[project]");
    try {
        BackendLaunchResolver.Resolve(app).PythonExecutable.Should().Be("python.exe");
    } finally { Directory.Delete(root, recursive: true); }
}
```

The Python CLI test asserts `main.py` contains no Conda respawn and invokes `run-grpc` under the current test interpreter.

- [ ] **Step 3: Run focused tests**

Run the new xUnit tests and `pytest tests/test_cli_runtime.py -q`. Expected: FAIL because resolver does not exist and the CLI hard-codes Conda.

- [ ] **Step 4: Implement filesystem-only resolution**

Use `DirectoryInfo.Parent` traversal and `File.Exists`/`Directory.Exists`; do not query Conda or the registry. Read `FACEVAULT_PYTHON` and `FACEVAULT_BACKEND_DIR` once in App and pass them as explicit resolver arguments. Throw `FileNotFoundException` when no backend directory can be located. A PATH fallback uses literal `python.exe` and is validated by `Process.Start` error handling.

- [ ] **Step 5: Reuse the resolver**

App.StartBackend uses `BackendLaunchInfo`. DataPage script launching uses the same Python executable and scripts directory beneath the resolved backend/repository; invoke Python directly with `UseShellExecute=false`, not `cmd.exe /k`. Backend `main.py` removes the entire administrator-specific respawn block and runs under `sys.executable` selected by its caller.

- [ ] **Step 6: Verify no machine path remains**

Run:

```powershell
rg -n "C:\\Users\\Admin|miniconda3|gpu_env" backend/facevault frontend
dotnet test frontend.tests/FaceVault.Tests.csproj --no-restore
cd backend
python -m pytest tests/test_cli_runtime.py -q --basetemp D:\tmp\pytest-facevault-runtime
```

Expected: no production match and all tests pass.

- [ ] **Step 7: Review and commit**

Run `detect_changes(scope:"all")`; expected scope is frontend backend startup, DataPage script process launch, and CLI runtime. Commit with `git commit -m "fix: resolve backend paths portably"`.

### Task 3: Add a deterministic Windows CI gate

**Files:**
- Create: `.github/workflows/ci.yml`
- Modify: `backend/pyproject.toml`

**Interfaces:**
- CI uses Windows and Python 3.10.
- Default pytest excludes marker `production` and uses a workspace-local disposable basetemp.
- CI installs exactly `backend/requirements.lock`.

- [ ] **Step 1: Add a failing workflow contract test**

Extend `test_dependency_manifest.py` to parse `.github/workflows/ci.yml` and assert it contains commands for locked pip install, `pytest -m "not production"`, frontend tests, Python compileall, and Release `win-x64` build.

- [ ] **Step 2: Run the contract test**

Run `pytest tests/test_dependency_manifest.py -q`. Expected: FAIL because the workflow is absent.

- [ ] **Step 3: Create one Windows workflow**

Use `actions/checkout`, `actions/setup-python` with `3.10`, and `actions/setup-dotnet` with `8.0.x`. Install the lock, run `pip check`, compile Python modules, run backend tests with `-m "not production"`, restore/test frontend, and build Release. Set `FACEVAULT_RUN_PRODUCTION_E2E=0` and all temporary/output directories beneath the runner workspace.

- [ ] **Step 4: Reproduce CI locally**

Run every workflow command in order from a clean temporary venv and clean dotnet build. Expected: zero backend/frontend failures, zero build errors, and no real-library path in test output.

- [ ] **Step 5: Review and commit**

Run `detect_changes(scope:"all")` and `git diff --check`. Commit with `git commit -m "ci: verify the windows desktop build"`.

### Task 4: Run final release acceptance

**Files:**
- Modify: `docs/superpowers/acceptance/facevault-spec-checklist.md`
- Modify: `docs/superpowers/plans/2026-08-24-codebase-remediation-roadmap.md` checkbox state only after each gate has actually passed

**Interfaces:**
- Produces fresh command output, test counts, skip reasons, warning counts, build result, and GitNexus comparison base.
- Does not modify production code.

- [ ] **Step 1: Verify repository cleanliness and migration fixtures**

Confirm only intended remediation changes exist. Run the library workflow, migration, journal, Undo, exemplar, local-auth, Named Pipe, refinement, and CLI focused suites before the full suite.

- [ ] **Step 2: Run full backend acceptance**

```powershell
.\backend\scripts\run_tests_gpu.ps1
```

Run the production-model test only when `FACEVAULT_RUN_PRODUCTION_E2E=1` and weights are installed. Record its skip or result separately; do not turn an unavailable hardware model into a failure of the deterministic suite.

- [ ] **Step 3: Run frontend and Release acceptance**

```powershell
dotnet test frontend.tests/FaceVault.Tests.csproj --no-restore --verbosity minimal
dotnet build frontend/FaceVault.csproj -c Release -r win-x64 -p:Platform=x64 --no-restore --verbosity minimal
git diff --check
```

Expected: zero test failures, zero build errors, and no duplicate protobuf warnings.

- [ ] **Step 4: Run final code-intelligence review**

Refresh the GitNexus index, run structural cycle checks, then run `detect_changes(scope:"compare", base_ref:"aa3a29c")`. Inspect every affected symbol and execution flow. Accept only database/migration, filesystem/allocation/Undo, recognition/refinement, gRPC transport, frontend lifecycle/UI, build/tooling, tests, and documentation.

- [ ] **Step 5: Update acceptance evidence**

Record exact commands and fresh results in `facevault-spec-checklist.md`. Include `DoNot_Scan` access instrumentation, multi-person copies, migration idempotency, commit compensation, exemplar pairing, unauthenticated RPC rejection, Named Pipe success, singleton frontend/channel, deleted watcher commands, truthful UI, dependency lock install, and CI-equivalent Release build.

- [ ] **Step 6: Commit acceptance only**

Run `detect_changes(scope:"all")`, then commit only the checklist and completed roadmap with `git commit -m "chore: verify codebase remediation"`.

## Plan Self-Review

- Direct dependencies and dev tools are declared; the exact environment is locked with standard pip.
- Startup and script execution share one machine-independent resolver.
- CI is Windows-native and excludes only the explicitly marked production-model test.
- Final acceptance uses fresh evidence and GitNexus comparison.
- No package manager, packaging framework, or deployment service is added.
