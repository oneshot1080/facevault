using FaceVault.Services;
using Xunit;

namespace FaceVault.Tests.Services;

public sealed class LocalMediaUriPolicyTests
{
    [Fact]
    public void Converts_existing_windows_style_path_to_file_uri()
    {
        var path = Path.GetTempFileName();
        try
        {
            Assert.True(LocalMediaUriPolicy.TryCreate(path, out var uri));
            Assert.NotNull(uri);
            Assert.Equal("file", uri!.Scheme);
        }
        finally { File.Delete(path); }
    }

    [Fact]
    public void Missing_source_is_unavailable()
    {
        Assert.False(LocalMediaUriPolicy.TryCreate(Path.Combine(Path.GetTempPath(), "missing-media.jpg"), out _));
    }
}
