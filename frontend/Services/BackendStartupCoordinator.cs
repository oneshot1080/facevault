using System;
using System.Diagnostics;
using System.IO;
using System.Threading;
using System.Threading.Tasks;

namespace FaceVault.Services;

public sealed class BackendStartupCoordinator
{
    private readonly SemaphoreSlim _gate = new(1, 1);
    private readonly TimeSpan _pollInterval;
    private readonly TimeSpan _readyTimeout;

    public BackendStartupCoordinator(TimeSpan? pollInterval = null, TimeSpan? readyTimeout = null)
    {
        _pollInterval = pollInterval ?? TimeSpan.FromMilliseconds(250);
        _readyTimeout = readyTimeout ?? TimeSpan.FromSeconds(60);
    }

    public async Task<bool> EnsureReadyAsync(Func<Task<bool>> ping, Func<Task> spawn)
    {
        await _gate.WaitAsync();
        try
        {
            try
            {
                if (await ping())
                    return true;
            }
            catch
            {
                // initial ping may fail before backend is spawned
            }

            try
            {
                await spawn();
            }
            catch
            {
                return false;
            }

            var deadline = DateTime.UtcNow.Add(_readyTimeout);
            while (DateTime.UtcNow < deadline)
            {
                await Task.Delay(_pollInterval);
                try
                {
                    if (await ping())
                        return true;
                }
                catch
                {
                    // continue polling until deadline
                }
            }

            return false;
        }
        finally
        {
            _gate.Release();
        }
    }

    public static string GenerateLaunchToken()
    {
        return Convert.ToHexString(System.Security.Cryptography.RandomNumberGenerator.GetBytes(32));
    }

    public static bool TryParseReadinessLine(string? line, out int port)
    {
        port = 0;
        if (string.IsNullOrWhiteSpace(line))
            return false;

        try
        {
            using var doc = System.Text.Json.JsonDocument.Parse(line.Trim());
            var root = doc.RootElement;
            if (root.ValueKind != System.Text.Json.JsonValueKind.Object)
                return false;

            if (!root.TryGetProperty("status", out var statusProp) ||
                statusProp.ValueKind != System.Text.Json.JsonValueKind.String ||
                statusProp.GetString() != "ready")
            {
                return false;
            }

            if (!root.TryGetProperty("port", out var portProp) ||
                portProp.ValueKind != System.Text.Json.JsonValueKind.Number ||
                !portProp.TryGetInt32(out var parsedPort) ||
                parsedPort <= 0 || parsedPort > 65535)
            {
                return false;
            }

            port = parsedPort;
            return true;
        }
        catch
        {
            return false;
        }
    }

    public static ProcessStartInfo CreateProcessStartInfo(
        string token,
        int parentPid,
        string? workingDir = null,
        string? customPythonPath = null)
    {
        var pythonExe = customPythonPath;
        if (string.IsNullOrWhiteSpace(pythonExe))
        {
            pythonExe = Environment.GetEnvironmentVariable("FACEVAULT_PYTHON_PATH");
        }
        if (string.IsNullOrWhiteSpace(pythonExe))
        {
            const string devCondaPath = @"C:\Users\Admin\miniconda3\envs\gpu_env\python.exe";
            if (File.Exists(devCondaPath))
                pythonExe = devCondaPath;
            else
                pythonExe = "python";
        }

        var resolvedWorkingDir = workingDir;
        if (string.IsNullOrWhiteSpace(resolvedWorkingDir))
        {
            resolvedWorkingDir = Path.GetFullPath(
                Path.Combine(AppDomain.CurrentDomain.BaseDirectory, @"..\..\..\..\..\..\backend"));
        }

        var startInfo = new ProcessStartInfo
        {
            FileName = pythonExe,
            Arguments = "-m facevault.main run-http",
            WorkingDirectory = resolvedWorkingDir,
            CreateNoWindow = true,
            UseShellExecute = false,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
        };

        startInfo.EnvironmentVariables["FACEVAULT_LAUNCH_TOKEN"] = token;
        startInfo.EnvironmentVariables["FACEVAULT_PARENT_PID"] = parentPid.ToString();
        return startInfo;
    }

    public static async Task<int> ReadReadinessPortAsync(TextReader reader, CancellationToken cancellationToken = default)
    {
        while (true)
        {
            cancellationToken.ThrowIfCancellationRequested();
            var line = await reader.ReadLineAsync(cancellationToken);
            if (line == null)
            {
                throw new InvalidOperationException("Backend process closed stdout without reporting readiness.");
            }
            if (TryParseReadinessLine(line, out var port))
            {
                return port;
            }
        }
    }
}
