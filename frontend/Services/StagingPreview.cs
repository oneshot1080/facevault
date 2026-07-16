using System;
using System.IO;

namespace FaceVault.Services;

public static class StagingPreview
{
    public static Uri? GetFileUri(global::FaceVault.Proto.StagingItem item)
        => GetFileUri(item?.PreviewPath);

    public static Uri? GetFileUri(string? path)
    {
        if (string.IsNullOrWhiteSpace(path) || !File.Exists(path)) return null;
        return new Uri(Path.GetFullPath(path));
    }
}
