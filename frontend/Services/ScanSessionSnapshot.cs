namespace FaceVault.Services;

public sealed record ScanSessionSnapshot(
    bool IsRunning,
    bool IsCancelling,
    string Path,
    string Status,
    OperationDto? LatestProgress,
    string LogText)
{
    public static ScanSessionSnapshot Idle { get; } =
        new(false, false, string.Empty, "Idle", null, string.Empty);
}
