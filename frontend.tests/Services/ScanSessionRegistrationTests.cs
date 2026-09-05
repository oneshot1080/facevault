using System;
using System.Threading.Tasks;
using FaceVault.Services;
using FluentAssertions;
using NSubstitute;
using Xunit;

namespace FaceVault.Tests.Services;

public class ScanSessionRegistrationTests
{
    [Fact]
    public void CreateScanSession_ReturnsSingleCoordinatorInstancePerCallSite()
    {
        var backend = Substitute.For<IBackendClient>();
        var completed = 0;

        var session = ScanSessionRegistration.Create(backend, () => completed++);

        session.Should().BeOfType<ScanSessionCoordinator>();
        session.Current.Should().Be(ScanSessionSnapshot.Idle);
    }

    [Fact]
    public async Task Create_WithScheduler_UsesSuppliedSchedulerForPendingRunningNotification()
    {
        var backend = Substitute.For<IBackendClient>();
        backend.StartScanAsync(Arg.Any<ScanStartRequest>())
            .Returns(Task.FromResult(new OperationDto("op-1", "scan", true, false, false, 2, 1, 0, 0, 0, 0, "file1.jpg", "Ingesting file 1/2")));
        var scheduler = new ManualScanNotificationScheduler();
        var session = ScanSessionRegistration.Create(backend, () => { }, scheduler);

        var running = session.StartAsync("x");
        await WaitUntilAsync(() => session.Current.LatestProgress?.Processed == 1);

        scheduler.PendingCount.Should().BeGreaterThan(0);
    }

    private static async Task WaitUntilAsync(Func<bool> predicate)
    {
        for (var i = 0; i < 100 && !predicate(); i++)
            await Task.Delay(10);
        predicate().Should().BeTrue();
    }
}
