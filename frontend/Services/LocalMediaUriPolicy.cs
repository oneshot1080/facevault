using System;
using System.IO;

namespace FaceVault.Services;

public static class LocalMediaUriPolicy
{
    public static bool TryCreate(string path, out Uri? uri)
    {
        uri = null;
        if (string.IsNullOrWhiteSpace(path) || !File.Exists(path)) return false;
        try
        {
            uri = new UriBuilder("file", "", -1, Path.GetFullPath(path)).Uri;
            return true;
        }
        catch (Exception) { return false; }
    }
}
