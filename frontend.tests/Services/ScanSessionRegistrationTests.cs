using FaceVault.Services;
using FluentAssertions;
using NSubstitute;
using FaceVault.Proto;
using System.Threading.Channels;
using Xunit;

namespace FaceVault.Tests.Services;

public class ScanSessionRegistrationTests
{
    [Fact]
    public void CreateScanSession_ReturnsSingleCoordinatorInstancePerCallSite()
    {
        var grpc = Substitute.For<IGrpcService>();
        var completed = 0;

        var session = ScanSessionRegistration.Create(grpc, () => completed++);

        session.Should().BeOfType<ScanSessionCoordinator>();
        session.Current.Should().Be(ScanSessionSnapshot.Idle);
    }

    [Fact]
    public async Task Create_WithScheduler_UsesSuppliedSchedulerForPendingRunningNotification()
    {
        var grpc = Substitute.For<IGrpcService>();
        var updates = Channel.CreateUnbounded<ProgressUpdate>();
        grpc.IngestPhotosAsync(Arg.Any<List<string>>()).Returns(_ => ReadUpdates(updates.Reader));
        var scheduler = new ManualScanNotificationScheduler();
        var session = ScanSessionRegistration.Create(grpc, () => { }, scheduler);

        var running = session.StartAsync("x");
        await updates.Writer.WriteAsync(new ProgressUpdate { Processed = 1, Total = 2, StatusMessage = "Ingesting file 1/2" });
        await WaitUntilAsync(() => session.Current.LatestProgress?.Processed == 1);

        scheduler.PendingCount.Should().BeGreaterThan(0);
        updates.Writer.TryComplete();
        await running;
    }

    private static async IAsyncEnumerable<ProgressUpdate> ReadUpdates(ChannelReader<ProgressUpdate> reader)
    {
        await foreach (var update in reader.ReadAllAsync())
            yield return update;
    }

    private static async Task WaitUntilAsync(Func<bool> predicate)
    {
        for (var i = 0; i < 100 && !predicate(); i++)
            await Task.Delay(10);
        predicate().Should().BeTrue();
    }
}
