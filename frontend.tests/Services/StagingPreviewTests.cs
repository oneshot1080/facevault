using FaceVault.Services;
using Xunit;

namespace FaceVault.Tests.Services;

public sealed class StagingPreviewTests
{
    [Fact]
    public void GetFileUri_returns_a_file_uri_when_the_preview_file_exists()
    {
        var path = Path.GetTempFileName();

        try
        {
            var uri = StagingPreview.GetFileUri(path);

            Assert.NotNull(uri);
            Assert.True(uri.IsFile);
            Assert.Equal(Path.GetFullPath(path), uri.LocalPath);
        }
        finally
        {
            File.Delete(path);
        }
    }

    [Fact]
    public void GetFileUri_returns_null_when_the_preview_file_is_missing()
    {
        var path = Path.Combine(Path.GetTempPath(), $"facevault-missing-{Guid.NewGuid():N}.jpg");

        var uri = StagingPreview.GetFileUri(path);

        Assert.Null(uri);
    }
}
