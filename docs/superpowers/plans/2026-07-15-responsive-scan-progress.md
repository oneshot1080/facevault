# Responsive Scan Progress Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Confirm and eliminate the Start Scan UI freeze by processing the gRPC stream without the WinUI context and limiting non-terminal presentation notifications to one every 100 milliseconds while preserving every durable snapshot.

**Architecture:** `ScanSessionCoordinator` remains the owner of the stream and authoritative `Current` state. It receives an injected notification scheduler so non-terminal `StateChanged` events can be coalesced deterministically; terminal snapshots cancel pending work and publish immediately. `ScanPage` renders directly on its UI thread and only enqueues notifications arriving from another thread.

**Tech Stack:** C# 12, .NET 8, WinUI 3, gRPC server streaming, xUnit, FluentAssertions, NSubstitute, GitNexus.

## Global Constraints

- Non-terminal presentation rate is at most one notification per 100 milliseconds (10 FPS).
- Every gRPC progress update must atomically update `ScanSessionCoordinator.Current`, even when no presentation notification is emitted.
- Completed, Completed with errors, Cancelled, and Error snapshots must notify immediately.
- A pending running notification must never arrive after a terminal notification.
- Stream consumption must not retain the WinUI synchronization context.
- A loaded `ScanPage` renders directly when `DispatcherQueue.HasThreadAccess` is true and enqueues only when it is false.
- Preserve one active scan, reentrant-start protection, idempotent cancellation, cancellation-error semantics, late-reader state, bounded 200-line logs, and exactly-once successful completion notification.
- Do not modify backend scan logic, protobuf contracts, or frontend process-restart recovery.
- Before modifying an existing function, class, or method, run GitNexus upstream impact for that exact symbol. Warn and stop before editing on HIGH or CRITICAL risk.
- Before every commit, run `detect_changes({scope: "staged"})` and inspect all affected scan/navigation processes.

---

## File Map

- Create `frontend/Services/IScanNotificationScheduler.cs`: clock and cancellable-delay boundary used by notification pacing.
- Create `frontend/Services/SystemScanNotificationScheduler.cs`: production UTC clock and `Task.Delay` implementation.
- Modify `frontend/Services/ScanSessionCoordinator.cs`: context-free stream consumption, durable updates, coalesced notifications, terminal flush, and counters.
- Modify `frontend/Services/ScanSessionRegistration.cs`: inject the production scheduler while retaining a testable factory overload.
- Modify `frontend/Services/GrpcService.cs`: prevent gRPC stream reads from capturing the caller context.
- Modify `frontend/Views/ScanPage.xaml.cs`: direct render on UI access; enqueue only cross-thread notifications.
- Modify `frontend.tests/FaceVault.Tests.csproj`: link the two new scheduler files.
- Modify `frontend.tests/Services/ScanSessionCoordinatorTests.cs`: burst characterization, deterministic throttle, terminal ordering, and regression coverage.
- Modify `frontend.tests/Services/ScanSessionRegistrationTests.cs`: verify registration uses the supplied scheduler.
- Create `frontend.tests/Services/ManualScanNotificationScheduler.cs`: deterministic test clock/delay implementation.

---

### Task 1: Confirm notification amplification before changing behavior

**Files:**
- Modify: `frontend.tests/Services/ScanSessionCoordinatorTests.cs`

**Interfaces:**
- Consumes: existing `ScanSessionCoordinator.StateChanged`, `Current`, and channel-backed fake gRPC stream.
- Produces: recorded evidence that a burst currently creates one presentation event per update.

- [ ] **Step 1: Run GitNexus context and impact checks**

Run `context` for `ScanSessionCoordinator`, `RunScanAsync`, `TryPublish`, and `ScanPage.Session_StateChanged`. Then run upstream `impact` for the same existing symbols. Record direct callers, affected processes, and risk in the task report. Stop on HIGH or CRITICAL.

- [ ] **Step 2: Add the burst characterization test**

Add this test without changing production code:

```csharp
[Fact]
public async Task BurstProgress_CurrentImplementationAmplifiesPresentationNotifications()
{
    var (grpc, updates) = CreateControlledGrpc();
    var coordinator = new ScanSessionCoordinator(grpc, () => { });
    var notifications = 0;
    coordinator.StateChanged += (_, _) => Interlocked.Increment(ref notifications);

    var running = coordinator.StartAsync("x");
    for (var i = 1; i <= 1_000; i++)
    {
        await updates.Writer.WriteAsync(new ProgressUpdate
        {
            Total = 1_000,
            Processed = i,
            CurrentFile = $"{i}.jpg",
            StatusMessage = $"Ingesting file {i}/1000"
        });
    }
    updates.Writer.TryComplete();
    await running;

    coordinator.Current.LatestProgress!.Processed.Should().Be(1_000);
    notifications.Should().BeGreaterThan(900,
        "the pre-fix coordinator publishes almost every progress update to presentation");
}
```

- [ ] **Step 3: Run the characterization test**

Run:

```powershell
dotnet test frontend.tests/FaceVault.Tests.csproj --filter BurstProgress_CurrentImplementationAmplifiesPresentationNotifications --no-restore
```

Expected: PASS and `notifications > 900`. Save the test output in the task report; this is confirmation of the dispatcher-amplification mechanism, not the desired final behavior.

- [ ] **Step 4: Commit the evidence test**

Run staged GitNexus `detect_changes`, then:

```powershell
git add frontend.tests/Services/ScanSessionCoordinatorTests.cs
git commit -m "test: reproduce scan progress notification amplification"
```

---

### Task 2: Add a deterministic 100-millisecond notification scheduler

**Files:**
- Create: `frontend/Services/IScanNotificationScheduler.cs`
- Create: `frontend/Services/SystemScanNotificationScheduler.cs`
- Create: `frontend.tests/Services/ManualScanNotificationScheduler.cs`
- Modify: `frontend.tests/FaceVault.Tests.csproj`
- Modify: `frontend.tests/Services/ScanSessionCoordinatorTests.cs`

**Interfaces:**
- Produces: `IScanNotificationScheduler.UtcNow`, `DelayAsync(TimeSpan, CancellationToken)`, and a deterministic manual implementation for coordinator tests.
- Consumed by: Task 3 `ScanSessionCoordinator` constructor.

- [ ] **Step 1: Write scheduler contract tests first**

Create the manual scheduler test helper:

```csharp
namespace FaceVault.Tests.Services;

internal sealed class ManualScanNotificationScheduler : IScanNotificationScheduler
{
    private readonly Queue<(TimeSpan Delay, TaskCompletionSource Completion, CancellationToken Token)> _pending = new();

    public DateTimeOffset UtcNow { get; private set; } = DateTimeOffset.UnixEpoch;
    public int PendingCount => _pending.Count;

    public Task DelayAsync(TimeSpan delay, CancellationToken cancellationToken)
    {
        var completion = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        _pending.Enqueue((delay, completion, cancellationToken));
        return completion.Task;
    }

    public void AdvanceBy(TimeSpan elapsed)
    {
        UtcNow += elapsed;
        var count = _pending.Count;
        for (var i = 0; i < count; i++)
        {
            var pending = _pending.Dequeue();
            if (pending.Token.IsCancellationRequested)
                pending.Completion.TrySetCanceled(pending.Token);
            else if (pending.Delay <= elapsed)
                pending.Completion.TrySetResult();
            else
                _pending.Enqueue((pending.Delay - elapsed, pending.Completion, pending.Token));
        }
    }
}
```

Add tests asserting `AdvanceBy(99 ms)` leaves a 100 ms delay incomplete, `AdvanceBy(1 ms)` completes it, and cancellation produces a cancelled task.

- [ ] **Step 2: Run scheduler tests and confirm RED**

Run:

```powershell
dotnet test frontend.tests/FaceVault.Tests.csproj --filter ManualScanNotificationSchedulerTests --no-restore
```

Expected: compile failure because `IScanNotificationScheduler` does not exist.

- [ ] **Step 3: Implement production scheduler files**

Create `IScanNotificationScheduler.cs`:

```csharp
namespace FaceVault.Services;

public interface IScanNotificationScheduler
{
    DateTimeOffset UtcNow { get; }
    Task DelayAsync(TimeSpan delay, CancellationToken cancellationToken);
}
```

Create `SystemScanNotificationScheduler.cs`:

```csharp
namespace FaceVault.Services;

public sealed class SystemScanNotificationScheduler : IScanNotificationScheduler
{
    public DateTimeOffset UtcNow => DateTimeOffset.UtcNow;

    public Task DelayAsync(TimeSpan delay, CancellationToken cancellationToken) =>
        Task.Delay(delay, cancellationToken);
}
```

Link both production files in `frontend.tests/FaceVault.Tests.csproj`.

- [ ] **Step 4: Run scheduler tests GREEN**

Run the filtered scheduler tests. Expected: all scheduler tests pass with zero failures.

- [ ] **Step 5: Commit the scheduling boundary**

Run staged GitNexus `detect_changes`, then commit:

```powershell
git add frontend/Services/IScanNotificationScheduler.cs frontend/Services/SystemScanNotificationScheduler.cs frontend.tests/Services/ManualScanNotificationScheduler.cs frontend.tests/FaceVault.Tests.csproj frontend.tests/Services/ScanSessionCoordinatorTests.cs
git commit -m "test: add deterministic scan notification scheduler"
```

---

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

### Task 4: Remove WinUI context capture from stream consumption

**Files:**
- Modify: `frontend/Services/GrpcService.cs`
- Modify: `frontend/Services/ScanSessionCoordinator.cs`
- Modify: `frontend.tests/Services/ScanSessionCoordinatorTests.cs`

**Interfaces:**
- Consumes: existing `IGrpcService.IngestPhotosAsync(List<string>)` contract.
- Produces: context-free gRPC stream reads and context-free coordinator enumeration without changing public method signatures.

- [ ] **Step 1: Run exact upstream impact**

Run upstream impact for `GrpcService.IngestPhotosAsync`, `ScanSessionCoordinator.RunScanAsync`, and `IGrpcService.IngestPhotosAsync`. Stop on HIGH or CRITICAL.

- [ ] **Step 2: Add synchronization-context regression test**

Create a test-only `CountingSynchronizationContext` whose `Post` increments a counter and schedules work on the thread pool. For this test, configure NSubstitute with a context-free iterator so the fake itself cannot create a false positive:

```csharp
private static async IAsyncEnumerable<ProgressUpdate> ReadUpdatesWithoutContext(
    ChannelReader<ProgressUpdate> reader)
{
    await foreach (var update in reader.ReadAllAsync().ConfigureAwait(false))
        yield return update;
}
```

Set the counting context before `StartAsync`, emit a progress update from a thread-pool task, complete the stream, await the scan, restore the original context in `finally`, and assert coordinator stream processing did not require posts back to that context.

The test must use a timeout:

```csharp
await running.WaitAsync(TimeSpan.FromSeconds(2));
context.PostCount.Should().Be(0);
```

- [ ] **Step 3: Run the test and confirm RED**

Run the single synchronization-context test. Expected: it reports one or more context posts with the current captured-await implementation.

- [ ] **Step 4: Configure stream awaits not to capture context**

In `GrpcService.IngestPhotosAsync`, change the read loop to:

```csharp
while (await call.ResponseStream.MoveNext(default).ConfigureAwait(false))
    yield return call.ResponseStream.Current;
```

In `ScanSessionCoordinator.RunScanAsync`, enumerate with:

```csharp
await foreach (var update in _grpc
    .IngestPhotosAsync(new List<string> { path })
    .ConfigureAwait(false))
```

All UI access remains outside these service classes.

- [ ] **Step 5: Run context and coordinator tests GREEN**

Run the synchronization-context test, then all `ScanSessionCoordinatorTests`. Expected: zero failures and no timeout.

- [ ] **Step 6: Commit context-free streaming**

Run staged GitNexus `detect_changes`, then:

```powershell
git add frontend/Services/GrpcService.cs frontend/Services/ScanSessionCoordinator.cs frontend.tests/Services/ScanSessionCoordinatorTests.cs
git commit -m "fix: process scan stream outside UI context"
```

---

### Task 5: Avoid redundant dispatcher enqueues in ScanPage

**Files:**
- Modify: `frontend/Views/ScanPage.xaml.cs`
- Create: `frontend/Services/ScanPageDispatchPolicy.cs`
- Create: `frontend.tests/Services/ScanPageDispatchPolicyTests.cs`
- Modify: `frontend.tests/FaceVault.Tests.csproj`

**Interfaces:**
- Produces: pure `ScanPageDispatchPolicy.ShouldEnqueue(bool hasThreadAccess)` for testable dispatch choice.
- Consumed by: `ScanPage.Session_StateChanged`.

- [ ] **Step 1: Run exact upstream impact**

Run upstream impact for `ScanPage`, `Session_StateChanged`, and `Render`. Stop on HIGH or CRITICAL.

- [ ] **Step 2: Write the dispatch policy tests RED**

```csharp
[Theory]
[InlineData(true, false)]
[InlineData(false, true)]
public void ShouldEnqueue_DependsOnUiThreadAccess(bool hasAccess, bool expected)
{
    ScanPageDispatchPolicy.ShouldEnqueue(hasAccess).Should().Be(expected);
}
```

Run filtered tests. Expected: compile failure because `ScanPageDispatchPolicy` does not exist.

- [ ] **Step 3: Implement the policy and page handler**

Create:

```csharp
namespace FaceVault.Services;

public static class ScanPageDispatchPolicy
{
    public static bool ShouldEnqueue(bool hasThreadAccess) => !hasThreadAccess;
}
```

Update the handler:

```csharp
private void Session_StateChanged(object? sender, ScanSessionSnapshot snapshot)
{
    if (!ScanPageDispatchPolicy.ShouldEnqueue(DispatcherQueue.HasThreadAccess))
    {
        Render(snapshot);
        return;
    }

    _ = DispatcherQueue.TryEnqueue(() => Render(snapshot));
}
```

Link the policy into the test project.

- [ ] **Step 4: Run policy and coordinator tests GREEN**

Run filtered policy/coordinator tests. Expected: all pass.

- [ ] **Step 5: Build WinUI Release**

```powershell
dotnet build frontend/FaceVault.csproj -c Release -p:Platform=x64 --no-restore
```

Expected: zero errors; document existing unrelated warnings.

- [ ] **Step 6: Commit dispatch correction**

Run staged GitNexus `detect_changes`, then:

```powershell
git add frontend/Views/ScanPage.xaml.cs frontend/Services/ScanPageDispatchPolicy.cs frontend.tests/Services/ScanPageDispatchPolicyTests.cs frontend.tests/FaceVault.Tests.csproj
git commit -m "fix: avoid redundant scan page dispatches"
```

---

### Task 6: Verify responsiveness and regression scope

**Files:**
- Modify only test/report artifacts if a verification defect requires a new failing test; do not change production behavior in this task.

**Interfaces:**
- Consumes: completed Tasks 1–5.
- Produces: automated evidence, manual acceptance record, and final GitNexus scope review.

- [ ] **Step 1: Run the full frontend test suite**

```powershell
dotnet test frontend.tests/FaceVault.Tests.csproj --no-restore
```

Expected: zero failed tests, including burst, terminal ordering, cancellation, navigation snapshot, dispatch policy, and synchronization-context cases.

- [ ] **Step 2: Run the Release build**

```powershell
dotnet build frontend/FaceVault.csproj -c Release -p:Platform=x64 --no-restore
```

Expected: zero errors.

- [ ] **Step 3: Manually verify the Start Scan freeze is gone**

Use a directory large enough to produce at least 1,000 discovery/ingestion updates. Start the Release application and record:

1. Window movement and navigation remain responsive immediately after Start.
2. Progress advances no faster than approximately 10 visible updates per second.
3. Cancel responds during discovery and ingestion.
4. Navigating away and back restores the newest snapshot.
5. Completed, Cancelled, and Error appear immediately.

If the GUI or large fixture is unavailable, mark these items unverified; do not infer success from unit tests.

- [ ] **Step 4: Run final GitNexus review**

Before Task 1, record `git rev-parse HEAD` in the execution ledger as `PLAN_BASE`. Run `detect_changes({scope: "compare", base_ref: PLAN_BASE})` using that exact hash. Review every affected process. Explicitly warn about HIGH or CRITICAL risk even when tests pass.

- [ ] **Step 5: Final handoff**

Report the exact test count, build result, manual acceptance status, affected GitNexus processes, commit list, and any pre-existing dirty generated files. Do not claim the freeze is fixed unless the manual Start Scan acceptance steps were executed successfully.

---

## Self-Review Record

- Spec coverage: root-cause confirmation, context-free stream reads, 100 ms/10 FPS pacing, every-update durable state, immediate terminal state, stale notification prevention, UI-thread-aware dispatch, diagnostics, automated tests, manual acceptance, and GitNexus safety each map to an explicit task.
- Type consistency: scheduler names and signatures are identical across production, test helper, registration, and coordinator tasks.
- Scope: backend/protobuf and frontend restart recovery remain excluded.
- Placeholder scan: no implementation placeholders or undefined production types remain.
