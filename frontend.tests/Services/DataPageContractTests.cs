using System;
using System.IO;
using FluentAssertions;
using Xunit;

namespace FaceVault.Tests.Services;

public sealed class DataPageContractTests
{
    [Fact]
    public void DataPage_ContainsNoCustomThresholdEditor()
    {
        var root = Path.GetFullPath(Path.Combine(AppContext.BaseDirectory, "..", "..", "..", ".."));
        var xaml = File.ReadAllText(Path.Combine(root, "frontend", "Views", "DataPage.xaml"));
        var code = File.ReadAllText(Path.Combine(root, "frontend", "Views", "DataPage.xaml.cs"));

        xaml.Should().NotContain("Custom Threshold");
        xaml.Should().NotContain("SetThresholdButton_Click");
        code.Should().NotContain("CustomThreshold");
        code.Should().NotContain("UpdatePersonThresholdAsync");
        code.Should().NotContain("SetThresholdButton_Click");
    }
}
