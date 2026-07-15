using FaceVault.Proto;

namespace FaceVault.Services;

public sealed record ScanPageViewState(
    string Path,
    string Status,
    bool StartEnabled,
    bool CancelEnabled,
    double ProgressMaximum,
    double ProgressValue,
    string PercentText,
    string CurrentFileText,
    string SummaryText,
    string LogText);

public static class ScanPageStateMapper
{
    public static ScanPageViewState Map(ScanSessionSnapshot snapshot)
    {
        ArgumentNullException.ThrowIfNull(snapshot);
        var progress = snapshot.LatestProgress;
        var maximum = progress?.Total ?? 0;
        var value = progress?.Processed ?? 0;
        var percent = maximum > 0 ? (int)((double)value / maximum * 100) : 0;
        return new ScanPageViewState(
            snapshot.Path,
            snapshot.Status,
            !snapshot.IsRunning,
            snapshot.IsRunning && !snapshot.IsCancelling,
            maximum,
            value,
            $"{percent}%",
            progress is null ? string.Empty : $"Current File: {progress.CurrentFile}",
            progress is null ? ScanProgressPresenter.FormatSummary(new ProgressUpdate()) : ScanProgressPresenter.FormatSummary(progress),
            snapshot.LogText);
    }
}
