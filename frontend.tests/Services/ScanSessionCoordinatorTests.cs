using System;
using System.Collections.Generic;
using System.Threading;
using System.Threading.Channels;
using System.Threading.Tasks;
using Xunit;
using FluentAssertions;
using NSubstitute;
using FaceVault.Services;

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
    private sealed class ImmediateScanNotificationScheduler : IScanNotificationScheduler
    {
        public DateTimeOffset UtcNow { get; set; } = DateTimeOffset.UtcNow;
        public Task DelayAsync(TimeSpan delay, CancellationToken cancellationToken)
        {
            cancellationToken.ThrowIfCancellationRequested();
            return Task.CompletedTask;
        }
    }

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

    private static OperationDto CreateOp(
        string id = "op-1",
        string kind = "scan",
        bool running = true,
        bool finished = false,
        bool cancelled = false,
        int total = 0,
        int processed = 0,
        int ingested = 0,
        int skipped = 0,
        int moved = 0,
        int errors = 0,
        string currentFile = "",
        string statusMessage = "",
        IReadOnlyList<string>? fileLogs = null)
    {
        return new OperationDto(id, kind, running, finished, cancelled, total, processed, ingested, skipped, moved, errors, currentFile, statusMessage, FileLogs: fileLogs);
    }

    private static (IBackendClient Backend, Channel<OperationDto> Updates) CreateControlledBackend(
        string opId = "op-1",
        OperationDto? startResponse = null)
    {
        var backend = Substitute.For<IBackendClient>();
        var updates = Channel.CreateUnbounded<OperationDto>();

        startResponse ??= CreateOp(
            id: opId,
            running: true,
            finished: false,
            cancelled: false,
            statusMessage: "Starting scan...");

        backend.StartScanAsync(Arg.Any<ScanStartRequest>())
            .Returns(Task.FromResult(startResponse));

        backend.GetOperationAsync(Arg.Any<string>())
            .Returns(_ => updates.Reader.ReadAsync().AsTask());

        backend.CancelOperationAsync(Arg.Any<string>())
            .Returns(Task.FromResult(new ActionResult(true, "Cancelled")));

        return (backend, updates);
    }

    private static async Task WaitUntilAsync(Func<bool> predicate)
    {
        for (var i = 0; i < 100 && !predicate(); i++) await Task.Delay(10);
        predicate().Should().BeTrue();
    }

    [Fact]
    public async Task PollingInterval_PollsOperationEvery750Milliseconds()
    {
        var backend = Substitute.For<IBackendClient>();
        var scheduler = new ManualScanNotificationScheduler();
        var pollCount = 0;
        var opId = "scan-op-1";

        backend.StartScanAsync(Arg.Any<ScanStartRequest>())
            .Returns(Task.FromResult(CreateOp(
                id: opId, running: true, finished: false, cancelled: false,
                total: 10, processed: 0, statusMessage: "Starting")));

        backend.GetOperationAsync(opId).Returns(_ =>
        {
            pollCount++;
            var finished = pollCount >= 2;
            return Task.FromResult(CreateOp(
                id: opId, running: !finished, finished: finished, cancelled: false,
                total: 10, processed: pollCount * 5, statusMessage: finished ? "Completed" : "Scanning"));
        });

        var coordinator = new ScanSessionCoordinator(backend, () => { }, scheduler);
        var running = coordinator.StartAsync(@"C:\photos");

        pollCount.Should().Be(0, "operation is not polled until after first 750 ms interval");

        await WaitUntilAsync(() => scheduler.PendingCount > 0);
        scheduler.AdvanceBy(TimeSpan.FromMilliseconds(749));
        pollCount.Should().Be(0, "operation is not polled at 749 ms");

        scheduler.AdvanceBy(TimeSpan.FromMilliseconds(1));
        await WaitUntilAsync(() => pollCount == 1);
        pollCount.Should().Be(1, "first poll occurs at exactly 750 ms");

        await WaitUntilAsync(() => scheduler.PendingCount > 0);
        scheduler.AdvanceBy(TimeSpan.FromMilliseconds(750));
        await running;

        pollCount.Should().Be(2, "second poll occurs at 1500 ms and finishes the scan");
        coordinator.Current.Status.Should().Be("Completed");
    }

    [Fact]
    public async Task StartAsync_Processing_DoesNotPostToCapturedSynchronizationContext()
    {
        var (backend, updates) = CreateControlledBackend();
        var coordinator = new ScanSessionCoordinator(backend, () => { }, new ImmediateScanNotificationScheduler());
        var originalContext = SynchronizationContext.Current;
        var context = new CountingSynchronizationContext();

        try
        {
            SynchronizationContext.SetSynchronizationContext(context);
            var running = coordinator.StartAsync("x");
            SynchronizationContext.SetSynchronizationContext(originalContext);

            await Task.Run(async () =>
            {
                await updates.Writer.WriteAsync(CreateOp(
                    id: "op-1", running: false, finished: true, cancelled: false,
                    total: 1, processed: 1, currentFile: "1.jpg", statusMessage: "Ingesting file 1/1"));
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

    [Fact]
    public async Task StartAsync_UpdatesCurrentWithoutAnySubscriber()
    {
        var (backend, updates) = CreateControlledBackend();
        var coordinator = new ScanSessionCoordinator(backend, () => { }, new ImmediateScanNotificationScheduler());
        var running = coordinator.StartAsync(@"C:\photos");

        await updates.Writer.WriteAsync(CreateOp(
            id: "op-1", running: true, finished: false, cancelled: false,
            total: 10, processed: 4, currentFile: "four.jpg", statusMessage: "Ingesting file 4/10"));

        await WaitUntilAsync(() => coordinator.Current.LatestProgress?.Processed == 4);
        coordinator.Current.IsRunning.Should().BeTrue();
        coordinator.Current.Path.Should().Be(@"C:\photos");
        coordinator.Current.LatestProgress!.CurrentFile.Should().Be("four.jpg");

        await updates.Writer.WriteAsync(CreateOp(
            id: "op-1", running: false, finished: true, cancelled: false,
            total: 10, processed: 10, statusMessage: "Done"));
        await running;
    }

    [Fact]
    public async Task LateReader_SeesLatestSnapshot()
    {
        var (backend, updates) = CreateControlledBackend();
        var coordinator = new ScanSessionCoordinator(backend, () => { }, new ImmediateScanNotificationScheduler());
        var running = coordinator.StartAsync(@"C:\photos");

        await updates.Writer.WriteAsync(CreateOp(
            id: "op-1", running: true, finished: false, cancelled: false,
            total: 8, processed: 3, statusMessage: "Scanning"));

        await WaitUntilAsync(() => coordinator.Current.LatestProgress?.Processed == 3);
        coordinator.Current.LatestProgress!.Processed.Should().Be(3);

        await updates.Writer.WriteAsync(CreateOp(
            id: "op-1", running: false, finished: true, cancelled: false,
            total: 8, processed: 8, statusMessage: "Done"));
        await running;
    }

    [Fact]
    public async Task CancelAsync_SetsCancellingAndCallsBackendOnce()
    {
        var (backend, updates) = CreateControlledBackend();
        var coordinator = new ScanSessionCoordinator(backend, () => { }, new ImmediateScanNotificationScheduler());
        var running = coordinator.StartAsync(@"C:\photos");

        await coordinator.CancelAsync();
        await backend.Received(1).CancelOperationAsync("op-1");
        coordinator.Current.IsCancelling.Should().BeTrue();

        await updates.Writer.WriteAsync(CreateOp(
            id: "op-1", running: false, finished: true, cancelled: true,
            statusMessage: "Scan cancelled"));
        await running;
    }

    [Fact]
    public async Task ConcurrentCancelAsync_CallsBackendOnceAndAllCallersComplete()
    {
        var (backend, updates) = CreateControlledBackend();
        var stop = new TaskCompletionSource<ActionResult>(TaskCreationOptions.RunContinuationsAsynchronously);
        backend.CancelOperationAsync(Arg.Any<string>()).Returns(stop.Task);
        var coordinator = new ScanSessionCoordinator(backend, () => { }, new ImmediateScanNotificationScheduler());
        var running = coordinator.StartAsync("x");

        var first = coordinator.CancelAsync();
        await WaitUntilAsync(() => coordinator.Current.IsCancelling);
        var second = coordinator.CancelAsync();

        await Task.Delay(50);
        stop.SetResult(new ActionResult(true));
        await Task.WhenAll(first, second);

        await backend.Received(1).CancelOperationAsync("op-1");
        coordinator.Current.IsCancelling.Should().BeTrue();

        await updates.Writer.WriteAsync(CreateOp(
            id: "op-1", running: false, finished: true, cancelled: true,
            statusMessage: "Scan cancelled"));
        await running;
    }

    [Fact]
    public async Task ConcurrentStart_DoesNotOpenSecondOperation()
    {
        var (backend, updates) = CreateControlledBackend();
        var coordinator = new ScanSessionCoordinator(backend, () => { }, new ImmediateScanNotificationScheduler());
        var first = coordinator.StartAsync(@"C:\one");
        await coordinator.StartAsync(@"C:\two");

        await backend.Received(1).StartScanAsync(Arg.Any<ScanStartRequest>());
        coordinator.Current.Path.Should().Be(@"C:\one");

        await updates.Writer.WriteAsync(CreateOp(
            id: "op-1", running: false, finished: true, cancelled: false,
            total: 1, processed: 1, statusMessage: "Done"));
        await first;
    }

    [Fact]
    public async Task StateChangedReentrantStart_DoesNotOpenSecondOperation()
    {
        var (backend, updates) = CreateControlledBackend();
        var coordinator = new ScanSessionCoordinator(backend, () => { }, new ImmediateScanNotificationScheduler());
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
        await updates.Writer.WriteAsync(CreateOp(
            id: "op-1", running: false, finished: true, cancelled: false,
            total: 1, processed: 1, statusMessage: "Done"));
        await first;
        if (reentrantStart is not null) await reentrantStart;

        await backend.Received(1).StartScanAsync(Arg.Any<ScanStartRequest>());
    }

    [Fact]
    public async Task TerminalSuccess_InvokesCompletionOnce()
    {
        var (backend, updates) = CreateControlledBackend();
        var completed = 0;
        var c = new ScanSessionCoordinator(backend, () => completed++, new ImmediateScanNotificationScheduler());
        var run = c.StartAsync("x");

        await updates.Writer.WriteAsync(CreateOp(
            id: "op-1", running: false, finished: true, cancelled: false,
            total: 1, processed: 1, statusMessage: "Done"));
        await run;

        completed.Should().Be(1);
        c.Current.Status.Should().Be("Completed");
        c.Current.IsRunning.Should().BeFalse();
    }

    [Fact]
    public async Task TerminalCancellation_DoesNotInvokeCompletion()
    {
        var (backend, updates) = CreateControlledBackend();
        var completed = 0;
        var c = new ScanSessionCoordinator(backend, () => completed++, new ImmediateScanNotificationScheduler());
        var run = c.StartAsync("x");

        await updates.Writer.WriteAsync(CreateOp(
            id: "op-1", running: false, finished: true, cancelled: true,
            total: 1, processed: 0, statusMessage: "Scan cancelled"));
        await run;

        completed.Should().Be(0);
        c.Current.Status.Should().Be("Cancelled");
    }

    [Fact]
    public async Task ExceptionPublishesError()
    {
        var backend = Substitute.For<IBackendClient>();
        backend.StartScanAsync(Arg.Any<ScanStartRequest>())
            .Returns(Task.FromException<OperationDto>(new InvalidOperationException("boom")));
        var c = new ScanSessionCoordinator(backend, () => { }, new ImmediateScanNotificationScheduler());

        await c.StartAsync("x");

        c.Current.Status.Should().Be("Error");
        c.Current.IsRunning.Should().BeFalse();
    }

    [Fact]
    public async Task RefreshProgress_DoesNotOverwriteCompletedSnapshot()
    {
        var (backend, updates) = CreateControlledBackend();
        var c = new ScanSessionCoordinator(backend, () => { }, new ImmediateScanNotificationScheduler());
        var run = c.StartAsync("x");

        await updates.Writer.WriteAsync(CreateOp(
            id: "op-1", running: false, finished: true, cancelled: false,
            total: 4, processed: 4, statusMessage: "Done"));
        await run;

        await c.RefreshProgressAsync();

        c.Current.Status.Should().Be("Completed");
        c.Current.LatestProgress!.Processed.Should().Be(4);
    }

    [Fact]
    public async Task RefreshProgress_DoesNotRegressActiveSnapshot()
    {
        var (backend, updates) = CreateControlledBackend();
        var c = new ScanSessionCoordinator(backend, () => { }, new ImmediateScanNotificationScheduler());
        var run = c.StartAsync("x");

        await updates.Writer.WriteAsync(CreateOp(
            id: "op-1", running: true, finished: false, cancelled: false,
            total: 5, processed: 3, statusMessage: "Ingesting"));
        await WaitUntilAsync(() => c.Current.LatestProgress?.Processed == 3);

        var regress = CreateOp(id: "op-1", running: true, finished: false, cancelled: false, total: 2, processed: 1);
        backend.GetOperationAsync("op-1")
            .Returns(_ => Task.FromResult(regress), _ => updates.Reader.ReadAsync().AsTask());

        await c.RefreshProgressAsync();
        c.Current.LatestProgress!.Processed.Should().Be(3);
        c.Current.LatestProgress.Total.Should().Be(5);

        await updates.Writer.WriteAsync(CreateOp(
            id: "op-1", running: false, finished: true, cancelled: false,
            total: 5, processed: 5, statusMessage: "Done"));
        await run;
    }

    [Fact]
    public async Task CancelAsync_WhenCancelFails_KeepsScanRunningAndSurfacesFailure()
    {
        var (backend, updates) = CreateControlledBackend();
        backend.CancelOperationAsync(Arg.Any<string>())
            .Returns(Task.FromException<ActionResult>(new InvalidOperationException("cancel failed")));
        var coordinator = new ScanSessionCoordinator(backend, () => { }, new ImmediateScanNotificationScheduler());
        var running = coordinator.StartAsync("x");

        await coordinator.CancelAsync();

        coordinator.Current.IsRunning.Should().BeTrue();
        coordinator.Current.IsCancelling.Should().BeFalse();
        coordinator.Current.Status.Should().Be("Error");

        await updates.Writer.WriteAsync(CreateOp(
            id: "op-1", running: false, finished: true, cancelled: false,
            statusMessage: "Done"));
        await running;
    }

    [Fact]
    public async Task CancelAsync_WhenCancelReturnsFailure_KeepsScanRunningAndPublishesError()
    {
        var (backend, updates) = CreateControlledBackend();
        backend.CancelOperationAsync(Arg.Any<string>())
            .Returns(Task.FromResult(new ActionResult(false, "cancel rejected")));
        var coordinator = new ScanSessionCoordinator(backend, () => { }, new ImmediateScanNotificationScheduler());
        var running = coordinator.StartAsync("x");

        await coordinator.CancelAsync();

        coordinator.Current.IsRunning.Should().BeTrue();
        coordinator.Current.IsCancelling.Should().BeFalse();
        coordinator.Current.Status.Should().Be("Error");

        await updates.Writer.WriteAsync(CreateOp(
            id: "op-1", running: false, finished: true, cancelled: false,
            statusMessage: "Done"));
        await running;
    }

    [Fact]
    public async Task CancelAsync_StaleFailureAfterScanFinished_DoesNotRepublishRunningState()
    {
        var (backend, updates) = CreateControlledBackend();
        var stop = new TaskCompletionSource<ActionResult>(TaskCreationOptions.RunContinuationsAsynchronously);
        backend.CancelOperationAsync(Arg.Any<string>()).Returns(stop.Task);
        var coordinator = new ScanSessionCoordinator(backend, () => { }, new ImmediateScanNotificationScheduler());
        var running = coordinator.StartAsync("x");
        var cancelling = coordinator.CancelAsync();
        await WaitUntilAsync(() => coordinator.Current.IsCancelling);

        await updates.Writer.WriteAsync(CreateOp(
            id: "op-1", running: false, finished: true, cancelled: false,
            total: 1, processed: 1, statusMessage: "Done"));
        await running;
        coordinator.Current.IsRunning.Should().BeFalse();
        coordinator.Current.Status.Should().Be("Completed");

        stop.SetException(new InvalidOperationException("cancel failed"));
        await cancelling;

        coordinator.Current.IsRunning.Should().BeFalse();
        coordinator.Current.IsCancelling.Should().BeFalse();
        coordinator.Current.Status.Should().Be("Completed");
    }

    [Fact]
    public async Task TerminalSnapshot_WinsWhenStopFailureOverlapsPublication()
    {
        var (backend, updates) = CreateControlledBackend();
        var stop = new TaskCompletionSource<ActionResult>(TaskCreationOptions.RunContinuationsAsynchronously);
        backend.CancelOperationAsync(Arg.Any<string>()).Returns(stop.Task);
        var terminalEntered = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var releaseTerminal = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var coordinator = new ScanSessionCoordinator(backend, () => { }, new ImmediateScanNotificationScheduler());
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

        await updates.Writer.WriteAsync(CreateOp(
            id: "op-1", running: false, finished: true, cancelled: false,
            total: 1, processed: 1, statusMessage: "Done"));
        await terminalEntered.Task;
        stop.SetException(new InvalidOperationException("cancel failed"));
        await Task.Delay(50);

        coordinator.Current.IsRunning.Should().BeFalse();
        coordinator.Current.Status.Should().Be("Completed");

        releaseTerminal.SetResult();
        await running;
        await cancelling;
    }

    [Fact]
    public async Task ProgressUpdates_KeepCoordinatorLogCappedAtPresenterLimit()
    {
        var (backend, updates) = CreateControlledBackend(
            startResponse: CreateOp(id: "op-1", running: true, finished: false, statusMessage: "", currentFile: ""));
        var coordinator = new ScanSessionCoordinator(backend, () => { }, new ImmediateScanNotificationScheduler());
        var running = coordinator.StartAsync("x");

        for (var i = 0; i < 205; i++)
        {
            await updates.Writer.WriteAsync(CreateOp(
                id: "op-1", running: true, finished: false, cancelled: false,
                total: 205, processed: i, currentFile: $"file_{i}.jpg", statusMessage: $"line {i}"));
        }

        await updates.Writer.WriteAsync(CreateOp(
            id: "op-1", running: false, finished: true, cancelled: false,
            total: 205, processed: 205, statusMessage: "", currentFile: ""));
        await running;

        var lines = coordinator.Current.LogText.Split(Environment.NewLine, StringSplitOptions.RemoveEmptyEntries);
        lines.Should().HaveCount(200);
        lines[0].Should().Contain("line 5");
        lines[^1].Should().Contain("line 204");
    }

    [Fact]
    public async Task ProgressUpdate_ShowsEveryBackendFileAssignment()
    {
        var (backend, updates) = CreateControlledBackend(
            startResponse: CreateOp(id: "op-1", running: true, statusMessage: "", currentFile: ""));
        var coordinator = new ScanSessionCoordinator(backend, () => { }, new ImmediateScanNotificationScheduler());
        var running = coordinator.StartAsync("x");

        await updates.Writer.WriteAsync(CreateOp(
            running: false,
            finished: true,
            total: 3,
            processed: 3,
            fileLogs: new[]
            {
                "one.jpg → Alice",
                "two.jpg → Bob, Carol",
                "three.jpg → Unknown",
            }));
        await running;

        coordinator.Current.LogText.Should().Be(string.Join(
            Environment.NewLine,
            "one.jpg → Alice",
            "two.jpg → Bob, Carol",
            "three.jpg → Unknown"));
    }

    [Fact]
    public async Task RapidProgressUpdates_CoalescePresentationNotifications()
    {
        var currentOp = CreateOp(id: "op-1", running: true, finished: false, total: 100, processed: 0);
        var backend = Substitute.For<IBackendClient>();
        backend.StartScanAsync(Arg.Any<ScanStartRequest>())
            .Returns(Task.FromResult(currentOp));
        backend.GetOperationAsync(Arg.Any<string>())
            .Returns(_ => Task.FromResult(currentOp));

        var scheduler = new ManualScanNotificationScheduler();
        var coordinator = new ScanSessionCoordinator(backend, () => { }, scheduler);
        var notifications = 0;
        coordinator.StateChanged += (_, _) => Interlocked.Increment(ref notifications);

        var running = coordinator.StartAsync("x");
        notifications.Should().Be(1);

        for (var i = 1; i <= 5; i++)
        {
            currentOp = CreateOp(id: "op-1", running: true, finished: false, total: 100, processed: i * 10, statusMessage: $"Progress {i}");
            await coordinator.RefreshProgressAsync();
        }

        notifications.Should().Be(1, "rapid updates within 100 ms are throttled");

        scheduler.AdvanceBy(TimeSpan.FromMilliseconds(100));
        await WaitUntilAsync(() => notifications == 2);
        coordinator.Current.LatestProgress!.Processed.Should().Be(50);

        currentOp = CreateOp(id: "op-1", running: false, finished: true, total: 100, processed: 100, statusMessage: "Done");
        await WaitUntilAsync(() => scheduler.PendingCount > 0);
        scheduler.AdvanceBy(TimeSpan.FromMilliseconds(750));
        await running;
    }

    [Fact]
    public async Task TerminalUpdate_BypassesPendingThrottleAndCannotBeOverwritten()
    {
        var currentOp = CreateOp(id: "op-1", running: true, finished: false, total: 2, processed: 1, currentFile: "1.jpg", statusMessage: "Ingesting file 1/2");
        var backend = Substitute.For<IBackendClient>();
        backend.StartScanAsync(Arg.Any<ScanStartRequest>())
            .Returns(Task.FromResult(currentOp));
        backend.GetOperationAsync(Arg.Any<string>())
            .Returns(_ => Task.FromResult(currentOp));

        var scheduler = new ManualScanNotificationScheduler();
        var coordinator = new ScanSessionCoordinator(backend, () => { }, scheduler);
        var statuses = new List<string>();
        coordinator.StateChanged += (_, snapshot) => statuses.Add(snapshot.Status);

        var running = coordinator.StartAsync("x");
        statuses.Should().ContainSingle();

        currentOp = CreateOp(id: "op-1", running: true, finished: false, total: 2, processed: 1, currentFile: "1.jpg", statusMessage: "Ingesting file 1/2");
        await coordinator.RefreshProgressAsync();

        currentOp = CreateOp(id: "op-1", running: false, finished: true, total: 2, processed: 2, statusMessage: "Done");
        await WaitUntilAsync(() => scheduler.PendingCount > 0);
        scheduler.AdvanceBy(TimeSpan.FromMilliseconds(750));
        await running;

        statuses[^1].Should().Be("Completed");
        scheduler.AdvanceBy(TimeSpan.FromMilliseconds(100));
        await Task.Yield();
        statuses[^1].Should().Be("Completed");
    }

    [Fact]
    public async Task DelayedRunningNotification_CannotPublishAfterTerminalNotification()
    {
        var currentOp = CreateOp(id: "op-1", running: true, finished: false, total: 2, processed: 0);
        var backend = Substitute.For<IBackendClient>();
        backend.StartScanAsync(Arg.Any<ScanStartRequest>())
            .Returns(Task.FromResult(currentOp));
        backend.GetOperationAsync(Arg.Any<string>())
            .Returns(_ => Task.FromResult(currentOp));

        var scheduler = new ManualScanNotificationScheduler();
        var coordinator = new ScanSessionCoordinator(backend, () => { }, scheduler);
        var delayedRunningEntered = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var releaseDelayedRunning = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var statuses = new List<string>();

        var running = coordinator.StartAsync("x");
        await WaitUntilAsync(() => coordinator.Current.IsRunning);

        coordinator.StateChanged += (_, snapshot) =>
        {
            if (snapshot.Status == "Scanning..." && snapshot.LatestProgress?.Processed == 1)
            {
                delayedRunningEntered.TrySetResult();
                releaseDelayedRunning.Task.GetAwaiter().GetResult();
            }
        };
        coordinator.StateChanged += (_, snapshot) => statuses.Add(snapshot.Status);

        currentOp = CreateOp(id: "op-1", running: true, finished: false, total: 2, processed: 1, currentFile: "1.jpg", statusMessage: "Ingesting file 1/2");
        await coordinator.RefreshProgressAsync();

        scheduler.AdvanceBy(TimeSpan.FromMilliseconds(100));
        await delayedRunningEntered.Task;

        currentOp = CreateOp(id: "op-1", running: false, finished: true, total: 2, processed: 2, statusMessage: "Done");
        await WaitUntilAsync(() => scheduler.PendingCount > 0);
        scheduler.AdvanceBy(TimeSpan.FromMilliseconds(750));
        await WaitUntilAsync(() => coordinator.Current.Status == "Completed");

        releaseDelayedRunning.SetResult();
        await running;

        statuses.Should().Equal("Scanning...", "Completed");
    }
}
