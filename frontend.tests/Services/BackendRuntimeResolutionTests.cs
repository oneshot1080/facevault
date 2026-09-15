using System;
using System.IO;
using FaceVault.Services;
using FluentAssertions;
using Xunit;

namespace FaceVault.Tests.Services;

public sealed class BackendRuntimeResolutionTests
{
    [Fact]
    public void Resolve_PrefersPackagedBackendExecutable()
    {
        var root = CreateDirectory();
        try
        {
            var appBase = Path.Combine(root, "app");
            var backend = Path.Combine(appBase, "backend");
            Directory.CreateDirectory(backend);
            File.WriteAllText(Path.Combine(backend, "facevault-backend.exe"), string.Empty);

            var runtime = BackendRuntimeResolution.Resolve(appBase, pythonOverride: null);

            runtime.IsPackaged.Should().BeTrue();
            runtime.Executable.Should().Be(Path.Combine(backend, "facevault-backend.exe"));
            runtime.WorkingDirectory.Should().Be(backend);
        }
        finally
        {
            Directory.Delete(root, recursive: true);
        }
    }

    [Fact]
    public void Resolve_UsesExplicitPythonForSourceCheckout()
    {
        var root = CreateDirectory();
        try
        {
            var appBase = Path.Combine(root, "frontend", "bin");
            var backend = Path.Combine(root, "backend");
            Directory.CreateDirectory(appBase);
            Directory.CreateDirectory(backend);
            File.WriteAllText(Path.Combine(backend, "pyproject.toml"), "[project]");

            var runtime = BackendRuntimeResolution.Resolve(appBase, @"D:\Python\python.exe");

            runtime.IsPackaged.Should().BeFalse();
            runtime.Executable.Should().Be(@"D:\Python\python.exe");
            runtime.WorkingDirectory.Should().Be(backend);
        }
        finally
        {
            Directory.Delete(root, recursive: true);
        }
    }

    [Fact]
    public void Resolve_FindsDefaultPythonWhenOverrideIsNull()
    {
        var root = CreateDirectory();
        try
        {
            var appBase = Path.Combine(root, "frontend", "bin");
            var backend = Path.Combine(root, "backend");
            Directory.CreateDirectory(appBase);
            Directory.CreateDirectory(backend);
            File.WriteAllText(Path.Combine(backend, "pyproject.toml"), "[project]");

            var runtime = BackendRuntimeResolution.Resolve(appBase, pythonOverride: null);

            runtime.IsPackaged.Should().BeFalse();
            runtime.Executable.Should().NotBeNullOrWhiteSpace();
            runtime.WorkingDirectory.Should().Be(backend);
        }
        finally
        {
            Directory.Delete(root, recursive: true);
        }
    }

    private static string CreateDirectory()
    {
        var path = Path.Combine(Path.GetTempPath(), "facevault-tests", Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(path);
        return path;
    }
}
