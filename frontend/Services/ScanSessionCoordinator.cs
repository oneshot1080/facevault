using FaceVault.Proto;

namespace FaceVault.Services;

public sealed class ScanSessionCoordinator : IScanSessionCoordinator
{
    private readonly IGrpcService _grpc;
    private readonly Action _scanCompleted;
    private ScanProgressPresenter _presenter = new();
    private readonly object _gate = new();
    private Task? _activeScan;
    private Task? _cancellationTask;
    private bool _completionRaised;

    public ScanSessionSnapshot Current { get; private set; } = ScanSessionSnapshot.Idle;
    public event EventHandler<ScanSessionSnapshot>? StateChanged;

    public ScanSessionCoordinator(IGrpcService grpc, Action scanCompleted)
    { _grpc = grpc; _scanCompleted = scanCompleted; }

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
        EventHandler<ScanSessionSnapshot>? handler;
        ScanSessionSnapshot snapshot;
        Task cancellation;
        lock (_gate)
        {
            if (_activeScan is not { IsCompleted: false } || !Current.IsRunning)
                return Task.CompletedTask;
            if (Current.IsCancelling)
                return _cancellationTask ?? Task.CompletedTask;

            snapshot = Current with { IsCancelling = true, Status = "Cancelling..." };
            Current = snapshot;
            handler = StateChanged;
            cancellation = StopScanAndHandleAsync();
            _cancellationTask = cancellation;
        }
        handler?.Invoke(this, snapshot);
        return cancellation;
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
            // A failed cancellation RPC does not prove that the streamed scan stopped.
            // Keep ownership (and IsRunning) with the active stream until it reaches a
            // terminal update or fails independently.
            PublishCancellationFailureIfStillRunning();
        }
    }

    private void PublishCancellationFailureIfStillRunning()
    {
        // A terminal stream update owns the final snapshot. A delayed RPC
        // failure must not resurrect a completed or failed scan.
        TryPublish(
            current => current with { IsRunning = true, IsCancelling = false, Status = "Error" },
            current => current.IsRunning);
    }

    private async Task RunScanAsync(string path, TaskCompletionSource completion)
    {
        _presenter = new ScanProgressPresenter(); _completionRaised = false;
        Publish(new ScanSessionSnapshot(true, false, path, "Scanning...", null, _presenter.LogText));
        try
        {
            await foreach (var update in _grpc.IngestPhotosAsync(new List<string> { path }))
            {
                _presenter.AppendLog($"{update.StatusMessage} - File: {update.CurrentFile}");
                var cancelled = update.Finished && update.StatusMessage.StartsWith("Scan cancelled", StringComparison.OrdinalIgnoreCase);
                var status = !update.Finished ? (update.StatusMessage.StartsWith("Discovering", StringComparison.OrdinalIgnoreCase) ? "Discovering files..." : "Scanning...")
                    : cancelled ? "Cancelled" : update.Errors > 0 ? "Completed with errors" : "Completed";
                var cancelling = IsCurrentCancelling();
                Publish(new ScanSessionSnapshot(!update.Finished, cancelling && !update.Finished, path, status, update, _presenter.LogText));
                if (update.Finished && !cancelled && !_completionRaised) { _completionRaised = true; _scanCompleted(); }
            }
            if (IsCurrentRunning()) Publish(Current with { IsRunning = false, IsCancelling = false, Status = "Completed" });
        }
        catch
        { Publish(Current with { IsRunning = false, IsCancelling = false, Path = path, Status = "Error" }); }
        finally
        {
            lock (_gate) { _activeScan = null; }
            completion.TrySetResult();
        }
    }

    private bool IsCurrentRunning()
    { lock (_gate) return Current.IsRunning; }

    private bool IsCurrentCancelling()
    { lock (_gate) return Current.IsCancelling; }

    private void Publish(ScanSessionSnapshot snapshot)
    { TryPublish(_ => snapshot); }

    private bool TryPublish(Func<ScanSessionSnapshot, ScanSessionSnapshot> update, Func<ScanSessionSnapshot, bool>? guard = null)
    {
        ScanSessionSnapshot snapshot;
        EventHandler<ScanSessionSnapshot>? handler;
        lock (_gate)
        {
            if (guard is not null && !guard(Current)) return false;
            snapshot = update(Current);
            Current = snapshot;
            handler = StateChanged;
        }
        handler?.Invoke(this, snapshot);
        return true;
    }
}
