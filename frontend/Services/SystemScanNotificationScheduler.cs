namespace FaceVault.Services;

public sealed class SystemScanNotificationScheduler : IScanNotificationScheduler
{
    public DateTimeOffset UtcNow => DateTimeOffset.UtcNow;

    public Task DelayAsync(TimeSpan delay, CancellationToken cancellationToken) =>
        Task.Delay(delay, cancellationToken);
}
