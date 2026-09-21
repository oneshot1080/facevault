using System;
using System.Collections.Generic;
using System.Linq;

namespace FaceVault.Services;

public sealed record StagingFilterRequest(string FilterType, IReadOnlyList<string> Tags, string TagMode, string SourceState, int Limit, int Offset)
{
    public StagingFilterRequest(IReadOnlyList<string> tags, string tagMode, string sourceState, int limit, int offset)
        : this("all", tags, tagMode, sourceState, limit, offset)
    {
    }
}

public static class StagingFilterPolicy
{
    public static readonly IReadOnlyList<string> RecognizedFilterTypes = new[]
    {
        "all",
        "uncertain_face",
        "suggested_person_merge",
        "suggested_split",
        "body_hint",
        "bulk_import_onboarding",
        "unidentified_group",
        "merge_suggestion"
    };

    public static bool IsRecognizedFilterType(string? filterType) =>
        !string.IsNullOrWhiteSpace(filterType) &&
        RecognizedFilterTypes.Contains(filterType.Trim(), StringComparer.OrdinalIgnoreCase);

    public static StagingFilterRequest Build(string? filterType, IEnumerable<string>? tags, string? sourceState, bool any, int page, int pageSize = 50)
    {
        var cleanFilter = IsRecognizedFilterType(filterType) ? filterType!.Trim() : "all";
        var clean = (tags ?? Array.Empty<string>()).Where(t => !string.IsNullOrWhiteSpace(t)).Select(t => t.Trim()).Distinct(StringComparer.OrdinalIgnoreCase).OrderBy(t => t, StringComparer.OrdinalIgnoreCase).ToArray();
        return new(cleanFilter, clean, any ? "any" : "all", sourceState?.Trim() ?? "", Math.Max(1, pageSize), Math.Max(0, page) * Math.Max(1, pageSize));
    }

    public static StagingFilterRequest Build(IEnumerable<string>? tags, string? sourceState, bool any, int page, int pageSize = 50) =>
        Build("all", tags, sourceState, any, page, pageSize);
}
