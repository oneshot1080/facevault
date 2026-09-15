using System;
using System.IO;

namespace FaceVault.Services;

public static class LocalMediaUriPolicy
{
    public static string NormalizePath(string path)
    {
        if (string.IsNullOrWhiteSpace(path)) return string.Empty;
        var clean = path.Trim();
        if (clean.StartsWith(@"\\?\UNC\", StringComparison.OrdinalIgnoreCase))
            clean = @"\\" + clean.Substring(8);
        else if (clean.StartsWith(@"\\?\", StringComparison.OrdinalIgnoreCase))
            clean = clean.Substring(4);
        return clean;
    }

    public static bool TryCreate(string path, out Uri? uri)
    {
        uri = null;
        var cleanPath = NormalizePath(path);
        if (string.IsNullOrWhiteSpace(cleanPath) || !File.Exists(cleanPath)) return false;
        try
        {
            uri = new Uri(Path.GetFullPath(cleanPath));
            return true;
        }
        catch (Exception) { return false; }
    }
}
