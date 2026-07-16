using FaceVault.Proto;

namespace FaceVault.Services;

public static class StagingResolutionPolicy
{
    public static bool TryBuildPersonResolution(
        bool create,
        string? name,
        PersonItem? selectedPerson,
        out string resolution,
        out string error)
    {
        if (create)
        {
            var displayName = name?.Trim() ?? "";
            if (displayName.Length == 0)
            {
                resolution = "";
                error = "Enter a person name before confirming.";
                return false;
            }

            resolution = $"create:{displayName}";
            error = "";
            return true;
        }

        if (selectedPerson is null)
        {
            resolution = "";
            error = "Choose a person before confirming.";
            return false;
        }

        resolution = $"assign:{selectedPerson.Id}";
        error = "";
        return true;
    }

    public static bool ShouldRemoveCard(ActionResponse response) => response.Success;

    public static bool ShouldReloadAfterReplacement(ActionResponse response) => response.Success;

    public static string FailureMessage(ActionResponse response)
        => string.IsNullOrWhiteSpace(response.Message)
            ? "The backend did not resolve this staging item."
            : response.Message;

    public static string ReplacementFailureMessage(string sourceState)
        => string.Equals(sourceState, "replacement_pending", System.StringComparison.OrdinalIgnoreCase)
            ? "The replacement is no longer available. Choose the source file again and check replacement before attaching."
            : "The source file could not be attached. Choose the source file and try again.";

    public static string ReplacementRejectedMessage(string? backendMessage)
        => string.IsNullOrWhiteSpace(backendMessage)
            ? "This source does not match the staging identity. Choose another source and check similarity."
            : $"{backendMessage} Choose another source and check similarity.";
}
