namespace FaceVault.Services;

public static class AppDataChangeNotifier
{
    public static event EventHandler? ScanCompleted;

    public static void PublishScanCompleted() => ScanCompleted?.Invoke(null, EventArgs.Empty);
}
