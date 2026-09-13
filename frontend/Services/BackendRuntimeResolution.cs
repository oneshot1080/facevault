using System;
using System.IO;

namespace FaceVault.Services;

public sealed record BackendRuntime(string Executable, string WorkingDirectory, bool IsPackaged);

public static class BackendRuntimeResolution
{
    public static BackendRuntime Resolve(string appBaseDirectory, string? pythonOverride)
    {
        var baseDirectory = Path.GetFullPath(appBaseDirectory);
        var packagedBackend = Path.Combine(baseDirectory, "backend");
        var packagedExecutable = Path.Combine(packagedBackend, "facevault-backend.exe");
        if (File.Exists(packagedExecutable))
            return new BackendRuntime(packagedExecutable, packagedBackend, IsPackaged: true);

        var sourceBackend = FindSourceBackend(baseDirectory)
            ?? throw new FileNotFoundException("FaceVault backend was not found beside the app or in this source checkout.");
        var python = string.IsNullOrWhiteSpace(pythonOverride) ? "python.exe" : pythonOverride;
        return new BackendRuntime(python, sourceBackend, IsPackaged: false);
    }

    private static string? FindSourceBackend(string startDirectory)
    {
        for (var directory = new DirectoryInfo(startDirectory); directory != null; directory = directory.Parent)
        {
            var backend = Path.Combine(directory.FullName, "backend");
            if (File.Exists(Path.Combine(backend, "pyproject.toml")))
                return backend;
        }
        return null;
    }
}
