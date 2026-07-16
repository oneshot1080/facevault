using FluentAssertions;
using Xunit;

namespace FaceVault.Tests.Services;

public sealed class PersonsPageForceRescanContractTests
{
    [Fact]
    public void IdentityManager_exposes_destructive_force_rescan_contract()
    {
        var root = Path.GetFullPath(Path.Combine(AppContext.BaseDirectory, "..", "..", "..", ".."));
        var xaml = File.ReadAllText(Path.Combine(root, "frontend", "Views", "PersonsPage.xaml"));
        var code = File.ReadAllText(Path.Combine(root, "frontend", "Views", "PersonsPage.xaml.cs"));

        xaml.Should().Contain("ForceRescanButton");
        xaml.Should().Contain("Force Rescan (replace recognition)");
        code.Should().Contain("Old recognition results");
        code.Should().Contain("forceReprocess: true");
    }
}
