### Task 3: Coalesce running notifications and flush terminal state

**Files:**
- Modify: `frontend/Services/ScanSessionCoordinator.cs`
- Modify: `frontend/Services/ScanSessionRegistration.cs`
- Modify: `frontend.tests/Services/ScanSessionCoordinatorTests.cs`
- Modify: `frontend.tests/Services/ScanSessionRegistrationTests.cs`

**Interfaces:**
- Consumes: `IScanNotificationScheduler` from Task 2.
- Produces: constructor `ScanSessionCoordinator(IGrpcService, Action, IScanNotificationScheduler)` plus the existing two-argument constructor using `SystemScanNotificationScheduler`.

- [ ] **Step 1: Run exact upstream impacts**

Run GitNexus upstream impact for `ScanSessionCoordinator`, both constructor candidates, `RunScanAsync`, `TryPublish`, `ScanSessionRegistration.Create`, and `App.OnLaunched`. Report the blast radius and stop on HIGH or CRITICAL.

- [ ] **Step 2: Replace the characterization assertion with desired failing tests**

Rename the Task 1 test to `BurstProgress_UpdatesEverySnapshotButCoalescesPresentationNotifications`. Construct the coordinator with `ManualScanNotificationScheduler`. After writing 1,000 updates, wait until `Current.Processed == 1_000`, but before advancing time assert that presentation notifications are fewer than progress updates. Advance by 100 ms and assert the subscriber receives the latest processed value.

Add these exact cases:

```csharp
[Fact]
public async Task TerminalUpdate_BypassesPendingThrottleAndCannotBeOverwritten()
{
    var (grpc, updates) = CreateControlledGrpc();
    var scheduler = new ManualScanNotificationScheduler();
    var coordinator = new ScanSessionCoordinator(grpc, () => { }, scheduler);
    var statuses = new List<string>();
    coordinator.StateChanged += (_, snapshot) => statuses.Add(snapshot.Status);

    var running = coordinator.StartAsync("x");
    await updates.Writer.WriteAsync(new ProgressUpdate
    {
        Total = 2, Processed = 1, StatusMessage = "Ingesting file 1/2"
    });
    await WaitUntilAsync(() => coordinator.Current.LatestProgress?.Processed == 1);

    await updates.Writer.WriteAsync(new ProgressUpdate
    {
        Total = 2, Processed = 2, Finished = true, StatusMessage = "Done"
    });
    updates.Writer.TryComplete();
    await running;

    statuses[^1].Should().Be("Completed");
    scheduler.AdvanceBy(TimeSpan.FromMilliseconds(100));
    await Task.Yield();
    statuses[^1].Should().Be("Completed");
}
```

Also retain and run all existing start, cancellation, completion, error, log-cap, and overlap tests.

- [ ] **Step 3: Run desired coordinator tests and confirm RED**

Run:

```powershell
dotnet test frontend.tests/FaceVault.Tests.csproj --filter ScanSessionCoordinatorTests --no-restore
```

Expected: new constructor is missing and burst coalescing assertions fail against current behavior.

- [ ] **Step 4: Implement atomic durable state and coalesced presentation**

Add these fields and constructor behavior:

```csharp
private static readonly TimeSpan NotificationInterval = TimeSpan.FromMilliseconds(100);
private readonly IScanNotificationScheduler _notificationScheduler;
private DateTimeOffset _lastNotificationUtc = DateTimeOffset.MinValue;
private CancellationTokenSource? _pendingNotification;
private long _receivedProgressCount;
private long _emittedNotificationCount;

public ScanSessionCoordinator(IGrpcService grpc, Action scanCompleted)
    : this(grpc, scanCompleted, new SystemScanNotificationScheduler()) { }

public ScanSessionCoordinator(
    IGrpcService grpc,
    Action scanCompleted,
    IScanNotificationScheduler notificationScheduler)
{
    _grpc = grpc;
    _scanCompleted = scanCompleted;
    _notificationScheduler = notificationScheduler;
}
```

Replace the single publish path with two explicit operations:

```csharp
private void UpdateCurrent(ScanSessionSnapshot snapshot, bool terminal)
{
    EventHandler<ScanSessionSnapshot>? immediateHandler = null;
    CancellationTokenSource? pendingToCancel = null;
    TimeSpan delay = TimeSpan.Zero;
    CancellationTokenSource? pendingToStart = null;

    lock (_gate)
    {
        Current = snapshot;
        if (terminal)
        {
            pendingToCancel = _pendingNotification;
            _pendingNotification = null;
            _lastNotificationUtc = _notificationScheduler.UtcNow;
            immediateHandler = StateChanged;
            _emittedNotificationCount++;
        }
        else if (_pendingNotification is null)
        {
            var elapsed = _notificationScheduler.UtcNow - _lastNotificationUtc;
            if (elapsed >= NotificationInterval)
            {
                _lastNotificationUtc = _notificationScheduler.UtcNow;
                immediateHandler = StateChanged;
                _emittedNotificationCount++;
            }
            else
            {
                delay = NotificationInterval - elapsed;
                pendingToStart = new CancellationTokenSource();
                _pendingNotification = pendingToStart;
            }
        }
    }

    pendingToCancel?.Cancel();
    NotifySubscribers(immediateHandler, snapshot);
    if (pendingToStart is not null)
        _ = EmitLatestAfterDelayAsync(delay, pendingToStart);
}

private async Task EmitLatestAfterDelayAsync(TimeSpan delay, CancellationTokenSource pending)
{
    try
    {
        await _notificationScheduler.DelayAsync(delay, pending.Token).ConfigureAwait(false);
    }
    catch (OperationCanceledException) when (pending.IsCancellationRequested)
    {
        return;
    }

    ScanSessionSnapshot snapshot;
    EventHandler<ScanSessionSnapshot>? handler;
    lock (_gate)
    {
        if (!ReferenceEquals(_pendingNotification, pending)) return;
        _pendingNotification = null;
        _lastNotificationUtc = _notificationScheduler.UtcNow;
        snapshot = Current;
        handler = StateChanged;
        _emittedNotificationCount++;
    }
    NotifySubscribers(handler, snapshot);
}

private void NotifySubscribers(
    EventHandler<ScanSessionSnapshot>? handler,
    ScanSessionSnapshot snapshot)
{
    if (handler is null) return;
    foreach (EventHandler<ScanSessionSnapshot> subscriber in handler.GetInvocationList())
    {
        try
        {
            subscriber(this, snapshot);
        }
        catch (Exception exception)
        {
            System.Diagnostics.Debug.WriteLine(
                $"Scan state subscriber failed: {exception}");
        }
    }
}
```

Call `UpdateCurrent(snapshot, terminal: update.Finished)` for streamed updates. Treat caught stream errors, the fallback completion after stream exhaustion, and cancellation RPC errors as terminal presentation notifications. Increment `_receivedProgressCount` for every streamed update. On each terminal publication, write one `Debug.WriteLine` containing `_receivedProgressCount` and `_emittedNotificationCount`; do not log every file.

- [ ] **Step 5: Update registration tests and factory**

Add `ScanSessionRegistration.Create(IGrpcService, Action, IScanNotificationScheduler)` and retain the two-argument production overload. Test that the supplied scheduler is used by observing a pending non-terminal notification after a controlled update.

- [ ] **Step 6: Run coordinator and registration tests GREEN**

Run:

```powershell
dotnet test frontend.tests/FaceVault.Tests.csproj --filter "ScanSessionCoordinatorTests|ScanSessionRegistrationTests" --no-restore
```

Expected: all selected tests pass; the 1,000-update test ends with `Current.Processed == 1_000`, notification count obeys the manual 100 ms budget, and terminal ordering remains stable.

- [ ] **Step 7: Commit coordinator pacing**

Run staged GitNexus `detect_changes`, review scan/cancel/navigation flows, then:

```powershell
git add frontend/Services/ScanSessionCoordinator.cs frontend/Services/ScanSessionRegistration.cs frontend.tests/Services/ScanSessionCoordinatorTests.cs frontend.tests/Services/ScanSessionRegistrationTests.cs
git commit -m "fix: coalesce scan progress notifications"
```

---

