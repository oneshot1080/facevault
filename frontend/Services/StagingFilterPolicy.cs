using System;
using System.Collections.Generic;
using System.Linq;

namespace FaceVault.Services;

public sealed record StagingFilterRequest(IReadOnlyList<string> Tags, string TagMode, string SourceState, int Limit, int Offset);

public static class StagingFilterPolicy
{
    public static StagingFilterRequest Build(IEnumerable<string>? tags, string? sourceState, bool any, int page, int pageSize = 50)
    {
        var clean = (tags ?? Array.Empty<string>()).Where(t => !string.IsNullOrWhiteSpace(t)).Select(t => t.Trim()).Distinct(StringComparer.OrdinalIgnoreCase).OrderBy(t => t, StringComparer.OrdinalIgnoreCase).ToArray();
        return new(clean, any ? "any" : "all", sourceState?.Trim() ?? "", Math.Max(1, pageSize), Math.Max(0, page) * Math.Max(1, pageSize));
    }
}
