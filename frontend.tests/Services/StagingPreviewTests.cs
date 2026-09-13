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

    [Fact]
    public void GetFileUri_returns_null_when_path_is_video_file()
    {
        var path = Path.Combine(Path.GetTempPath(), $"facevault-test-{Guid.NewGuid():N}.mp4");
        File.WriteAllText(path, "video-content");

        try
        {
            var uri = StagingPreview.GetFileUri(path);
            Assert.Null(uri);
        }
        finally
        {
            File.Delete(path);
        }
    }
}
