using FaceVault.Proto;
using FaceVault.Services;
using FluentAssertions;
using Xunit;

namespace FaceVault.Tests.Services;

public class ScanPageStateMapperTests
{
    [Fact]
    public void Map_RunningSnapshot_EnablesCancelAndRestoresProgress()
    {
        var snapshot = new ScanSessionSnapshot(
            true, false, @"C:\photos", "Scanning...",
            new ProgressUpdate { Total = 10, Processed = 4, CurrentFile = "four.jpg" },
            "line one");

        var view = ScanPageStateMapper.Map(snapshot);

        view.Path.Should().Be(@"C:\photos");
        view.StartEnabled.Should().BeFalse();
        view.CancelEnabled.Should().BeTrue();
        view.ProgressMaximum.Should().Be(10);
        view.ProgressValue.Should().Be(4);
        view.PercentText.Should().Be("40%");
        view.CurrentFileText.Should().Be("Current File: four.jpg");
        view.LogText.Should().Be("line one");
    }

    [Fact]
    public void Map_CancellingSnapshot_DisablesBothCommands()
    {
        var snapshot = new ScanSessionSnapshot(true, true, @"C:\photos", "Cancelling...", null, "");
        var view = ScanPageStateMapper.Map(snapshot);
        view.StartEnabled.Should().BeFalse();
        view.CancelEnabled.Should().BeFalse();
    }
}
