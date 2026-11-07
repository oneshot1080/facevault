### Task 5: Make launch, readiness, lifetime, and the one client instance reliable

**Files:**
- Modify: `frontend/App.xaml.cs`
- Modify: `frontend/Services/BackendStartupCoordinator.cs`
- Modify: `frontend/Services/BackendRestartPolicy.cs`
- Modify/clean: `frontend/Services/UserActionCommands.cs` and its callers if pure pass-through
- Create: `frontend.tests/Services/HttpBackendStartupContractTests.cs`
- Modify: `frontend.tests/Services/BackendStartupCoordinatorTests.cs`

**Interfaces:**
- `App` owns exactly one `HttpClient` and one `IBackendClient` for its lifetime. No page or component creates a backend client. Provide access via `App.BackendClient`.
- `StartBackend()` generates a 32-byte cryptographically random token (`Convert.ToHexString(RandomNumberGenerator.GetBytes(32))`), passes `FACEVAULT_LAUNCH_TOKEN` and `FACEVAULT_PARENT_PID` (`Environment.ProcessId`), starts the backend `run-http`, and parses readiness JSON (`{"status":"ready","port":<int>}`) from stdout.
- On valid readiness: builds `http://127.0.0.1:<port>/`, initializes the single `HttpClient` and `HttpBackendClient`, and authenticates health.
- On failure / early exit / timeout: displays an actionable dialog and exits before `MainWindow` is created.
- Graceful shutdown: calls `POST /backend/shutdown`, awaits exit within the grace period, terminates process if hung, and disposes the single `HttpClient`.
