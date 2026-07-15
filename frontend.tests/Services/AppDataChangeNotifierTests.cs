using FaceVault.Services;
using Xunit;

namespace FaceVault.Tests.Services;

public sealed class AppDataChangeNotifierTests
{
    [Fact]
    public void PublishScanCompleted_raises_scan_completed()
    {
        var raised = 0;
        EventHandler handler = (_, _) => raised++;
        AppDataChangeNotifier.ScanCompleted += handler;
        try
        {
            AppDataChangeNotifier.PublishScanCompleted();
            Assert.Equal(1, raised);
        }
        finally
        {
            AppDataChangeNotifier.ScanCompleted -= handler;
        }
    }
}
