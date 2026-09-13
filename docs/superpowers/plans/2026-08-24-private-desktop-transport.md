# FaceVault Private Desktop Transport Implementation Plan

> [!NOTE]
> **SUPERSEDED:** This gRPC and Named Pipe transport privatization plan has been superseded by `docs/superpowers/plans/2026-09-04-local-http-transport.md`, which replaced gRPC, protobuf, and Windows Named Pipe desktop transport with an authenticated local HTTP loopback transport.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the Python backend reachable only through the owning WinUI application and reuse one authenticated gRPC channel for the frontend lifetime.

**Architecture:** Keep the existing Named Pipe byte proxy, but point it at an authenticated gRPC server on an ephemeral loopback port. The WinUI process creates one launch token and one `GrpcService`, passes the token and parent PID to the child backend, and redirects later app activations to the token-owning process.

**Tech Stack:** Python gRPC, pywin32 Named Pipe proxy, C#/.NET 8, WinUI AppInstance, xUnit, pytest.

**Spec:** `docs/superpowers/specs/2026-08-24-codebase-remediation-design.md`

## Global Constraints

- Only the bundled WinUI frontend is a supported client.
- The launch token is random, process-scoped, unlogged, and unpersisted.
- The production server does not expose fixed port `50051`.
- Do not replace gRPC or the existing Named Pipe proxy.
- The frontend owns one `GrpcService` and one channel.
- Run upstream impact before production edits and `detect_changes()` before commits.

---

### Task 1: Reject unauthenticated RPC metadata

**Files:**
- Create: `backend/facevault/service/local_auth.py`
- Modify: `backend/facevault/service/grpc_server.py:1642-1671`
- Create: `backend/tests/test_local_auth.py`

**Interfaces:**
- Produces: `TOKEN_ENV = "FACEVAULT_LAUNCH_TOKEN"`.
- Produces: `TOKEN_HEADER = "x-facevault-token"`.
- Produces: `LaunchTokenInterceptor(token: str)` for all four gRPC cardinalities.
- Changes: `serve(address: str | None = None, launch_token: str | None = None)`.

- [ ] **Step 1: Run impact**

Run GitNexus upstream impact for `serve` and `PhotoManagementServicer`. `serve` is currently LOW risk with `run_grpc` as its affected process. Review all direct callers before editing.

- [ ] **Step 2: Add failing authentication tests**

```python
def test_launch_token_interceptor_rejects_missing_metadata(grpc_auth_server):
    channel = grpc.insecure_channel(grpc_auth_server.address)
    client = photomgmt_pb2_grpc.PhotoManagementStub(channel)
    with pytest.raises(grpc.RpcError) as exc:
        client.Ping(photomgmt_pb2.Empty())
    assert exc.value.code() == grpc.StatusCode.UNAUTHENTICATED

def test_launch_token_interceptor_accepts_matching_metadata(grpc_auth_server):
    channel = grpc.insecure_channel(grpc_auth_server.address)
    client = photomgmt_pb2_grpc.PhotoManagementStub(channel)
    response = client.Ping(
        photomgmt_pb2.Empty(),
        metadata=((TOKEN_HEADER, grpc_auth_server.token),),
    )
    assert response.timestamp
```

Define `grpc_auth_server` in this test module as a fixture that creates an
in-process `grpc.server(..., interceptors=(LaunchTokenInterceptor("secret"),))`,
registers `PhotoManagementServicer`, binds `[::]:0`, starts it, yields an object
with `address` and `token="secret"`, then stops the server in `finally`. Add one
streaming assertion using `GetEventLog` so rejection is verified for
server-streaming RPCs. Use `caplog` to assert `"secret"` does not appear in any
startup or rejection log record.

- [ ] **Step 3: Run the focused tests**

Run `pytest tests/test_local_auth.py -q --basetemp D:\tmp\pytest-facevault-auth`. Expected: FAIL because `local_auth.py` does not exist.

- [ ] **Step 4: Implement one server interceptor**

Use `hmac.compare_digest()` for the metadata comparison. Call `continuation()` to obtain the original method handler, then return an aborting handler with the same request/response streaming flags and serializers when authentication fails. Abort with `grpc.StatusCode.UNAUTHENTICATED` and the message `FaceVault launch token required`.

In `serve()`, resolve `launch_token` from the explicit argument or `TOKEN_ENV`. Raise `RuntimeError("FACEVAULT_LAUNCH_TOKEN is required")` before binding when it is empty. Construct the server with `interceptors=(LaunchTokenInterceptor(token),)`.

- [ ] **Step 5: Verify authentication and existing RPC tests**

Run:

```powershell
cd backend
& 'C:\Users\Admin\miniconda3\envs\gpu_env\python.exe' -m pytest tests/test_local_auth.py tests/test_grpc_spec.py tests/test_grpc_ingest.py -q --basetemp D:\tmp\pytest-facevault-auth
```

Existing fixture-created servers remain explicit unauthenticated unit fixtures; production `serve()` is always protected.

- [ ] **Step 6: Review and commit**

Run `detect_changes(scope:"all")`; expected scope is server startup and authentication tests. Commit with `git commit -m "feat: require a desktop launch token"`.

### Task 2: Hide the server behind an ephemeral Named Pipe target

**Files:**
- Modify: `backend/facevault/service/grpc_server.py:33-36,1642-1671`
- Modify: `backend/facevault/service/named_pipe_proxy.py:13-24`
- Modify: `backend/tests/test_named_pipe_transport.py`
- Modify: `backend/tests/test_local_auth.py`

**Interfaces:**
- Production `serve()` binds `127.0.0.1:0` and captures the integer returned by `add_insecure_port()`.
- `NamedPipeProxy(target_port=bound_port)` is the only production consumer of that port.
- `server._bound_port` exists only for lifecycle tests and diagnostics; it is not logged to UI.

- [ ] **Step 1: Run impact**

Run upstream impact for `serve`, `NamedPipeProxy.__init__`, and `NamedPipeProxy.start`. Review `run_grpc` and Named Pipe transport tests.

- [ ] **Step 2: Add a failing ephemeral-port test**

```python
def test_serve_uses_ephemeral_loopback_port(monkeypatch):
    monkeypatch.setenv(TOKEN_ENV, "test-token")
    monkeypatch.delenv("FACEVAULT_GRPC_ADDRESS", raising=False)
    server = serve()
    try:
        assert server._bound_port > 0
        assert server._bound_port != 50051
        assert server._named_pipe_proxy.target_port == server._bound_port
    finally:
        server.stop(0)
```

Mock scheduler startup in this unit test so no background refinement thread escapes.

- [ ] **Step 3: Run and observe fixed-port behavior**

Run `pytest tests/test_local_auth.py tests/test_named_pipe_transport.py -q --basetemp D:\tmp\pytest-facevault-pipe`. Expected: FAIL because `serve()` binds `127.0.0.1:50051` and the proxy defaults to 50051.

- [ ] **Step 4: Bind once and pass the selected port**

Remove the production `PORT` default and environment address override. Use:

```python
bind_address = address or "127.0.0.1:0"
bound_port = server.add_insecure_port(bind_address)
if bound_port == 0:
    raise RuntimeError(f"Failed to bind gRPC server at {bind_address}")
server._bound_port = bound_port
server.start()
server._named_pipe_proxy = NamedPipeProxy(target_port=bound_port).start()
```

On Windows, a Named Pipe startup failure stops the gRPC server and raises; do not silently fall back to an exposed TCP endpoint. Preserve explicit `address` only for isolated tests.

- [ ] **Step 5: Verify Named Pipe byte forwarding and authenticated gRPC**

Run `pytest tests/test_named_pipe_transport.py tests/test_local_auth.py -q --basetemp D:\tmp\pytest-facevault-pipe`. Expected: PASS on Windows.

- [ ] **Step 6: Review and commit**

Run `detect_changes(scope:"all")`, then commit the server, proxy, and tests with `git commit -m "fix: hide grpc behind the named pipe"`.

### Task 3: Bind backend lifetime to the owning frontend

**Files:**
- Create: `backend/facevault/service/parent_process.py`
- Modify: `backend/facevault/main.py:118-142`
- Modify: `backend/facevault/service/grpc_server.py:1642-1671`
- Create: `backend/tests/test_parent_process.py`

**Interfaces:**
- Produces: `PARENT_PID_ENV = "FACEVAULT_PARENT_PID"`.
- Produces: `start_parent_exit_monitor(parent_pid: int, on_exit: Callable[[], None]) -> threading.Thread`.
- Production `run-grpc` requires a positive parent PID.

- [ ] **Step 1: Run impact**

Run upstream impact for `run_grpc` and `serve`. Review the backend single-instance flow and shutdown callback.

- [ ] **Step 2: Add failing monitor tests**

```python
def test_parent_exit_monitor_calls_shutdown_once():
    exited = threading.Event()
    calls = []
    thread = start_parent_exit_monitor(123, lambda: calls.append("stop"), wait_for_exit=lambda pid: exited.wait())
    exited.set()
    thread.join(timeout=1)
    assert calls == ["stop"]

def test_run_grpc_rejects_missing_parent_pid(monkeypatch, cli_runner):
    monkeypatch.delenv(PARENT_PID_ENV, raising=False)
    result = cli_runner.invoke(cli, ["run-grpc"])
    assert result.exit_code != 0
    assert "FACEVAULT_PARENT_PID" in result.output
```

- [ ] **Step 3: Run focused tests**

Run `pytest tests/test_parent_process.py tests/test_backend_instance.py -q --basetemp D:\tmp\pytest-facevault-parent`. Expected: FAIL because the monitor does not exist.

- [ ] **Step 4: Implement the minimum Windows parent wait**

Use stdlib `ctypes` to call `OpenProcess(SYNCHRONIZE, False, parent_pid)`, `WaitForSingleObject(handle, INFINITE)`, and `CloseHandle(handle)` on Windows. Accept an injected `wait_for_exit` callable for unit tests. After the parent exits, call the existing server shutdown event/callback exactly once. Do not add `psutil`.

Parse `PARENT_PID_ENV` before acquiring the backend mutex. Start the monitor after `serve()` succeeds; its callback sets `server._shutdown_requested` so normal teardown stops the proxy, scheduler, and server.

- [ ] **Step 5: Verify lifecycle behavior**

Run `pytest tests/test_parent_process.py tests/test_backend_instance.py -q --basetemp D:\tmp\pytest-facevault-parent`. Expected: PASS.

- [ ] **Step 6: Review and commit**

Run `detect_changes(scope:"all")`; expected scope is run-grpc startup and backend lifecycle. Commit with `git commit -m "fix: stop backend with its frontend parent"`.

### Task 4: Create one authenticated frontend channel

**Files:**
- Modify: `frontend/Services/GrpcService.cs:14-41`
- Create: `frontend/Services/LaunchTokenClientInterceptor.cs`
- Modify: `frontend/App.xaml.cs:14-212`
- Modify: `frontend/MainWindow.xaml.cs`
- Modify: `frontend/Views/AuditLogPage.xaml.cs`
- Modify: `frontend/Views/DashboardPage.xaml.cs`
- Modify: `frontend/Views/DataPage.xaml.cs`
- Modify: `frontend/Views/FoldersPage.xaml.cs`
- Modify: `frontend/Views/GpuTestPage.xaml.cs`
- Modify: `frontend/Views/HistoryPage.xaml.cs`
- Modify: `frontend/Views/PersonsPage.xaml.cs`
- Modify: `frontend/Views/SettingsPage.xaml.cs`
- Modify: `frontend/Views/StagingPage.xaml.cs`
- Modify: `frontend.tests/Services/GrpcServiceTests.cs`
- Modify: `frontend.tests/FaceVault.Tests.csproj`

**Interfaces:**
- Produces: `GrpcService(string launchToken)` implementing `IGrpcService, IDisposable`.
- Produces: `App.GrpcService: GrpcService` initialized once before backend startup; pages consume it through `IGrpcService`.
- Default endpoint is `npipe://./pipe/FaceVault`; environment endpoint override is removed.
- Every RPC receives `x-facevault-token` metadata from `LaunchTokenClientInterceptor`.

- [ ] **Step 1: Run impact and warn**

Run upstream impact for `GrpcService`. The prior result is MEDIUM/lower-bound: 14 direct consumers, 16 symbols total, and the `OnLaunched` and `CheckBackendAsync` processes. Report this blast radius before editing and enumerate every `new GrpcService()` occurrence.

- [ ] **Step 2: Replace the old endpoint test with failing lifetime tests**

```csharp
[Fact]
public void DefaultEndpoint_UsesNamedPipe()
    => GrpcService.DefaultEndpoint.Should().Be("npipe://./pipe/FaceVault");

[Fact]
public void Constructor_RequiresLaunchToken()
    => FluentActions.Invoking(() => new GrpcService(""))
        .Should().Throw<ArgumentException>();
```

Add an interceptor unit test using a fake continuation and assert exactly one `x-facevault-token` header is attached.

- [ ] **Step 3: Run focused frontend tests**

Run `dotnet test frontend.tests/FaceVault.Tests.csproj --filter "FullyQualifiedName~GrpcServiceTests|FullyQualifiedName~LaunchToken" --no-restore`. Expected: FAIL.

- [ ] **Step 4: Own and dispose the channel explicitly**

Store the `GrpcChannel` in a field, create its `CallInvoker`, wrap it with `LaunchTokenClientInterceptor`, and build `PhotoManagementClient` from that invoker. Implement `Dispose()` by disposing the channel. Remove the TCP branch and `FACEVAULT_GRPC_ENDPOINT` lookup.

- [ ] **Step 5: Initialize one service in App**

Generate the token with `Convert.ToHexString(RandomNumberGenerator.GetBytes(32))`. Initialize `App.GrpcService = new GrpcService(token)` before readiness checks. In `StartBackend()`, set:

```csharp
startInfo.Environment["FACEVAULT_LAUNCH_TOKEN"] = _launchToken;
startInfo.Environment["FACEVAULT_PARENT_PID"] = Environment.ProcessId.ToString();
```

Heartbeat, ping, scan registration, and shutdown use `App.GrpcService`. Every page and MainWindow replaces `new GrpcService()` with `App.GrpcService`. Dispose it once in the final shutdown path.

- [ ] **Step 6: Verify no extra channels remain**

Run `rg -n "new GrpcService" frontend`. Expected: exactly one construction in `App.xaml.cs`. Run the full frontend tests and `dotnet build frontend/FaceVault.csproj -c Release -r win-x64 -p:Platform=x64 --no-restore`.

- [ ] **Step 7: Review and commit**

Run `detect_changes(scope:"all")`; expected modules are frontend App, pages, services, backend transport consumers, and tests. Commit with `git commit -m "fix: reuse one authenticated grpc channel"`.

### Task 5: Redirect duplicate WinUI activation and fail startup visibly

**Files:**
- Modify: `frontend/App.xaml.cs:46-67`
- Create: `frontend.tests/Services/AppStartupContractTests.cs`
- Modify: `frontend.tests/FaceVault.Tests.csproj`

**Interfaces:**
- Uses `Microsoft.Windows.AppLifecycle.AppInstance.FindOrRegisterForKey("FaceVault")`.
- A non-current instance redirects activation and exits before backend startup.
- A failed `EnsureBackendReadyAsync()` displays a startup error and does not create MainWindow.

- [ ] **Step 1: Run impact**

Run upstream impact for `App.OnLaunched` and `EnsureBackendReadyAsync`. The prior OnLaunched result is LOW; verify the startup process after the singleton-channel change.

- [ ] **Step 2: Add source-contract tests**

```csharp
[Fact]
public void App_RedirectsDuplicateActivationBeforeBackendStartup()
{
    var root = Path.GetFullPath(Path.Combine(AppContext.BaseDirectory, "..", "..", "..", ".."));
    var source = File.ReadAllText(Path.Combine(root, "frontend", "App.xaml.cs"));
    source.IndexOf("RedirectActivationToAsync", StringComparison.Ordinal)
        .Should().BeLessThan(source.IndexOf("EnsureBackendReadyAsync", StringComparison.Ordinal));
}

[Fact]
public void App_DoesNotCreateMainWindowWhenBackendIsUnavailable()
{
    var root = Path.GetFullPath(Path.Combine(AppContext.BaseDirectory, "..", "..", "..", ".."));
    var source = File.ReadAllText(Path.Combine(root, "frontend", "App.xaml.cs"));
    source.Should().Contain("if (!await EnsureBackendReadyAsync())");
}
```

- [ ] **Step 3: Run focused tests**

Run `dotnet test frontend.tests/FaceVault.Tests.csproj --filter FullyQualifiedName~AppStartupContractTests --no-restore`. Expected: FAIL.

- [ ] **Step 4: Apply native AppInstance flow**

At the start of `OnLaunched`, register key `FaceVault`. If `IsCurrent` is false, await `RedirectActivationToAsync(AppInstance.GetCurrent().GetActivatedEventArgs())`, call `Exit()`, and return. If backend readiness returns false, show a ContentDialog in a minimal temporary window, then exit without assigning `MainWindow` or starting heartbeat.

- [ ] **Step 5: Verify startup and Release build**

Run `dotnet test frontend.tests/FaceVault.Tests.csproj --no-restore` and the Release build. Expected: PASS with zero errors.

- [ ] **Step 6: Review and commit**

Run `detect_changes(scope:"all")`; expected scope is application startup/lifecycle only. Commit with `git commit -m "fix: keep one ready desktop instance"`.

## Plan Self-Review

- Every production RPC is authenticated, including streaming methods.
- Port 50051 and the endpoint override are absent from production code.
- Backend exits when its token-owning parent exits.
- Exactly one frontend channel exists and is disposed.
- Duplicate activation cannot create a second token owner.
- No account system, certificate stack, new RPC framework, or process dependency is added.
