using System;
using System.Collections.Generic;
using System.IO;

namespace FaceVault.Services;

public static class StagingPreview
{
    private static readonly HashSet<string> VideoExtensions = new(StringComparer.OrdinalIgnoreCase)
    {
        ".mp4", ".mov", ".avi", ".mkv", ".flv", ".webm", ".wmv", ".m4v", ".mpg", ".mpeg", ".3gp"
    };

    public static Uri? GetFileUri(StagingItemDto item)
        => GetFileUri(item?.PreviewPath);

    public static Uri? GetFileUri(string? path)
    {
        if (string.IsNullOrWhiteSpace(path) || !File.Exists(path)) return null;
        var ext = Path.GetExtension(path);
        if (VideoExtensions.Contains(ext)) return null;
        if (!LocalMediaUriPolicy.TryCreate(path, out var uri)) return null;
        return uri;
    }
}
