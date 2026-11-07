# Task 5 Report: Make launch, readiness, lifetime, and the one client instance reliable

## Summary of Changes

Task 5 has been implemented according to the local HTTP transport plan and Task 5 brief:

1. **Red Contract Tests**:
   - Created `frontend.tests/Services/HttpBackendStartupContractTests.cs` (22 test cases) covering:
     - 32-byte (64 hex characters) cryptographically secure random token generation using `RandomNumberGenerator`.
     - Environment variable propagation (`FACEVAULT_LAUNCH_TOKEN`, `FACEVAULT_PARENT_PID`) and `run-http` command arguments.
     - Ephemeral port readiness JSON parsing (`{"status":"ready","port":<int>}`) rejecting non-ready status, missing port, invalid ranges, and malformed JSON.
     - Asynchronous readiness stream reading from stdout, raising an actionable error if the stream closes without readiness.
     - Source contract tests verifying single `HttpClient` ownership in `App.xaml.cs`, public static `IBackendClient BackendClient` exposure, absence of `new HttpBackendClient()` across all UI views and `MainWindow`, and `AppInstance` redirect occurring before backend launch without creating `MainWindow` on failure.
   - Expanded `frontend.tests/Services/BackendStartupCoordinatorTests.cs` to verify fault tolerance during backend spawning and polling.

2. **Backend Startup Coordination & Readiness**:
   - In `frontend/Services/BackendStartupCoordinator.cs`:
     - Implemented `GenerateLaunchToken()`, `TryParseReadinessLine()`, `CreateProcessStartInfo()`, and `ReadReadinessPortAsync()`.
     - Updated `EnsureReadyAsync()` to safely catch startup/polling exceptions and ensure mutex release.
   - In `frontend/Services/BackendRestartPolicy.cs`:
     - Synchronized access to restart attempts for thread-safe state inspection and resets.

3. **Application Lifecycle & Single Client Ownership**:
   - In `frontend/App.xaml.cs`:
     - Single `HttpClient _httpClient` owned for the process lifetime.
     - Exposed `public static IBackendClient BackendClient { get; private set; }`.
     - Integrated `Microsoft.Windows.AppLifecycle.AppInstance` single-instance check and redirect before backend launch.
     - Implemented `StartBackendAsync()`: creates 32-byte token, passes parent PID, resolves Python executable (supporting `FACEVAULT_PYTHON_PATH`), executes `run-http`, parses stdout readiness JSON, constructs `HttpBackendClient`, and authenticates health.
     - On readiness failure / timeout, presents an actionable modal dialog and exits without creating `MainWindow`.
     - Implemented graceful shutdown: invokes `POST /backend/shutdown`, waits up to grace period (`BackendLifecyclePolicy.ShutdownGracePeriod`), terminates process if needed, and disposes `_httpClient`.
     - Heartbeat and restart flow: restarts backend process with a fresh token and port, updating `BackendClient`.

4. **UI Integration**:
   - Updated `MainWindow.xaml.cs` and all view code-behinds (`AuditLogPage`, `DashboardPage`, `DataPage`, `FoldersPage`, `GpuTestPage`, `HistoryPage`, `PersonsPage`, `SettingsPage`, `StagingPage`) to use `App.BackendClient` directly.
   - `UserActionCommandBus` consumes `App.BackendClient`.

## Verification Evidence

- **Frontend Tests**:
  `dotnet test frontend.tests/FaceVault.Tests.csproj --no-restore`
  Passed: 99, Failed: 0, Total: 99.
- **Release Build**:
  `dotnet build frontend/FaceVault.csproj -c Release -r win-x64 -p:Platform=x64 --no-restore`
  Result: Succeeded with 0 errors.
- **Single Client Grep Check**:
  Searched for `new HttpBackendClient` across `frontend/`:
  Only 1 occurrence exists in `frontend/App.xaml.cs` composition root (`BackendClient = new HttpBackendClient(_httpClient, baseUri, token);`).
- **Whitespace & Formatting**:
  `git diff --check` returned 0 errors.
- **GitNexus Impact & Scope**:
  `node .gitnexus/run.cjs detect-changes -r facevault` confirmed changes isolated to startup lifecycle, HTTP client ownership, and UI callers.
