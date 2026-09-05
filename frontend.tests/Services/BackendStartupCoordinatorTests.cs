using System;
using System.Threading.Tasks;
using FluentAssertions;
using FaceVault.Services;
using Xunit;

namespace FaceVault.Tests.Services;

public sealed class BackendStartupCoordinatorTests
{
    [Fact]
    public void BackendLifecyclePolicy_UsesFiveSecondShutdownGracePeriod()
    {
        BackendLifecyclePolicy.ShutdownGracePeriod.Should().Be(TimeSpan.FromSeconds(5));
    }

    [Fact]
    public async Task EnsureReadyAsync_ReusesBackend_WhenPingAlreadySucceeds()
    {
        var starts = 0;
        var coordinator = new BackendStartupCoordinator(TimeSpan.FromMilliseconds(20), TimeSpan.FromMilliseconds(100));

        var ready = await coordinator.EnsureReadyAsync(
            () => Task.FromResult(true),
            () => { starts++; return Task.CompletedTask; });

        ready.Should().BeTrue();
        starts.Should().Be(0);
    }

    [Fact]
    public async Task EnsureReadyAsync_SerializesConcurrentCalls_ToOneSpawn()
    {
        var starts = 0;
        var pings = 0;
        var coordinator = new BackendStartupCoordinator(TimeSpan.FromMilliseconds(5), TimeSpan.FromMilliseconds(100));
        Task<bool> Ping() => Task.FromResult(++pings >= 2);
        Task Spawn() { starts++; return Task.CompletedTask; }

        var results = await Task.WhenAll(
            coordinator.EnsureReadyAsync(Ping, Spawn),
            coordinator.EnsureReadyAsync(Ping, Spawn));

        results.Should().OnlyContain(result => result);
        starts.Should().Be(1);
    }

    [Fact]
    public async Task EnsureReadyAsync_ReturnsFalse_WhenSpawnedBackendNeverBecomesReady()
    {
        var coordinator = new BackendStartupCoordinator(TimeSpan.FromMilliseconds(5), TimeSpan.FromMilliseconds(20));

        var ready = await coordinator.EnsureReadyAsync(
            () => Task.FromResult(false),
            () => Task.CompletedTask);

        ready.Should().BeFalse();
    }

    [Fact]
    public async Task EnsureReadyAsync_ReturnsFalse_WhenSpawnThrowsException()
    {
        var coordinator = new BackendStartupCoordinator(TimeSpan.FromMilliseconds(5), TimeSpan.FromMilliseconds(50));

        var ready = await coordinator.EnsureReadyAsync(
            () => Task.FromResult(false),
            () => throw new InvalidOperationException("Failed to launch backend process"));

        ready.Should().BeFalse();
    }

    [Fact]
    public async Task EnsureReadyAsync_Succeeds_WhenPingBecomesTrueAfterDelay()
    {
        var coordinator = new BackendStartupCoordinator(TimeSpan.FromMilliseconds(10), TimeSpan.FromMilliseconds(200));
        var pings = 0;
        Task<bool> Ping() => Task.FromResult(++pings >= 3);

        var ready = await coordinator.EnsureReadyAsync(Ping, () => Task.CompletedTask);

        ready.Should().BeTrue();
        pings.Should().BeGreaterThanOrEqualTo(3);
    }
}
