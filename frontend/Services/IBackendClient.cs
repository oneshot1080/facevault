using System;
using System.Collections.Generic;
using System.Threading.Tasks;

namespace FaceVault.Services;

public interface IBackendClient
{
    Task<HealthResponse> PingAsync();
    Task<ActionResult> ShutdownAsync();
    Task<DashboardData> GetDashboardAsync();
    Task<ConfigResponse> GetConfigAsync();
    Task<ConfigResponse> UpdateConfigAsync(Dictionary<string, string> settings);
    Task<ConfigResponse> UpdateConfigAsync(IReadOnlyDictionary<string, string> settings);
    Task<FoldersResponse> GetFoldersAsync();
    Task<ActionResult> UpdateFoldersAsync(List<string> watchedFolders, List<string> excludeFolders);
    Task<ActionResult> UpdateFoldersAsync(IReadOnlyList<string> watchedFolders, IReadOnlyList<string> excludeFolders);

    Task<PersonsList> GetPersonsAsync();
    Task<ActionResult> CreatePersonAsync(string name, string samplePath);
    Task<ActionResult> EnrollPersonAsync(string? name = null, IReadOnlyList<string>? samplePaths = null, IReadOnlyList<int>? faceIds = null, int? personId = null);
    Task<ActionResult> UpdatePersonAsync(int personId, PersonPatchRequest request);
    Task<ActionResult> RenamePersonAsync(int id, string newName);
    Task<ActionResult> UpdatePersonThresholdAsync(int personId, float threshold);
    Task<ActionResult> AddSampleAsync(int personId, string samplePath);
    Task<ActionResult> DeletePersonAsync(int personId);
    Task<ActionResult> MergePersonsAsync(int sourcePersonId, int targetPersonId, string batchId = "");

    Task<StagingListResponse> GetStagingItemsAsync(
        string filterType = "all",
        IReadOnlyList<string>? tags = null,
        string tagMode = "all",
        string sourceState = "",
        int limit = 50,
        int offset = 0);
    Task<StagingListResponse> GetStagingItemsAsync(
        string filterType,
        IEnumerable<string>? tags = null,
        string tagMode = "all",
        string sourceState = "",
        int offset = 0);
    Task<ActionResult> ResolveStagingItemAsync(int stagingId, string resolution);
    Task<ActionResult> ResolveStagingItemsAsync(IReadOnlyList<int> stagingIds, string resolution);
    Task<ActionResult> ApproveMergeSuggestionAsync(int stagingId);
    Task<ActionResult> DismissMergeSuggestionAsync(int stagingId);
    Task<ActionResult> ApproveAllMergeSuggestionsAsync();
    Task<StagingReplacementCheck> CheckStagingReplacementAsync(int stagingId, string replacementPath);
    Task<ActionResult> AttachStagingReplacementAsync(int stagingId, string replacementPath, bool confirmed);
    Task<AutoClassifyResult> AutoClassifyStagingAsync();

    Task<EventLogListResponse> GetEventLogAsync(string filterActor = "all", int limit = 100, int offset = 0);
    Task<EventLogListResponse> GetAuditLogsAsync(int limit = 100, int offset = 0);
    Task<ActionResult> UndoAsync(int eventId);
    Task<ActionResult> UndoBatchAsync(string batchId);

    Task<OperationDto> StartScanAsync(ScanStartRequest request);
    Task<OperationDto> StartRefinementAsync(RefinementStartRequest? request = null);
    Task<OperationDto> GetOperationAsync(string operationId);
    Task<ActionResult> CancelOperationAsync(string operationId);

    Task<ActionResult> AssignFacesAsync(FaceAssignmentRequest request);
    Task<ActionResult> AssignFacesAsync(IEnumerable<int> faceIds, int personId = 0, int subclusterId = 0, string requestId = "");

    Task<CompositeActionPreview> PreviewCompositeActionAsync(CompositeActionRequest request);
    Task<CompositeActionPreview> PreviewCompositeActionAsync(string actionType, int sourcePersonId = 0, int targetPersonId = 0);
    Task<ActionResult> ApplyCompositeActionAsync(CompositeActionRequest request);
    Task<ActionResult> ApplyCompositeActionAsync(string actionType, int sourcePersonId = 0, int targetPersonId = 0, string requestId = "");

    Task<GpuBenchmarkResponse> RunGpuBenchmarkAsync();
}
