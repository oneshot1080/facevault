using System;
using System.Text.RegularExpressions;

namespace FaceVault.Services;

public static class ScanDepthPolicy
{
    public static string ToStoredValue(string? display)
    {
        if (string.Equals(display?.Trim(), "Unlimited", StringComparison.OrdinalIgnoreCase))
            return "all";

        var match = Regex.Match(display ?? string.Empty, "\\d+");
        return match.Success && int.TryParse(match.Value, out var depth)
            ? Math.Max(0, depth).ToString()
            : "0";
    }

    public static string ToDisplayValue(string? stored)
    {
        if (string.Equals(stored?.Trim(), "all", StringComparison.OrdinalIgnoreCase))
            return "Unlimited";

        if (!int.TryParse(stored, out var depth) || depth < 0)
            depth = 0;
        return depth == 0
            ? "This folder only (0)"
            : $"{depth} subfolder level{(depth == 1 ? string.Empty : "s")}";
    }
}
