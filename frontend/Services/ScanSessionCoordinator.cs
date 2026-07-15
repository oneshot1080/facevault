using FaceVault.Proto;

namespace FaceVault.Services;

public sealed class ScanSessionCoordinator : IScanSessionCoordinator
{
    private readonly IGrpcService _grpc;
    private readonly Action _scanCompleted;
    private ScanProgressPresenter _presenter = new();
    private readonly object _gate = new();
    private Task? _activeScan;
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
            _activeScan = RunScanAsync(path);
            return _activeScan;
        }
    }

    public async Task CancelAsync()
    {
        lock (_gate)
        {
            if (_activeScan is null || _activeScan.IsCompleted || !Current.IsRunning) return;
            Publish(Current with { IsCancelling = true, Status = "Cancelling..." });
        }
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
        lock (_gate)
        {
            // A terminal stream update owns the final snapshot. A delayed RPC
            // failure must not resurrect a completed or failed scan.
            if (!Current.IsRunning) return;
            Publish(Current with { IsRunning = true, IsCancelling = false, Status = "Cancel failed; scan still running" });
        }
    }

    private async Task RunScanAsync(string path)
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
                Publish(new ScanSessionSnapshot(!update.Finished, Current.IsCancelling && !update.Finished, path, status, update, _presenter.LogText));
                if (update.Finished && !cancelled && !_completionRaised) { _completionRaised = true; _scanCompleted(); }
            }
            if (Current.IsRunning) Publish(Current with { IsRunning = false, IsCancelling = false, Status = "Completed" });
        }
        catch
        { Publish(Current with { IsRunning = false, IsCancelling = false, Path = path, Status = "Error" }); }
        finally { lock (_gate) { _activeScan = null; } }
    }

    private void Publish(ScanSessionSnapshot snapshot)
    { Current = snapshot; StateChanged?.Invoke(this, snapshot); }
}
