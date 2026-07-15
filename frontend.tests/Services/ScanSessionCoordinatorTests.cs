using FaceVault.Services;
using FluentAssertions;
using Xunit;

namespace FaceVault.Tests.Services;

public class ScanSessionCoordinatorTests
{
    [Fact]
    public void InitialSnapshot_IsIdleAndEmpty()
    {
        var snapshot = ScanSessionSnapshot.Idle;

        snapshot.IsRunning.Should().BeFalse();
        snapshot.IsCancelling.Should().BeFalse();
        snapshot.Path.Should().BeEmpty();
        snapshot.Status.Should().Be("Idle");
        snapshot.LatestProgress.Should().BeNull();
        snapshot.LogText.Should().BeEmpty();
    }
}
