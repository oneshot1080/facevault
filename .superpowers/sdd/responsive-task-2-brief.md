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

