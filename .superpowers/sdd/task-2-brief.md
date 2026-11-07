### Task 2: Implement app-independent scan stream ownership

**Files:**
- Create: `frontend/Services/ScanSessionCoordinator.cs`
- Modify: `frontend.tests/Services/ScanSessionCoordinatorTests.cs`

**Interfaces:**
- Consumes: `IGrpcService.IngestPhotosAsync(List<string>)`, `StopScanAsync()`, `ScanProgressPresenter`, and an injected `Action scanCompleted`.
- Produces: one durable in-process session through `IScanSessionCoordinator`.

- [ ] **Step 1: Run GitNexus impact analysis**

Run upstream impact for `GrpcService.IngestPhotosAsync`, `GrpcService.StopScanAsync`, `ScanProgressPresenter.AppendLog`, and `AppDataChangeNotifier.PublishScanCompleted`.

- [ ] **Step 2: Add failing lifecycle tests with a controlled stream and NSubstitute**

Use NSubstitute for `IGrpcService`, and keep only the streamed updates under explicit test control. Add these helpers to the test class:

```csharp
private static async IAsyncEnumerable<ProgressUpdate> ReadUpdates(
    ChannelReader<ProgressUpdate> reader)
{
    await foreach (var update in reader.ReadAllAsync())
        yield return update;
}

private static (IGrpcService Grpc, Channel<ProgressUpdate> Updates) CreateControlledGrpc()
{
    var grpc = Substitute.For<IGrpcService>();
    var updates = Channel.CreateUnbounded<ProgressUpdate>();
    grpc.IngestPhotosAsync(Arg.Any<List<string>>())
        .Returns(_ => ReadUpdates(updates.Reader));
    grpc.StopScanAsync()
        .Returns(Task.FromResult(new ActionResponse { Success = true }));
    return (grpc, updates);
}
```

Add these tests:

```csharp
[Fact]
public async Task StartAsync_UpdatesCurrentWithoutAnySubscriber()
{
    var (grpc, updates) = CreateControlledGrpc();
    var coordinator = new ScanSessionCoordinator(grpc, () => { });
    var running = coordinator.StartAsync(@"C:\photos");

    await updates.Writer.WriteAsync(new ProgressUpdate
    {
        Total = 10, Processed = 4, CurrentFile = "four.jpg",
        StatusMessage = "Ingesting file 4/10"
    });
    await WaitUntilAsync(() => coordinator.Current.LatestProgress?.Processed == 4);

    coordinator.Current.IsRunning.Should().BeTrue();
    coordinator.Current.Path.Should().Be(@"C:\photos");
    coordinator.Current.LatestProgress!.CurrentFile.Should().Be("four.jpg");

    updates.Writer.TryComplete();
    await running;
}

[Fact]
public async Task LateReader_SeesLatestSnapshot()
{
    var (grpc, updates) = CreateControlledGrpc();
    var coordinator = new ScanSessionCoordinator(grpc, () => { });
    var running = coordinator.StartAsync(@"C:\photos");
    await updates.Writer.WriteAsync(new ProgressUpdate { Total = 8, Processed = 3 });
    await WaitUntilAsync(() => coordinator.Current.LatestProgress?.Processed == 3);

    var snapshotReadAfterNavigation = coordinator.Current;

    snapshotReadAfterNavigation.LatestProgress!.Processed.Should().Be(3);
    updates.Writer.TryComplete();
    await running;
}

[Fact]
public async Task CancelAsync_SetsCancellingAndCallsBackendOnce()
{
    var (grpc, updates) = CreateControlledGrpc();
    var coordinator = new ScanSessionCoordinator(grpc, () => { });
    var running = coordinator.StartAsync(@"C:\photos");

    await coordinator.CancelAsync();

    await grpc.Received(1).StopScanAsync();
    coordinator.Current.IsCancelling.Should().BeTrue();
    updates.Writer.TryComplete();
    await running;
}

[Fact]
public async Task ConcurrentStart_DoesNotOpenSecondStream()
{
    var (grpc, updates) = CreateControlledGrpc();
    var coordinator = new ScanSessionCoordinator(grpc, () => { });
    var first = coordinator.StartAsync(@"C:\one");

    await coordinator.StartAsync(@"C:\two");

    _ = grpc.Received(1).IngestPhotosAsync(Arg.Any<List<string>>());
    coordinator.Current.Path.Should().Be(@"C:\one");
    updates.Writer.TryComplete();
    await first;
}
```

Also test terminal success invokes the injected completion action exactly once, terminal cancellation invokes it zero times, exceptions produce `Status == "Error"`, and logs remain capped through the existing presenter behavior.

- [ ] **Step 3: Run lifecycle tests and confirm RED**

Run:

```powershell
dotnet test frontend.tests/FaceVault.Tests.csproj --filter ScanSessionCoordinatorTests --no-restore
```

Expected: FAIL because `ScanSessionCoordinator` does not exist.

- [ ] **Step 4: Implement the coordinator**

Implement these exact rules:

```csharp
public sealed class ScanSessionCoordinator : IScanSessionCoordinator
{
    private readonly IGrpcService _grpc;
    private readonly Action _scanCompleted;
    private readonly ScanProgressPresenter _presenter = new();
    private readonly object _gate = new();
    private Task? _activeScan;

    public ScanSessionSnapshot Current { get; private set; } = ScanSessionSnapshot.Idle;
    public event EventHandler<ScanSessionSnapshot>? StateChanged;

    public ScanSessionCoordinator(IGrpcService grpc, Action scanCompleted)
    {
        _grpc = grpc;
        _scanCompleted = scanCompleted;
    }

    public Task StartAsync(string path)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(path);
        lock (_gate)
        {
            if (_activeScan is { IsCompleted: false })
                return Task.CompletedTask;
            _activeScan = RunScanAsync(path);
            return _activeScan;
        }
    }
}
```

`RunScanAsync` must:

1. Reset the presenter and publish a running snapshot before opening the stream.
2. For each update, append one log line, derive status (`Discovering files...`, `Scanning...`, `Cancelled`, `Completed`, or `Completed with errors`), store `LatestProgress`, and publish a new snapshot.
3. On a non-cancelled terminal update, invoke `_scanCompleted` exactly once.
4. On exception, publish `IsRunning=false`, `IsCancelling=false`, `Status="Error"`, retaining path, last progress, and log.
5. In `finally`, clear `_activeScan` under `_gate` and ensure the terminal snapshot is not overwritten by an idle snapshot.

`CancelAsync` must return immediately when idle; while running it publishes `IsCancelling=true`, `Status="Cancelling..."`, then awaits `_grpc.StopScanAsync()` once. A failed RPC publishes `Status="Error"` but does not start or stop another stream locally.

- [ ] **Step 5: Run coordinator tests and confirm GREEN**

Run the filtered command.

Expected: all `ScanSessionCoordinatorTests` pass with zero failures.

- [ ] **Step 6: Run the complete frontend service test suite**

Run:

```powershell
dotnet test frontend.tests/FaceVault.Tests.csproj --no-restore
```

Expected: all existing and new tests pass.

- [ ] **Step 7: Review and commit**

Run staged GitNexus `detect_changes`, then:

```powershell
git add frontend/Services/ScanSessionCoordinator.cs frontend.tests/Services/ScanSessionCoordinatorTests.cs frontend.tests/FaceVault.Tests.csproj
git commit -m "feat: own folder scans at application scope"
```

---

