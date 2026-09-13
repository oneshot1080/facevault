using System;
using FaceVault.Services;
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
        var update = new OperationDto(
            "op1", "scan", true, false, false,
            20, 12, 8, 3, 7, 2, "test.jpg", "Scanning",
            Copied: 4, Unknown: 2, NoFace: 1);

        Assert.Equal("Processed: 12 | Ingested: 8 | Moved: 7 | Copied: 4 | Unknown: 2 | No face: 1 | Skipped: 3 | Errors: 2",
            ScanProgressPresenter.FormatSummary(update));
    }

    [Fact]
    public void FormatSummary_shows_move_copy_unknown_and_no_face()
    {
        var update = new OperationDto(
            "op1", "scan", true, false, false,
            10, 4, 0, 0, 1, 0, "", "",
            Copied: 2, Unknown: 3, NoFace: 4);
        var text = ScanProgressPresenter.FormatSummary(update);
        Assert.Contains("Moved: 1", text);
        Assert.Contains("Copied: 2", text);
        Assert.Contains("Unknown: 3", text);
        Assert.Contains("No face: 4", text);
    }
}
