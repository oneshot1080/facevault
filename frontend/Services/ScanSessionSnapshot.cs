using FaceVault.Proto;

namespace FaceVault.Services;

public sealed record ScanSessionSnapshot(
    bool IsRunning,
    bool IsCancelling,
    string Path,
    string Status,
    ProgressUpdate? LatestProgress,
    string LogText)
{
    public static ScanSessionSnapshot Idle { get; } =
        new(false, false, string.Empty, "Idle", null, string.Empty);
}
