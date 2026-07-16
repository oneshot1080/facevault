using FaceVault.Proto;
using FaceVault.Services;
using Xunit;

namespace FaceVault.Tests.Services;

public sealed class StagingResolutionPolicyTests
{
    [Fact]
    public void TryBuildPersonResolution_rejects_assign_without_a_selected_person()
    {
        var valid = StagingResolutionPolicy.TryBuildPersonResolution(
            create: false, name: "", selectedPerson: null, out var resolution, out var error);

        Assert.False(valid);
        Assert.Empty(resolution);
        Assert.Equal("Choose a person before confirming.", error);
    }

    [Fact]
    public void TryBuildPersonResolution_builds_assign_for_the_selected_person()
    {
        var person = new PersonItem { Id = 42, Name = "Alice" };

        var valid = StagingResolutionPolicy.TryBuildPersonResolution(
            create: false, name: "", selectedPerson: person, out var resolution, out var error);

        Assert.True(valid);
        Assert.Equal("assign:42", resolution);
        Assert.Empty(error);
    }

    [Fact]
    public void FailureMessage_preserves_the_backend_reason()
    {
        var response = new ActionResponse { Success = false, Message = "Source photo is unavailable" };

        Assert.Equal("Source photo is unavailable", StagingResolutionPolicy.FailureMessage(response));
    }

    [Fact]
    public void ShouldRemoveCard_requires_backend_success()
    {
        Assert.True(StagingResolutionPolicy.ShouldRemoveCard(new ActionResponse { Success = true }));
        Assert.False(StagingResolutionPolicy.ShouldRemoveCard(new ActionResponse { Success = false }));
    }

    [Fact]
    public void ReplacementFailureMessage_for_pending_source_requests_recheck()
    {
        var message = StagingResolutionPolicy.ReplacementFailureMessage("replacement_pending");

        Assert.Contains("Choose the source file again", message);
        Assert.Contains("check replacement", message);
    }

    [Fact]
    public void ReplacementFailureMessage_for_missing_source_requests_retry()
    {
        var message = StagingResolutionPolicy.ReplacementFailureMessage("missing");

        Assert.Contains("Choose the source file", message);
        Assert.Contains("try again", message);
    }
}
