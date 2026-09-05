using System;
using System.IO;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using FaceVault.Services;
using FluentAssertions;
using Xunit;

namespace FaceVault.Tests.Services;

public sealed class HttpBackendStartupContractTests
{
    private static string GetProjectRoot() =>
        Path.GetFullPath(Path.Combine(AppContext.BaseDirectory, "..", "..", "..", ".."));

    [Fact]
    public void GenerateLaunchToken_Produces32Bytes_64HexCharacters_CryptographicallyRandom()
    {
        var token1 = BackendStartupCoordinator.GenerateLaunchToken();
        var token2 = BackendStartupCoordinator.GenerateLaunchToken();

        token1.Should().NotBeNullOrWhiteSpace();
        token1.Length.Should().Be(64);
        Regex.IsMatch(token1, "^[0-9A-Fa-f]{64}$").Should().BeTrue();

        var bytes = Convert.FromHexString(token1);
        bytes.Length.Should().Be(32);

        token2.Length.Should().Be(64);
        token1.Should().NotBe(token2, "each generated token must be cryptographically distinct");
    }

    [Fact]
    public void CreateProcessStartInfo_SetsTokenAndParentPid_AndLoopbackHttpArguments()
    {
        var token = BackendStartupCoordinator.GenerateLaunchToken();
        var parentPid = 9876;
        var workingDir = Path.Combine(GetProjectRoot(), "backend");

        var startInfo = BackendStartupCoordinator.CreateProcessStartInfo(
            token: token,
            parentPid: parentPid,
            workingDir: workingDir,
            customPythonPath: @"C:\CustomPython\python.exe");

        startInfo.Should().NotBeNull();
        startInfo.EnvironmentVariables["FACEVAULT_LAUNCH_TOKEN"].Should().Be(token);
        startInfo.EnvironmentVariables["FACEVAULT_PARENT_PID"].Should().Be(parentPid.ToString());
        startInfo.Arguments.Should().Contain("-m facevault.main run-http");
        startInfo.Arguments.Should().NotContain("run-grpc");
        startInfo.RedirectStandardOutput.Should().BeTrue();
        startInfo.RedirectStandardError.Should().BeTrue();
        startInfo.UseShellExecute.Should().BeFalse();
        startInfo.CreateNoWindow.Should().BeTrue();
        startInfo.FileName.Should().Be(@"C:\CustomPython\python.exe");
    }

    [Fact]
    public void CreateProcessStartInfo_ResolvesPythonExecutable_PrioritizingEnvironmentVariable()
    {
        var token = new string('A', 64);
        var originalEnv = Environment.GetEnvironmentVariable("FACEVAULT_PYTHON_PATH");
        try
        {
            Environment.SetEnvironmentVariable("FACEVAULT_PYTHON_PATH", @"C:\SpecialEnv\python.exe");

            var startInfo = BackendStartupCoordinator.CreateProcessStartInfo(token, 1000);
            startInfo.FileName.Should().Be(@"C:\SpecialEnv\python.exe");
        }
        finally
        {
            Environment.SetEnvironmentVariable("FACEVAULT_PYTHON_PATH", originalEnv);
        }
    }

    [Theory]
    [InlineData("{\"status\":\"ready\",\"port\":50055}", 50055)]
    [InlineData("  {\"status\": \"ready\", \"port\": 8080}  ", 8080)]
    [InlineData("{\"port\":49152,\"status\":\"ready\"}", 49152)]
    public void TryParseReadinessLine_AcceptsValidReadyJsonLine_ExtractsPort(string line, int expectedPort)
    {
        var parsed = BackendStartupCoordinator.TryParseReadinessLine(line, out var port);

        parsed.Should().BeTrue();
        port.Should().Be(expectedPort);
    }

    [Theory]
    [InlineData("{\"status\":\"starting\",\"port\":50055}")]
    [InlineData("{\"status\":\"error\",\"message\":\"Failed to bind\"}")]
    [InlineData("{\"status\":\"ready\"}")]
    [InlineData("{\"status\":\"ready\",\"port\":0}")]
    [InlineData("{\"status\":\"ready\",\"port\":-1}")]
    [InlineData("{\"status\":\"ready\",\"port\":70000}")]
    [InlineData("{\"status\":\"ready\",\"port\":\"not_a_number\"}")]
    [InlineData("not a valid json line")]
    [InlineData("")]
    [InlineData("   ")]
    [InlineData(null)]
    public void TryParseReadinessLine_RejectsInvalidOrMissingPort_OrNonReadyStatus_OrMalformedJson(string? line)
    {
        var parsed = BackendStartupCoordinator.TryParseReadinessLine(line, out var port);

        parsed.Should().BeFalse();
        port.Should().Be(0);
    }

    [Fact]
    public async Task ReadReadinessPortAsync_ExtractsPort_FromStdoutStream()
    {
        var streamContent = "Starting FaceVault backend...\nInfo: Initializing DB\n{\"status\":\"ready\",\"port\":54321}\n";
        using var reader = new StringReader(streamContent);

        var port = await BackendStartupCoordinator.ReadReadinessPortAsync(reader);

        port.Should().Be(54321);
    }

    [Fact]
    public async Task ReadReadinessPortAsync_ThrowsException_IfStdoutClosesWithoutReadiness()
    {
        var streamContent = "Starting FaceVault backend...\nError: Python crashed with exit code 1\n";
        using var reader = new StringReader(streamContent);

        var act = async () => await BackendStartupCoordinator.ReadReadinessPortAsync(reader);

        await act.Should().ThrowAsync<InvalidOperationException>()
            .WithMessage("*readiness*");
    }

    [Fact]
    public void AppSourceContract_AppOwnsSingleHttpClient_AndExposesBackendClient()
    {
        var root = GetProjectRoot();
        var appCode = File.ReadAllText(Path.Combine(root, "frontend", "App.xaml.cs"));

        // App exposes public static IBackendClient BackendClient { get; private set; }
        appCode.Should().MatchRegex(@"public\s+static\s+IBackendClient\s+BackendClient\s*\{\s*get;");

        // App owns HttpClient instance for process lifetime
        appCode.Should().MatchRegex(@"(private|protected)(\s+static)?(\s+readonly)?\s+HttpClient\??\s+_httpClient");
        // Only one new HttpClient() exists in App.xaml.cs
        Regex.Matches(appCode, @"new\s+HttpClient\s*\(").Count.Should().Be(1);

        // App constructs HttpBackendClient passing the shared HttpClient, base Uri, and launch token
        appCode.Should().MatchRegex(@"new\s+HttpBackendClient\s*\(\s*_httpClient");
    }

    [Fact]
    public void AppSourceContract_NoViewsOrMainWindowDirectlyInstantiateBackendClient()
    {
        var root = GetProjectRoot();
        var viewsDir = Path.Combine(root, "frontend", "Views");
        var viewFiles = Directory.GetFiles(viewsDir, "*.xaml.cs", SearchOption.AllDirectories);

        viewFiles.Should().NotBeEmpty();
        foreach (var viewFile in viewFiles)
        {
            var code = File.ReadAllText(viewFile);
            code.Should().NotContain("new HttpBackendClient(",
                $"view {Path.GetFileName(viewFile)} must not instantiate HttpBackendClient directly; it must use App.BackendClient");
        }

        var mainWindowFile = Path.Combine(root, "frontend", "MainWindow.xaml.cs");
        var mainWindowCode = File.ReadAllText(mainWindowFile);
        mainWindowCode.Should().NotContain("new HttpBackendClient(",
            "MainWindow must not instantiate HttpBackendClient directly; it must use App.BackendClient");
        mainWindowCode.Should().NotContain("new Services.HttpBackendClient(",
            "MainWindow must not instantiate HttpBackendClient directly; it must use App.BackendClient");
    }

    [Fact]
    public void AppSourceContract_ActivationRedirectBeforeBackendStart_AndStartupFailureExitsWithoutMainWindow()
    {
        var root = GetProjectRoot();
        var appCode = File.ReadAllText(Path.Combine(root, "frontend", "App.xaml.cs"));

        // Single instance check with AppInstance should occur before EnsureBackendReadyAsync in OnLaunched
        var onLaunchedIndex = appCode.IndexOf("OnLaunched(");
        onLaunchedIndex.Should().BeGreaterThan(-1);
        var appInstanceIndex = appCode.IndexOf("AppInstance", onLaunchedIndex);
        var ensureReadyIndex = appCode.IndexOf("EnsureBackendReadyAsync(", onLaunchedIndex);
        var mainWindowNewIndex = appCode.IndexOf("new MainWindow(", onLaunchedIndex);

        appInstanceIndex.Should().BeGreaterThan(-1, "App.OnLaunched must check AppInstance redirection");
        ensureReadyIndex.Should().BeGreaterThan(-1, "App.OnLaunched must ensure backend ready");
        mainWindowNewIndex.Should().BeGreaterThan(-1, "App.OnLaunched creates MainWindow on success");

        appInstanceIndex.Should().BeLessThan(ensureReadyIndex,
            "AppInstance duplicate activation check must happen before starting/ensuring backend");
        ensureReadyIndex.Should().BeLessThan(mainWindowNewIndex,
            "Backend readiness must be checked before creating MainWindow");

        // Actionable failure check exists: if not ready, show dialog / exit without creating MainWindow
        appCode.Should().Contain("Exit()");
    }
}
