using System;
using System.Threading;
using System.Threading.Tasks;

namespace FaceVault.Services;

public sealed class ScanSessionCoordinator : IScanSessionCoordinator
{
    private static readonly TimeSpan NotificationInterval = TimeSpan.FromMilliseconds(100);
    private readonly IBackendClient _backend;
    private readonly Action _scanCompleted;
    private readonly IScanNotificationScheduler _notificationScheduler;
    private ScanProgressPresenter _presenter = new();
    private readonly object _gate = new();
    private readonly object _deliveryGate = new();
    private Task? _activeScan;
    private Task? _cancellationTask;
    private string? _activeOperationId;
    private CancellationTokenSource? _scanCts;
    private bool _completionRaised;
    private DateTimeOffset _lastNotificationUtc = DateTimeOffset.MinValue;
    private CancellationTokenSource? _pendingNotification;
    private long _notificationGeneration;
    private long _receivedProgressCount;
    private long _emittedNotificationCount;

    public ScanSessionSnapshot Current { get; private set; } = ScanSessionSnapshot.Idle;
    public event EventHandler<ScanSessionSnapshot>? StateChanged;

    public ScanSessionCoordinator(IBackendClient backend, Action scanCompleted)
        : this(backend, scanCompleted, new SystemScanNotificationScheduler())
    {
    }

    public ScanSessionCoordinator(
        IBackendClient backend,
        Action scanCompleted,
        IScanNotificationScheduler notificationScheduler)
    {
        _backend = backend;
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
            _scanCts = new CancellationTokenSource();
            _ = RunScanAsync(path, completion, _scanCts);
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
        string? opId;
        lock (_gate) { opId = _activeOperationId; }
        if (string.IsNullOrEmpty(opId)) return;
        OperationDto progress;
        try { progress = await _backend.GetOperationAsync(opId).ConfigureAwait(false); }
        catch { return; }

        NotificationPlan plan;
        ScanSessionSnapshot snapshot;
        lock (_gate)
        {
            if (!Current.IsRunning) return;
            var latest = Current.LatestProgress;
            if (latest is not null &&
                (progress.Processed < latest.Processed || progress.Total < latest.Total))
                return;
            snapshot = Current with { LatestProgress = progress };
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
            string? opId;
            lock (_gate) { opId = _activeOperationId; }
            if (!string.IsNullOrEmpty(opId))
            {
                var response = await _backend.CancelOperationAsync(opId).ConfigureAwait(false);
                if (!response.Success)
                    PublishCancellationFailureIfStillRunning();
            }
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

    private async Task RunScanAsync(string path, TaskCompletionSource completion, CancellationTokenSource pollCts)
    {
        _presenter = new ScanProgressPresenter();
        _completionRaised = false;
        _receivedProgressCount = 0;
        _emittedNotificationCount = 0;
        UpdateCurrent(new ScanSessionSnapshot(true, false, path, "Scanning...", null, _presenter.LogText), terminal: false);
        string? opId = null;
        try
        {
            var startResponse = await _backend.StartScanAsync(new ScanStartRequest(new[] { path }, false)).ConfigureAwait(false);
            opId = startResponse.Id;
            lock (_gate)
            {
                _activeOperationId = opId;
            }

            ProcessProgressUpdate(path, startResponse, out var isTerminal);
            if (isTerminal) return;

            while (!pollCts.Token.IsCancellationRequested)
            {
                try
                {
                    await _notificationScheduler.DelayAsync(TimeSpan.FromMilliseconds(750), pollCts.Token).ConfigureAwait(false);
                }
                catch (OperationCanceledException) when (pollCts.IsCancellationRequested)
                {
                    break;
                }

                OperationDto update;
                try
                {
                    update = await _backend.GetOperationAsync(opId).ConfigureAwait(false);
                }
                catch (Exception ex)
                {
                    var failure = new OperationDto(
                        opId, "scan", false, true, false, 0, 0, 0, 0, 0, 1, string.Empty, $"Scan failed: {ex.Message}");
                    UpdateCurrent(Current with { IsRunning = false, IsCancelling = false, Path = path, Status = "Error", LatestProgress = failure }, terminal: true);
                    return;
                }

                ProcessProgressUpdate(path, update, out isTerminal);
                if (isTerminal) return;
            }
        }
        catch (Exception exception)
        {
            var failure = new OperationDto(
                opId ?? string.Empty, "scan", false, true, false, 0, 0, 0, 0, 0, 1, string.Empty, $"Scan failed: {exception.Message}");
            UpdateCurrent(Current with { IsRunning = false, IsCancelling = false, Path = path, Status = "Error", LatestProgress = failure }, terminal: true);
        }
        finally
        {
            lock (_gate)
            {
                _activeScan = null;
                _activeOperationId = null;
            }
            completion.TrySetResult();
        }
    }

    private void ProcessProgressUpdate(string path, OperationDto update, out bool terminal)
    {
        Interlocked.Increment(ref _receivedProgressCount);
        if (update.FileLogs is { Count: > 0 })
        {
            _presenter = new ScanProgressPresenter();
            foreach (var line in update.FileLogs)
                _presenter.AppendLog(line);
        }
        else if (!string.IsNullOrEmpty(update.StatusMessage) || !string.IsNullOrEmpty(update.CurrentFile))
        {
            _presenter.AppendLog($"{update.StatusMessage} - File: {update.CurrentFile}");
        }
        var cancelled = update.Cancelled || (update.Finished && update.StatusMessage.StartsWith("Scan cancelled", StringComparison.OrdinalIgnoreCase));
        var status = !update.Finished
            ? (update.StatusMessage.StartsWith("Discovering", StringComparison.OrdinalIgnoreCase) ? "Discovering files..." : "Scanning...")
            : cancelled ? "Cancelled" : update.Errors > 0 ? "Completed with errors" : "Completed";
        var cancelling = IsCurrentCancelling();
        terminal = update.Finished || update.Cancelled;
        UpdateCurrent(new ScanSessionSnapshot(!terminal, cancelling && !terminal, path, status, update, _presenter.LogText), terminal);
        if (terminal && !cancelled && !_completionRaised)
        {
            _completionRaised = true;
            _scanCompleted();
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
