using FaceVault.Services;
using FluentAssertions;
using Xunit;

namespace FaceVault.Tests.Services;

public sealed class ScanPageDispatchPolicyTests
{
    [Theory]
    [InlineData(true, false)]
    [InlineData(false, true)]
    public void ShouldEnqueue_DependsOnUiThreadAccess(bool hasAccess, bool expected)
    {
        ScanPageDispatchPolicy.ShouldEnqueue(hasAccess).Should().Be(expected);
    }
}
