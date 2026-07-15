using FaceVault.Services;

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
