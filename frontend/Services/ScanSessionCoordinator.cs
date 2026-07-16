using FaceVault.Proto;

namespace FaceVault.Services;

public sealed class ScanSessionCoordinator : IScanSessionCoordinator
{
    private static readonly TimeSpan NotificationInterval = TimeSpan.FromMilliseconds(100);
    private readonly IGrpcService _grpc;
    private readonly Action _scanCompleted;
    private readonly IScanNotificationScheduler _notificationScheduler;
    private ScanProgressPresenter _presenter = new();
    private readonly object _gate = new();
    private readonly object _deliveryGate = new();
    private Task? _activeScan;
    private Task? _cancellationTask;
    private bool _completionRaised;
    private DateTimeOffset _lastNotificationUtc = DateTimeOffset.MinValue;
    private CancellationTokenSource? _pendingNotification;
    private long _notificationGeneration;
    private long _receivedProgressCount;
    private long _emittedNotificationCount;

    public ScanSessionSnapshot Current { get; private set; } = ScanSessionSnapshot.Idle;
    public event EventHandler<ScanSessionSnapshot>? StateChanged;

    public ScanSessionCoordinator(IGrpcService grpc, Action scanCompleted)
        : this(grpc, scanCompleted, new SystemScanNotificationScheduler())
    {
    }

    public ScanSessionCoordinator(
        IGrpcService grpc,
        Action scanCompleted,
        IScanNotificationScheduler notificationScheduler)
    {
        _grpc = grpc;
        _scanCompleted = scanCompleted;
        _notificationScheduler = notificationScheduler;
    }

    public Task StartAsync(string path)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(path);
        lock (_gate)
        {
            if (_activeScan is { IsCompleted: false }) return Task.CompletedTask;
            var completion = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            _activeScan = completion.Task;
            _cancellationTask = null;
            _ = RunScanAsync(path, completion);
            return completion.Task;
        }
    }

    public Task CancelAsync()
    {
        NotificationPlan plan;
        ScanSessionSnapshot snapshot;
        TaskCompletionSource completion;
        lock (_gate)
        {
            if (_activeScan is not { IsCompleted: false } || !Current.IsRunning)
                return Task.CompletedTask;
            if (Current.IsCancelling)
                return _cancellationTask ?? Task.CompletedTask;

            snapshot = Current with { IsCancelling = true, Status = "Cancelling..." };
            Current = snapshot;
            plan = CreateNotificationPlanLocked(snapshot, terminal: false);
            completion = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            _cancellationTask = completion.Task;
        }
        ExecuteNotificationPlan(plan, snapshot, terminal: false);
        _ = StopScanAndCompleteAsync(completion);
        return completion.Task;
    }

    public async Task RefreshProgressAsync()
    {
        ScanProgressResponse progress;
        try { progress = await _grpc.GetScanProgressAsync().ConfigureAwait(false); }
        catch { return; }
        var update = new ProgressUpdate {
            Total = progress.Total,
            Processed = progress.Processed,
            Moved = progress.Moved,
            CurrentFile = progress.CurrentFile,
            Finished = false,
            StatusMessage = "Scanning..."
        };
        NotificationPlan plan;
        ScanSessionSnapshot snapshot;
        lock (_gate)
        {
            // Re-check and apply under the same lock: a stream terminal update
            // may arrive while the RPC was in flight.
            if (!Current.IsRunning) return;
            var latest = Current.LatestProgress;
            if (latest is not null &&
                (progress.Processed < latest.Processed || progress.Total < latest.Total))
                return;
            snapshot = Current with { LatestProgress = update };
            Current = snapshot;
            plan = CreateNotificationPlanLocked(snapshot, terminal: false);
        }
        ExecuteNotificationPlan(plan, snapshot, terminal: false);
    }

    private async Task StopScanAndCompleteAsync(TaskCompletionSource completion)
    {
        await StopScanAndHandleAsync();
        completion.TrySetResult();
    }

    private async Task StopScanAndHandleAsync()
    {
        try
        {
            var response = await _grpc.StopScanAsync();
            if (!response.Success)
                PublishCancellationFailureIfStillRunning();
        }
        catch
        {
            PublishCancellationFailureIfStillRunning();
        }
    }

    private void PublishCancellationFailureIfStillRunning()
    {
        TryPublish(
            current => current with { IsRunning = true, IsCancelling = false, Status = "Error" },
            current => current.IsRunning,
            terminal: true);
    }

    private async Task RunScanAsync(string path, TaskCompletionSource completion)
    {
        _presenter = new ScanProgressPresenter();
        _completionRaised = false;
        _receivedProgressCount = 0;
        _emittedNotificationCount = 0;
        UpdateCurrent(new ScanSessionSnapshot(true, false, path, "Scanning...", null, _presenter.LogText), terminal: false);
        try
        {
            await foreach (var update in _grpc
                .IngestPhotosAsync(new List<string> { path })
                .ConfigureAwait(false))
            {
                Interlocked.Increment(ref _receivedProgressCount);
                _presenter.AppendLog($"{update.StatusMessage} - File: {update.CurrentFile}");
                var cancelled = update.Finished && update.StatusMessage.StartsWith("Scan cancelled", StringComparison.OrdinalIgnoreCase);
                var status = !update.Finished ? (update.StatusMessage.StartsWith("Discovering", StringComparison.OrdinalIgnoreCase) ? "Discovering files..." : "Scanning...")
                    : cancelled ? "Cancelled" : update.Errors > 0 ? "Completed with errors" : "Completed";
                var cancelling = IsCurrentCancelling();
                var terminal = update.Finished;
                UpdateCurrent(new ScanSessionSnapshot(!terminal, cancelling && !terminal, path, status, update, _presenter.LogText), terminal);
                if (terminal && !cancelled && !_completionRaised)
                {
                    _completionRaised = true;
                    _scanCompleted();
                }
            }
            if (IsCurrentRunning())
                UpdateCurrent(Current with { IsRunning = false, IsCancelling = false, Status = "Completed" }, terminal: true);
        }
        catch (Exception exception)
        {
            var failure = new ProgressUpdate { Finished = true, Errors = 1,
                StatusMessage = $"Scan failed: {exception.Message}" };
            UpdateCurrent(Current with { IsRunning = false, IsCancelling = false,
                Path = path, Status = "Error", LatestProgress = failure }, terminal: true);
        }
        finally
        {
            lock (_gate) { _activeScan = null; }
            completion.TrySetResult();
        }
    }

    private bool IsCurrentRunning()
    {
        lock (_gate) return Current.IsRunning;
    }

    private bool IsCurrentCancelling()
    {
        lock (_gate) return Current.IsCancelling;
    }

    private void UpdateCurrent(ScanSessionSnapshot snapshot, bool terminal)
    {
        NotificationPlan plan;
        lock (_gate)
        {
            Current = snapshot;
            plan = CreateNotificationPlanLocked(snapshot, terminal);
        }
        ExecuteNotificationPlan(plan, snapshot, terminal);
    }

    private bool TryPublish(
        Func<ScanSessionSnapshot, ScanSessionSnapshot> update,
        Func<ScanSessionSnapshot, bool>? guard = null,
        bool terminal = false)
    {
        ScanSessionSnapshot snapshot;
        NotificationPlan plan;
        lock (_gate)
        {
            if (guard is not null && !guard(Current)) return false;
            snapshot = update(Current);
            Current = snapshot;
            plan = CreateNotificationPlanLocked(snapshot, terminal);
        }
        ExecuteNotificationPlan(plan, snapshot, terminal);
        return true;
    }

    private NotificationPlan CreateNotificationPlanLocked(ScanSessionSnapshot snapshot, bool terminal)
    {
        if (terminal)
        {
            var pending = _pendingNotification;
            _pendingNotification = null;
            _lastNotificationUtc = _notificationScheduler.UtcNow;
            _notificationGeneration++;
            _emittedNotificationCount++;
            return new NotificationPlan(StateChanged, pending, TimeSpan.Zero, null, _notificationGeneration);
        }

        if (_pendingNotification is not null)
            return default;

        var elapsed = _notificationScheduler.UtcNow - _lastNotificationUtc;
        if (elapsed >= NotificationInterval)
        {
            _lastNotificationUtc = _notificationScheduler.UtcNow;
            _emittedNotificationCount++;
            return new NotificationPlan(StateChanged, null, TimeSpan.Zero, null, _notificationGeneration);
        }

        var pendingToStart = new CancellationTokenSource();
        _pendingNotification = pendingToStart;
        return new NotificationPlan(null, null, NotificationInterval - elapsed, pendingToStart, _notificationGeneration);
    }

    private void ExecuteNotificationPlan(NotificationPlan plan, ScanSessionSnapshot snapshot, bool terminal)
    {
        plan.PendingToCancel?.Cancel();
        NotifySubscribers(plan.ImmediateHandler, snapshot, plan.Generation);
        if (plan.PendingToStart is not null)
            _ = EmitLatestAfterDelayAsync(plan.Delay, plan.PendingToStart, plan.Generation);
        if (terminal)
            System.Diagnostics.Debug.WriteLine($"Scan notifications: received={_receivedProgressCount}, emitted={_emittedNotificationCount}");
    }

    private async Task EmitLatestAfterDelayAsync(
        TimeSpan delay,
        CancellationTokenSource pending,
        long generation)
    {
        try
        {
            await _notificationScheduler.DelayAsync(delay, pending.Token).ConfigureAwait(false);
        }
        catch (OperationCanceledException) when (pending.IsCancellationRequested)
        {
            return;
        }
        catch (Exception exception)
        {
            System.Diagnostics.Debug.WriteLine($"Scan notification scheduling failed: {exception}");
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
        NotifySubscribers(handler, snapshot, generation);
    }

    private void NotifySubscribers(
        EventHandler<ScanSessionSnapshot>? handler,
        ScanSessionSnapshot snapshot,
        long generation)
    {
        if (handler is null) return;
        lock (_deliveryGate)
        {
            lock (_gate)
            {
                if (generation != _notificationGeneration) return;
            }
            foreach (EventHandler<ScanSessionSnapshot> subscriber in handler.GetInvocationList())
            {
                try
                {
                    subscriber(this, snapshot);
                }
                catch (Exception exception)
                {
                    System.Diagnostics.Debug.WriteLine($"Scan state subscriber failed: {exception}");
                }
            }
        }
    }

    private readonly record struct NotificationPlan(
        EventHandler<ScanSessionSnapshot>? ImmediateHandler,
        CancellationTokenSource? PendingToCancel,
        TimeSpan Delay,
        CancellationTokenSource? PendingToStart,
        long Generation);
}
