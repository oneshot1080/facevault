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

    [Fact]
    public void Converts_path_with_spaces_unicode_and_hash()
    {
        var dir = Path.Combine(Path.GetTempPath(), "FaceVault_Test_Mèooo");
        Directory.CreateDirectory(dir);
        var file = Path.Combine(dir, "Photo #1 (test).jpg");
        File.WriteAllText(file, "dummy");
        try
        {
            Assert.True(LocalMediaUriPolicy.TryCreate(file, out var uri));
            Assert.NotNull(uri);
            Assert.Equal("file", uri!.Scheme);
            Assert.Equal(Path.GetFullPath(file), uri.LocalPath);

            Assert.True(LocalMediaUriPolicy.TryCreate(@"\\?\" + file, out var uriLong));
            Assert.NotNull(uriLong);
            Assert.Equal(Path.GetFullPath(file), uriLong!.LocalPath);
        }
        finally
        {
            File.Delete(file);
            Directory.Delete(dir);
        }
    }
}
