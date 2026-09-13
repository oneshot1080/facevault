using System;
using System.IO;
using System.Linq;
using System.Text.RegularExpressions;
using FluentAssertions;
using Xunit;

namespace FaceVault.Tests.Services;

public sealed class TransportAbsenceContractTests
{
    private static string GetProjectRoot() =>
        Path.GetFullPath(Path.Combine(AppContext.BaseDirectory, "..", "..", "..", ".."));

    [Fact]
    public void FaceVaultCsproj_ContainsNoGrpcOrProtobufReferences()
    {
        var root = GetProjectRoot();
        var csprojPath = Path.Combine(root, "frontend", "FaceVault.csproj");
        var content = File.ReadAllText(csprojPath);

        content.Should().NotContain("Google.Protobuf");
        content.Should().NotContain("Grpc.Net.Client");
        content.Should().NotContain("Grpc.Tools");
        content.Should().NotContain("<Protobuf");
    }

    [Fact]
    public void FaceVaultCsproj_DoesNotReferenceAMissingPublishProfile()
    {
        var root = GetProjectRoot();
        var csprojPath = Path.Combine(root, "frontend", "FaceVault.csproj");
        var content = File.ReadAllText(csprojPath);

        content.Should().NotContain("<PublishProfile>");
    }

    [Fact]
    public void FaceVaultTestsCsproj_ContainsNoGrpcOrProtobufReferences()
    {
        var root = GetProjectRoot();
        var csprojPath = Path.Combine(root, "frontend.tests", "FaceVault.Tests.csproj");
        var content = File.ReadAllText(csprojPath);

        content.Should().NotContain("Google.Protobuf");
        content.Should().NotContain("Grpc.Net.Client");
        content.Should().NotContain("Photomgmt.cs");
        content.Should().NotContain("PhotomgmtGrpc.cs");
    }

    [Fact]
    public void NoGeneratedProtosFilesExist()
    {
        var root = GetProjectRoot();
        var protosDir = Path.Combine(root, "frontend", "Protos");
        if (Directory.Exists(protosDir))
        {
            var files = Directory.GetFiles(protosDir, "*.*", SearchOption.AllDirectories);
            files.Should().BeEmpty("no generated proto files should exist in frontend/Protos");
        }
    }

    [Fact]
    public void HttpBackendClient_ContainsNoHardcoded50051OrEndpointOverride()
    {
        var root = GetProjectRoot();
        var clientPath = Path.Combine(root, "frontend", "Services", "HttpBackendClient.cs");
        var content = File.ReadAllText(clientPath);

        content.Should().NotContain("50051", "port 50051 should not appear in production HTTP client");
        content.Should().NotContain("FACEVAULT_HTTP_ENDPOINT", "remote endpoint override should not appear in production HTTP client");
    }

    [Fact]
    public void NoProductionCSharpFilesContainGrpcOrProtoUsings()
    {
        var root = GetProjectRoot();
        var frontendDir = Path.Combine(root, "frontend");
        var csFiles = Directory.GetFiles(frontendDir, "*.cs", SearchOption.AllDirectories)
            .Where(f => !f.Contains(Path.DirectorySeparatorChar + "obj" + Path.DirectorySeparatorChar) &&
                        !f.Contains(Path.DirectorySeparatorChar + "bin" + Path.DirectorySeparatorChar))
            .ToList();

        csFiles.Should().NotBeEmpty();
        foreach (var file in csFiles)
        {
            var text = File.ReadAllText(file);
            text.Should().NotContain("using Grpc", $"{Path.GetFileName(file)} should not use Grpc");
            text.Should().NotContain("using Google.Protobuf", $"{Path.GetFileName(file)} should not use Google.Protobuf");
            text.Should().NotContain("using FaceVault.Proto", $"{Path.GetFileName(file)} should not use FaceVault.Proto");
        }
    }
}
