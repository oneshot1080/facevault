using FaceVault.Services;
using Xunit;

namespace FaceVault.Tests.Services;

public sealed class ScanDepthPolicyTests
{
    [Theory]
    [InlineData("This folder only (0)", "0")]
    [InlineData("1 subfolder level", "1")]
    [InlineData("3 subfolder levels", "3")]
    [InlineData("Unlimited", "all")]
    public void ToStoredValue_maps_display_choice_to_backend_setting(string display, string expected)
    {
        Assert.Equal(expected, ScanDepthPolicy.ToStoredValue(display));
    }

    [Theory]
    [InlineData("0", "This folder only (0)")]
    [InlineData("2", "2 subfolder levels")]
    [InlineData("all", "Unlimited")]
    [InlineData("unexpected", "This folder only (0)")]
    public void ToDisplayValue_normalizes_persisted_setting(string stored, string expected)
    {
        Assert.Equal(expected, ScanDepthPolicy.ToDisplayValue(stored));
    }
}
