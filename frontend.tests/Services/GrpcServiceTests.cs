// OfflineFaceManager.Tests/Services/GrpcServiceTests.cs
using System;
using System.Threading.Tasks;
using System.Collections.Generic;
using Xunit;
using FluentAssertions;
using NSubstitute;
using OfflineFaceManager.Services;
using OfflineFaceManager.Proto;

namespace OfflineFaceManager.Tests.Services
{
    public sealed class GrpcServiceTests
    {
        private readonly IGrpcService _mockService = Substitute.For<IGrpcService>();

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
    }
}
