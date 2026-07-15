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
        var grpc = Substitute.For<IGrpcService>();
        var completed = 0;

        var session = ScanSessionRegistration.Create(grpc, () => completed++);

        session.Should().BeOfType<ScanSessionCoordinator>();
        session.Current.Should().Be(ScanSessionSnapshot.Idle);
    }
}
