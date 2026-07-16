namespace FaceVault.Services;

public interface IScanSessionCoordinator
{
    ScanSessionSnapshot Current { get; }
    event EventHandler<ScanSessionSnapshot>? StateChanged;
    Task StartAsync(string path);
    Task CancelAsync();
    Task RefreshProgressAsync();
}
