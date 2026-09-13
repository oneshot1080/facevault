using System;
using System.Collections.Generic;

namespace FaceVault.Services;

public sealed class ScanProgressPresenter
{
    private const int MaxLogLines = 200;
    private static readonly TimeSpan RenderInterval = TimeSpan.FromMilliseconds(100);
    private readonly Queue<string> _logLines = new();
    private DateTime _lastRenderedUtc = DateTime.MinValue;

    public string LogText => string.Join(Environment.NewLine, _logLines);

    public static string FormatSummary(OperationDto update)
    {
        ArgumentNullException.ThrowIfNull(update);
        return $"Processed: {update.Processed} | Ingested: {update.Ingested} | Moved: {update.Moved} | Copied: {update.Copied} | Unknown: {update.Unknown} | No face: {update.NoFace} | Skipped: {update.Skipped} | Errors: {update.Errors}";
    }

    public void AppendLog(string line)
    {
        _logLines.Enqueue(line);
        while (_logLines.Count > MaxLogLines)
            _logLines.Dequeue();
    }

    public bool ShouldRenderLog(DateTime utcNow, bool force = false)
    {
        if (!force && utcNow - _lastRenderedUtc < RenderInterval)
            return false;
        _lastRenderedUtc = utcNow;
        return true;
    }
}
