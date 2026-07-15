using FaceVault.Services;
using FaceVault.Proto;
using Xunit;

namespace FaceVault.Tests.Services;

public sealed class ScanProgressPresenterTests
{
    [Fact]
    public void AppendLog_keeps_only_the_most_recent_200_lines()
    {
        var presenter = new ScanProgressPresenter();

        for (var index = 1; index <= 205; index++)
            presenter.AppendLog($"line {index}");

        var lines = presenter.LogText.Split(Environment.NewLine, StringSplitOptions.RemoveEmptyEntries);
        Assert.Equal(200, lines.Length);
        Assert.Equal("line 6", lines[0]);
        Assert.Equal("line 205", lines[^1]);
    }

    [Fact]
    public void ShouldRenderLog_throttles_rapid_updates_but_allows_a_forced_final_render()
    {
        var presenter = new ScanProgressPresenter();
        var now = DateTime.UtcNow;

        Assert.True(presenter.ShouldRenderLog(now));
        Assert.False(presenter.ShouldRenderLog(now.AddMilliseconds(50)));
        Assert.True(presenter.ShouldRenderLog(now.AddMilliseconds(100)));
        Assert.True(presenter.ShouldRenderLog(now.AddMilliseconds(101), force: true));
    }

    [Fact]
    public void FormatSummary_includes_all_progress_counters()
    {
        var update = new ProgressUpdate
        {
            Processed = 12,
            Ingested = 8,
            Moved = 7,
            Skipped = 3,
            Errors = 2
        };

        Assert.Equal("Processed: 12 | Ingested: 8 | Moved: 7 | Skipped: 3 | Errors: 2",
            ScanProgressPresenter.FormatSummary(update));
    }
}
