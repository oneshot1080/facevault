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
        var python = string.IsNullOrWhiteSpace(pythonOverride) ? FindDefaultPython(sourceBackend) : pythonOverride;
        return new BackendRuntime(python, sourceBackend, IsPackaged: false);
    }

    public static string FindDefaultPython(string? sourceBackend = null)
    {
        var envPython = Environment.GetEnvironmentVariable("FACEVAULT_PYTHON_PATH");
        if (!string.IsNullOrWhiteSpace(envPython) && File.Exists(envPython))
        {
            return Path.GetFullPath(envPython);
        }

        var userProfile = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        var candidates = new[]
        {
            Path.Combine(userProfile, "miniconda3", "envs", "gpu_env", "python.exe"),
            Path.Combine(userProfile, "anaconda3", "envs", "gpu_env", "python.exe"),
            !string.IsNullOrWhiteSpace(sourceBackend) ? Path.Combine(sourceBackend, "..", ".venv", "Scripts", "python.exe") : null,
            !string.IsNullOrWhiteSpace(sourceBackend) ? Path.Combine(sourceBackend, ".venv", "Scripts", "python.exe") : null,
        };

        foreach (var candidate in candidates)
        {
            if (string.IsNullOrWhiteSpace(candidate))
                continue;

            try
            {
                if (File.Exists(candidate))
                    return Path.GetFullPath(candidate);
            }
            catch
            {
                // ignore path errors
            }
        }

        return "python.exe";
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
