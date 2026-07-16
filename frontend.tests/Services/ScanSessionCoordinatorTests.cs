using FaceVault.Services;
using FaceVault.Proto;
using FluentAssertions;
using NSubstitute;
using System.Collections.Generic;
using System.Threading.Channels;
using Xunit;

namespace FaceVault.Tests.Services;

public class ManualScanNotificationSchedulerTests
{
    [Fact]
    public void ManualScheduler_AdvanceBy99Milliseconds_Leaves100MillisecondDelayIncomplete()
    {
        var scheduler = new ManualScanNotificationScheduler();
        var delay = scheduler.DelayAsync(TimeSpan.FromMilliseconds(100), CancellationToken.None);

        scheduler.AdvanceBy(TimeSpan.FromMilliseconds(99));

        delay.IsCompleted.Should().BeFalse();
        scheduler.UtcNow.Should().Be(DateTimeOffset.UnixEpoch.AddMilliseconds(99));
    }

    [Fact]
    public void ManualScheduler_AdvanceByRemainingMillisecond_Completes100MillisecondDelay()
    {
        var scheduler = new ManualScanNotificationScheduler();
        var delay = scheduler.DelayAsync(TimeSpan.FromMilliseconds(100), CancellationToken.None);
        scheduler.AdvanceBy(TimeSpan.FromMilliseconds(99));

        scheduler.AdvanceBy(TimeSpan.FromMilliseconds(1));

        delay.IsCompletedSuccessfully.Should().BeTrue();
    }

    [Fact]
    public void ManualScheduler_AdvanceAfterCancellation_CancelsDelay()
    {
        var scheduler = new ManualScanNotificationScheduler();
        using var cancellation = new CancellationTokenSource();
        var delay = scheduler.DelayAsync(TimeSpan.FromMilliseconds(100), cancellation.Token);
        cancellation.Cancel();

        scheduler.AdvanceBy(TimeSpan.FromMilliseconds(100));

        delay.IsCanceled.Should().BeTrue();
    }

}

public class ScanSessionCoordinatorTests
{

    private sealed class CountingSynchronizationContext : SynchronizationContext
    {
        private int _postCount;

        public int PostCount => Volatile.Read(ref _postCount);

        public override void Post(SendOrPostCallback callback, object? state)
        {
            Interlocked.Increment(ref _postCount);
            ThreadPool.QueueUserWorkItem(_ => callback(state));
        }
    }

    private static async IAsyncEnumerable<ProgressUpdate> ReadUpdates(ChannelReader<ProgressUpdate> reader)
    {
        await foreach (var update in reader.ReadAllAsync()) yield return update;
    }

    private static async IAsyncEnumerable<ProgressUpdate> ReadUpdatesWithoutContext(ChannelReader<ProgressUpdate> reader)
    {
        await foreach (var update in reader.ReadAllAsync().ConfigureAwait(false))
            yield return update;
    }

    private static (IGrpcService Grpc, Channel<ProgressUpdate> Updates) CreateControlledGrpc()
    {
        var grpc = Substitute.For<IGrpcService>();
        var updates = Channel.CreateUnbounded<ProgressUpdate>();
        grpc.IngestPhotosAsync(Arg.Any<List<string>>()).Returns(_ => ReadUpdates(updates.Reader));
        grpc.StopScanAsync().Returns(Task.FromResult(new ActionResponse { Success = true }));
        return (grpc, updates);
    }

    private static async Task WaitUntilAsync(Func<bool> predicate)
    {
        for (var i = 0; i < 100 && !predicate(); i++) await Task.Delay(10);
        predicate().Should().BeTrue();
    }

    [Fact]
    public async Task StartAsync_StreamProcessing_DoesNotPostToCapturedSynchronizationContext()
    {
        var grpc = Substitute.For<IGrpcService>();
        var updates = Channel.CreateUnbounded<ProgressUpdate>();
        grpc.IngestPhotosAsync(Arg.Any<List<string>>()).Returns(_ => ReadUpdatesWithoutContext(updates.Reader));
        var coordinator = new ScanSessionCoordinator(grpc, () => { });
        var originalContext = SynchronizationContext.Current;
        var context = new CountingSynchronizationContext();

        try
        {
            SynchronizationContext.SetSynchronizationContext(context);
            var running = coordinator.StartAsync("x");
            SynchronizationContext.SetSynchronizationContext(originalContext);

            await Task.Run(() =>
            {
                updates.Writer.TryWrite(new ProgressUpdate { StatusMessage = "Ingesting file 1/1" });
                updates.Writer.TryComplete();
            });

            await running.WaitAsync(TimeSpan.FromSeconds(2));
            context.PostCount.Should().Be(0);
        }
        finally
        {
            SynchronizationContext.SetSynchronizationContext(originalContext);
        }
    }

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

    [Fact] public async Task StartAsync_UpdatesCurrentWithoutAnySubscriber() { var (grpc, updates) = CreateControlledGrpc(); var coordinator = new ScanSessionCoordinator(grpc, () => { }); var running = coordinator.StartAsync(@"C:\photos"); await updates.Writer.WriteAsync(new ProgressUpdate { Total=10, Processed=4, CurrentFile="four.jpg", StatusMessage="Ingesting file 4/10" }); await WaitUntilAsync(() => coordinator.Current.LatestProgress?.Processed == 4); coordinator.Current.IsRunning.Should().BeTrue(); coordinator.Current.Path.Should().Be(@"C:\photos"); coordinator.Current.LatestProgress!.CurrentFile.Should().Be("four.jpg"); updates.Writer.TryComplete(); await running; }
    [Fact] public async Task LateReader_SeesLatestSnapshot() { var (grpc, updates) = CreateControlledGrpc(); var coordinator = new ScanSessionCoordinator(grpc, () => { }); var running = coordinator.StartAsync(@"C:\photos"); await updates.Writer.WriteAsync(new ProgressUpdate { Total=8, Processed=3 }); await WaitUntilAsync(() => coordinator.Current.LatestProgress?.Processed == 3); coordinator.Current.LatestProgress!.Processed.Should().Be(3); updates.Writer.TryComplete(); await running; }
    [Fact] public async Task CancelAsync_SetsCancellingAndCallsBackendOnce() { var (grpc, updates) = CreateControlledGrpc(); var coordinator = new ScanSessionCoordinator(grpc, () => { }); var running = coordinator.StartAsync(@"C:\photos"); await coordinator.CancelAsync(); await grpc.Received(1).StopScanAsync(); coordinator.Current.IsCancelling.Should().BeTrue(); updates.Writer.TryComplete(); await running; }
    [Fact]
    public async Task ConcurrentCancelAsync_CallsBackendOnceAndAllCallersComplete()
    {
        var (grpc, updates) = CreateControlledGrpc();
        var stop = new TaskCompletionSource<ActionResponse>(TaskCreationOptions.RunContinuationsAsynchronously);
        grpc.StopScanAsync().Returns(stop.Task);
        var coordinator = new ScanSessionCoordinator(grpc, () => { });
        var running = coordinator.StartAsync("x");

        var first = coordinator.CancelAsync();
        await WaitUntilAsync(() => coordinator.Current.IsCancelling);
        var second = coordinator.CancelAsync();

        await Task.Delay(50);
        stop.SetResult(new ActionResponse { Success = true });
        await Task.WhenAll(first, second);

        await grpc.Received(1).StopScanAsync();
        coordinator.Current.IsCancelling.Should().BeTrue();
        updates.Writer.TryComplete();
        await running;
    }
    [Fact] public async Task ConcurrentStart_DoesNotOpenSecondStream() { var (grpc, updates) = CreateControlledGrpc(); var coordinator = new ScanSessionCoordinator(grpc, () => { }); var first = coordinator.StartAsync(@"C:\one"); await coordinator.StartAsync(@"C:\two"); grpc.Received(1).IngestPhotosAsync(Arg.Any<List<string>>()); coordinator.Current.Path.Should().Be(@"C:\one"); updates.Writer.TryComplete(); await first; }
    [Fact]
    public async Task StateChangedReentrantStart_DoesNotOpenSecondStream()
    {
        var (grpc, updates) = CreateControlledGrpc();
        var coordinator = new ScanSessionCoordinator(grpc, () => { });
        var reentered = false;
        Task? reentrantStart = null;
        coordinator.StateChanged += (_, snapshot) =>
        {
            if (snapshot.IsRunning && !reentered)
            {
                reentered = true;
                reentrantStart = coordinator.StartAsync("reentrant");
            }
        };

        var first = coordinator.StartAsync("first");
        updates.Writer.TryComplete();
        await first;
        if (reentrantStart is not null) await reentrantStart;

        grpc.Received(1).IngestPhotosAsync(Arg.Any<List<string>>());
    }
    [Fact] public async Task TerminalSuccess_InvokesCompletionOnce() { var (grpc, updates) = CreateControlledGrpc(); var completed=0; var c=new ScanSessionCoordinator(grpc,()=>completed++); var run=c.StartAsync("x"); await updates.Writer.WriteAsync(new ProgressUpdate { Finished=true, Processed=1, Total=1, StatusMessage="Done"}); updates.Writer.TryComplete(); await run; completed.Should().Be(1); c.Current.Status.Should().Be("Completed"); c.Current.IsRunning.Should().BeFalse(); }
    [Fact] public async Task TerminalCancellation_DoesNotInvokeCompletion() { var (grpc, updates) = CreateControlledGrpc(); var completed=0; var c=new ScanSessionCoordinator(grpc,()=>completed++); var run=c.StartAsync("x"); await updates.Writer.WriteAsync(new ProgressUpdate { Finished=true, StatusMessage="Scan cancelled"}); updates.Writer.TryComplete(); await run; completed.Should().Be(0); c.Current.Status.Should().Be("Cancelled"); }
    [Fact] public async Task ExceptionPublishesError() { var grpc=Substitute.For<IGrpcService>(); grpc.IngestPhotosAsync(Arg.Any<List<string>>()).Returns(_ => Throwing()); var c=new ScanSessionCoordinator(grpc,()=>{}); await c.StartAsync("x"); c.Current.Status.Should().Be("Error"); c.Current.IsRunning.Should().BeFalse(); }

    [Fact]
    public async Task RefreshProgress_DoesNotOverwriteCompletedStreamSnapshot()
    {
        var (grpc, updates) = CreateControlledGrpc();
        grpc.GetScanProgressAsync().Returns(new ScanProgressResponse { Total = 0, Processed = 0 });
        var c = new ScanSessionCoordinator(grpc, () => { });
        var run = c.StartAsync("x");
        await updates.Writer.WriteAsync(new ProgressUpdate { Total = 4, Processed = 4, Finished = true, StatusMessage = "Done" });
        updates.Writer.TryComplete();
        await run;
        await c.RefreshProgressAsync();
        c.Current.Status.Should().Be("Completed");
        c.Current.LatestProgress!.Processed.Should().Be(4);
    }

    [Fact]
    public async Task RefreshProgress_DoesNotRegressActiveStreamSnapshot()
    {
        var (grpc, updates) = CreateControlledGrpc();
        grpc.GetScanProgressAsync().Returns(new ScanProgressResponse { Total = 2, Processed = 1 });
        var c = new ScanSessionCoordinator(grpc, () => { });
        var run = c.StartAsync("x");
        await updates.Writer.WriteAsync(new ProgressUpdate { Total = 5, Processed = 3, StatusMessage = "Ingesting" });
        await WaitUntilAsync(() => c.Current.LatestProgress?.Processed == 3);
        await c.RefreshProgressAsync();
        c.Current.LatestProgress!.Processed.Should().Be(3);
        c.Current.LatestProgress.Total.Should().Be(5);
        updates.Writer.TryComplete();
        await run;
    }
    [Fact]
    public async Task CancelAsync_WhenStopRpcFails_KeepsStreamRunningAndSurfacesFailure()
    {
        var (grpc, updates) = CreateControlledGrpc();
        grpc.StopScanAsync().Returns(Task.FromException<ActionResponse>(new InvalidOperationException("stop failed")));
        var coordinator = new ScanSessionCoordinator(grpc, () => { });
        var running = coordinator.StartAsync("x");

        await coordinator.CancelAsync();

        coordinator.Current.IsRunning.Should().BeTrue();
        coordinator.Current.IsCancelling.Should().BeFalse();
        coordinator.Current.Status.Should().Be("Error");
        updates.Writer.TryComplete();
        await running;
    }

    [Fact]
    public async Task CancelAsync_WhenStopRpcReturnsFailure_KeepsStreamRunningAndPublishesError()
    {
        var (grpc, updates) = CreateControlledGrpc();
        grpc.StopScanAsync().Returns(Task.FromResult(new ActionResponse { Success = false, Message = "stop rejected" }));
        var coordinator = new ScanSessionCoordinator(grpc, () => { });
        var running = coordinator.StartAsync("x");

        await coordinator.CancelAsync();

        coordinator.Current.IsRunning.Should().BeTrue();
        coordinator.Current.IsCancelling.Should().BeFalse();
        coordinator.Current.Status.Should().Be("Error");
        updates.Writer.TryComplete();
        await running;
    }

    [Fact]
    public async Task CancelAsync_StaleFailureAfterStreamFinished_DoesNotRepublishRunningState()
    {
        var (grpc, updates) = CreateControlledGrpc();
        var stop = new TaskCompletionSource<ActionResponse>(TaskCreationOptions.RunContinuationsAsynchronously);
        grpc.StopScanAsync().Returns(stop.Task);
        var coordinator = new ScanSessionCoordinator(grpc, () => { });
        var running = coordinator.StartAsync("x");
        var cancelling = coordinator.CancelAsync();
        await WaitUntilAsync(() => coordinator.Current.IsCancelling);

        await updates.Writer.WriteAsync(new ProgressUpdate { Finished = true, StatusMessage = "Done" });
        updates.Writer.TryComplete();
        await running;
        coordinator.Current.IsRunning.Should().BeFalse();
        coordinator.Current.Status.Should().Be("Completed");

        stop.SetException(new InvalidOperationException("stop failed"));
        await cancelling;

        coordinator.Current.IsRunning.Should().BeFalse();
        coordinator.Current.IsCancelling.Should().BeFalse();
        coordinator.Current.Status.Should().Be("Completed");
    }

    [Fact]
    public async Task TerminalSnapshot_WinsWhenStopFailureOverlapsPublication()
    {
        var (grpc, updates) = CreateControlledGrpc();
        var stop = new TaskCompletionSource<ActionResponse>(TaskCreationOptions.RunContinuationsAsynchronously);
        grpc.StopScanAsync().Returns(stop.Task);
        var terminalEntered = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var releaseTerminal = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var coordinator = new ScanSessionCoordinator(grpc, () => { });
        coordinator.StateChanged += (_, snapshot) =>
        {
            if (snapshot.Status == "Completed")
            {
                terminalEntered.TrySetResult();
                releaseTerminal.Task.GetAwaiter().GetResult();
            }
        };

        var running = coordinator.StartAsync("x");
        var cancelling = coordinator.CancelAsync();
        await WaitUntilAsync(() => coordinator.Current.IsCancelling);

        await updates.Writer.WriteAsync(new ProgressUpdate { Finished = true, StatusMessage = "Done" });
        await terminalEntered.Task;
        stop.SetException(new InvalidOperationException("stop failed"));
        await Task.Delay(50);

        coordinator.Current.IsRunning.Should().BeFalse();
        coordinator.Current.Status.Should().Be("Completed");

        releaseTerminal.SetResult();
        updates.Writer.TryComplete();
        await running;
        await cancelling;
    }

    [Fact]
    public async Task StreamUpdates_KeepCoordinatorLogCappedAtPresenterLimit()
    {
        var (grpc, updates) = CreateControlledGrpc();
        var coordinator = new ScanSessionCoordinator(grpc, () => { });
        var running = coordinator.StartAsync("x");

        for (var i = 0; i < 205; i++)
            await updates.Writer.WriteAsync(new ProgressUpdate { StatusMessage = $"line {i}" });
        updates.Writer.TryComplete();
        await running;

        var lines = coordinator.Current.LogText.Split(Environment.NewLine, StringSplitOptions.RemoveEmptyEntries);
        lines.Should().HaveCount(200);
        lines[0].Should().Contain("line 5");
        lines[^1].Should().Contain("line 204");
    }

    [Fact]
    public async Task BurstProgress_UpdatesEverySnapshotButCoalescesPresentationNotifications()
    {
        var (grpc, updates) = CreateControlledGrpc();
        var scheduler = new ManualScanNotificationScheduler();
        var coordinator = new ScanSessionCoordinator(grpc, () => { }, scheduler);
        var notifications = 0;
        coordinator.StateChanged += (_, _) => Interlocked.Increment(ref notifications);

        var running = coordinator.StartAsync("x");
        for (var i = 1; i <= 1_000; i++)
        {
            await updates.Writer.WriteAsync(new ProgressUpdate
            {
                Total = 1_000,
                Processed = i,
                CurrentFile = $"{i}.jpg",
                StatusMessage = $"Ingesting file {i}/1000"
            });
        }
        await WaitUntilAsync(() => coordinator.Current.LatestProgress?.Processed == 1_000);

        coordinator.Current.LatestProgress!.Processed.Should().Be(1_000);
        notifications.Should().BeLessThan(1_000);

        scheduler.AdvanceBy(TimeSpan.FromMilliseconds(100));
        await WaitUntilAsync(() => notifications > 0);
        coordinator.Current.LatestProgress!.Processed.Should().Be(1_000);

        updates.Writer.TryComplete();
        await running;
    }

    [Fact]
    public async Task TerminalUpdate_BypassesPendingThrottleAndCannotBeOverwritten()
    {
        var (grpc, updates) = CreateControlledGrpc();
        var scheduler = new ManualScanNotificationScheduler();
        var coordinator = new ScanSessionCoordinator(grpc, () => { }, scheduler);
        var statuses = new List<string>();
        coordinator.StateChanged += (_, snapshot) => statuses.Add(snapshot.Status);

        var running = coordinator.StartAsync("x");
        await updates.Writer.WriteAsync(new ProgressUpdate
        {
            Total = 2, Processed = 1, StatusMessage = "Ingesting file 1/2"
        });
        await WaitUntilAsync(() => coordinator.Current.LatestProgress?.Processed == 1);

        await updates.Writer.WriteAsync(new ProgressUpdate
        {
            Total = 2, Processed = 2, Finished = true, StatusMessage = "Done"
        });
        updates.Writer.TryComplete();
        await running;

        statuses[^1].Should().Be("Completed");
        scheduler.AdvanceBy(TimeSpan.FromMilliseconds(100));
        await Task.Yield();
        statuses[^1].Should().Be("Completed");
    }

    [Fact]
    public async Task DelayedRunningNotification_CannotPublishAfterTerminalNotification()
    {
        var (grpc, updates) = CreateControlledGrpc();
        var scheduler = new ManualScanNotificationScheduler();
        var coordinator = new ScanSessionCoordinator(grpc, () => { }, scheduler);
        var delayedRunningEntered = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var releaseDelayedRunning = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var statuses = new List<string>();

        var running = coordinator.StartAsync("x");
        await WaitUntilAsync(() => coordinator.Current.IsRunning);
        coordinator.StateChanged += (_, snapshot) =>
        {
            if (snapshot.Status == "Scanning...")
            {
                delayedRunningEntered.TrySetResult();
                releaseDelayedRunning.Task.GetAwaiter().GetResult();
            }
        };
        coordinator.StateChanged += (_, snapshot) => statuses.Add(snapshot.Status);

        await updates.Writer.WriteAsync(new ProgressUpdate
        {
            Total = 2, Processed = 1, StatusMessage = "Ingesting file 1/2"
        });
        await WaitUntilAsync(() => coordinator.Current.LatestProgress?.Processed == 1);

        scheduler.AdvanceBy(TimeSpan.FromMilliseconds(100));
        await delayedRunningEntered.Task;

        await updates.Writer.WriteAsync(new ProgressUpdate
        {
            Total = 2, Processed = 2, Finished = true, StatusMessage = "Done"
        });
        updates.Writer.TryComplete();
        await WaitUntilAsync(() => coordinator.Current.Status == "Completed");

        releaseDelayedRunning.SetResult();
        await running;

        statuses.Should().Equal("Scanning...", "Completed");
    }

    private static async IAsyncEnumerable<ProgressUpdate> Throwing() { await Task.Yield(); throw new InvalidOperationException("boom"); yield break; }
}
