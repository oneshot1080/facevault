// FaceVault.Tests/Services/GrpcServiceTests.cs
using System;
using System.Threading.Tasks;
using System.Collections.Generic;
using Xunit;
using FluentAssertions;
using NSubstitute;
using FaceVault.Services;
using FaceVault.Proto;
using MediatR;

namespace FaceVault.Tests.Services
{
    public sealed class GrpcServiceTests
    {
        private readonly IGrpcService _mockService = Substitute.For<IGrpcService>();

        [Fact]
        public void DefaultEndpoint_UsesLoopbackTcp()
        {
            GrpcService.DefaultEndpoint.Should().Be("http://127.0.0.1:50051");
        }

        [Fact]
        public async Task GetDashboardAsync_ReturnsData_WhenBackendIsOnline()
        {
            // Arrange
            var expectedData = new DashboardData
            {
                TotalPhotos = 100,
                ActivePersons = 5,
                StagingItemsCount = 2,
                CorruptPhotos = 0,
                DbSizeBytes = "1.5 MB"
            };
            _mockService.GetDashboardAsync().Returns(Task.FromResult(expectedData));

            // Act
            var result = await _mockService.GetDashboardAsync();

            // Assert
            result.Should().NotBeNull();
            result.TotalPhotos.Should().Be(100);
            result.ActivePersons.Should().Be(5);
            result.DbSizeBytes.Should().Be("1.5 MB");
        }

        [Fact]
        public async Task RenamePersonAsync_ReturnsSuccess_WhenRequestIsValid()
        {
            // Arrange
            var expectedResponse = new ActionResponse { Success = true, Message = "Renamed" };
            _mockService.RenamePersonAsync(1, "New Name").Returns(Task.FromResult(expectedResponse));

            // Act
            var result = await _mockService.RenamePersonAsync(1, "New Name");

            // Assert
            result.Should().NotBeNull();
            result.Success.Should().BeTrue();
            result.Message.Should().Be("Renamed");
        }

        [Fact]
        public async Task UserActionCommandBus_DispatchesStagingMutation()
        {
            var expected = new ActionResponse { Success = true, Message = "accepted" };
            _mockService.ResolveStagingItemAsync(7, "accepted").Returns(Task.FromResult(expected));
            var bus = new UserActionCommandBus(_mockService);

            var result = await bus.ExecuteAsync(new ResolveStagingCommand(7, "accepted"));

            result.Success.Should().BeTrue();
            await _mockService.Received(1).ResolveStagingItemAsync(7, "accepted");
        }

        [Fact]
        public async Task StagingReplacementMethods_AreAvailableOnTheGrpcContract()
        {
            var check = new StagingReplacementCheck { Accepted = true, Distance = 0.2 };
            _mockService.CheckStagingReplacementAsync(7, "C:/replacement.jpg").Returns(Task.FromResult(check));
            _mockService.AttachStagingReplacementAsync(7, "C:/replacement.jpg", false)
                .Returns(Task.FromResult(new ActionResponse { Success = true }));

            var result = await _mockService.CheckStagingReplacementAsync(7, "C:/replacement.jpg");
            var attached = await _mockService.AttachStagingReplacementAsync(7, "C:/replacement.jpg", false);

            result.Accepted.Should().BeTrue();
            attached.Success.Should().BeTrue();
        }

        [Fact]
        public async Task UserActionCommandBus_UsesMediatRHandlerForRename()
        {
            var expected = new ActionResponse { Success = true, Message = "Renamed" };
            _mockService.RenamePersonAsync(3, "Alice").Returns(Task.FromResult(expected));
            var bus = UserActionCommandBus.Create(_mockService);

            var result = await bus.SendAsync(new RenamePersonCommand(3, "Alice"));

            result.Success.Should().BeTrue();
            await _mockService.Received(1).RenamePersonAsync(3, "Alice");
        }

        [Fact]
        public async Task UserActionCommandBus_DispatchesCompositePreviewAndApply()
        {
            var preview = new CompositeActionPreview
            {
                Allowed = true,
                PreviewJson = "[{\"target_id\":7}]",
                Message = "Ready to apply"
            };
            _mockService.PreviewCompositeActionAsync("merge_persons", 3, 4)
                .Returns(Task.FromResult(preview));
            _mockService.ApplyCompositeActionAsync("merge_persons", 3, 4, "batch-1")
                .Returns(Task.FromResult(new ActionResponse { Success = true }));
            var bus = UserActionCommandBus.Create(_mockService);

            var shown = await bus.SendAsync(new PreviewCompositeActionCommand("merge_persons", 3, 4));
            var applied = await bus.SendAsync(new ApplyCompositeActionCommand("merge_persons", 3, 4, "batch-1"));

            shown.Allowed.Should().BeTrue();
            applied.Success.Should().BeTrue();
            await _mockService.Received(1).PreviewCompositeActionAsync("merge_persons", 3, 4);
            await _mockService.Received(1).ApplyCompositeActionAsync("merge_persons", 3, 4, "batch-1");
        }

        [Fact]
        public void BackendRestartPolicy_AllowsOnlyTwoRestartsUntilHeartbeatSucceeds()
        {
            var policy = new BackendRestartPolicy();

            policy.TryAcquireRestart().Should().BeTrue();
            policy.TryAcquireRestart().Should().BeTrue();
            policy.TryAcquireRestart().Should().BeFalse();

            policy.RecordHeartbeatSuccess();
            policy.TryAcquireRestart().Should().BeTrue();
        }
    }
}
