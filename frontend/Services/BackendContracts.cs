using System;
using System.Collections.Generic;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace FaceVault.Services;

public sealed record ActionResult(bool Success, string Message = "");

public sealed record HealthResponse(string Status, string Timestamp);

public sealed record DashboardData(
    int TotalPhotos,
    int ActivePersons,
    int StagingItemsCount,
    int CorruptPhotos,
    string DbSizeBytes,
    IReadOnlyList<string> RecentLogsSummary,
    int MovedToday);

public sealed record ConfigResponse(IReadOnlyDictionary<string, string> Settings);

public sealed record FoldersResponse(
    IReadOnlyList<string> WatchedFolders,
    IReadOnlyList<string> ExcludeFolders);

public sealed record FolderUpdateRequest(
    IReadOnlyList<string> WatchedFolders,
    IReadOnlyList<string> ExcludeFolders);

public sealed record PersonDto(
    int Id,
    string Name,
    int SampleCount,
    float AverageSimilarity,
    float? CustomThreshold,
    float? DynamicThreshold,
    string? ClusterThresholdsJson,
    IReadOnlyList<string> PhotoPaths,
    IReadOnlyList<FaceItemDto> Faces);

public sealed record FaceItemDto(
    int FaceId,
    string PhotoPath,
    float BboxX,
    float BboxY,
    float BboxW,
    float BboxH);

public sealed record PersonsList(IReadOnlyList<PersonDto> Items);

public sealed record PersonCreateRequest(string Name, string SamplePath);

public sealed record PersonPatchRequest(string? Name = null, float? CustomThreshold = null);

public sealed record PersonSampleRequest(string SamplePath);

public sealed record PersonMergeRequest(int SourcePersonId, int TargetPersonId, string BatchId);

public sealed record PersonEnrollRequest(
    string? Name = null,
    IReadOnlyList<string>? SamplePaths = null,
    IReadOnlyList<int>? FaceIds = null);

public sealed record StagingListResponse(
    IReadOnlyList<StagingItemDto> Items,
    int Limit,
    int Offset,
    int Total);

public sealed record StagingItemDto(
    int Id,
    string ItemType,
    string PayloadJson,
    string CreatedAt,
    int PhotoId,
    int RepresentativeFaceId,
    string PreviewPath,
    string SourceState,
    IReadOnlyList<string> Tags,
    string ReviewState);

public sealed record StagingResolveRequest(IReadOnlyList<int> StagingIds, string Resolution);

public sealed record StagingReplacementCheck(
    bool Accepted,
    bool ConfirmationRequired,
    float Distance,
    string Message);

public sealed record StagingReplacementAttachRequest(string ReplacementPath, bool Confirmed);

public sealed record EventLogListResponse(
    IReadOnlyList<EventLogEntryDto> Items,
    int Limit,
    int Offset,
    int Total);

public sealed record EventLogEntryDto(
    int EventId,
    string Timestamp,
    string EventType,
    string Actor,
    string TargetType,
    int TargetId,
    string BeforeState,
    string AfterState,
    string TriggerReason,
    string BatchId);

public sealed record UndoBatchRequest(string BatchId);

public sealed record OperationDto(
    string Id,
    string Kind,
    bool Running,
    bool Finished,
    bool Cancelled,
    int Total,
    int Processed,
    int Ingested,
    int Skipped,
    int Moved,
    int Errors,
    string CurrentFile,
    string StatusMessage,
    int Copied = 0,
    int Unknown = 0,
    [property: JsonPropertyName("no_face")] int NoFace = 0,
    IReadOnlyList<string>? FileLogs = null);

public sealed record ScanStartRequest(IReadOnlyList<string> Paths, bool forceReprocess = false);

public sealed record RefinementStartRequest(
    int? MaxCandidates = null,
    string? RequestId = null,
    double? SinceUnix = null);

public sealed record FaceAssignmentRequest(
    IReadOnlyList<int> FaceIds,
    int PersonId = 0,
    int SubclusterId = 0,
    string RequestId = "");

public sealed record CompositeActionPreview(bool Allowed, string PreviewJson, string Message);

public sealed record CompositeActionRequest(
    string ActionType,
    int SourcePersonId = 0,
    int TargetPersonId = 0,
    IReadOnlyList<int>? TargetIds = null,
    string RequestId = "")
{
    public IReadOnlyList<int> TargetIds { get; init; } = TargetIds ?? Array.Empty<int>();
}

public sealed record GpuBenchmarkResponse(
    string DeviceName,
    double IterationsPerSecond,
    string BackendUsed);

public sealed record AutoClassifyResult(
    bool Success,
    int ClassifiedCount,
    int RemainingCount,
    string Message);

public sealed record ApiErrorResponse(string Code, string Message);

public class BackendException : Exception
{
    public string Code { get; }

    public BackendException(string code, string message)
        : base(message)
    {
        Code = code;
    }

    public BackendException(string code, string message, Exception? innerException)
        : base(message, innerException)
    {
        Code = code;
    }
}

public static class BackendSerialization
{
    public static readonly JsonSerializerOptions Options = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.CamelCase,
        PropertyNameCaseInsensitive = true,
        DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull,
    };
}
