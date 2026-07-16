// FaceVault.Core/Services/IGrpcService.cs
using System.Threading.Tasks;
using System.Collections.Generic;
using FaceVault.Proto;

namespace FaceVault.Services
{
    public interface IGrpcService
    {
        Task<Pong> PingAsync();
        Task<ActionResponse> ShutdownAsync();
        Task<DashboardData> GetDashboardAsync();
        IAsyncEnumerable<StagingItem> GetStagingItemsAsync(string filterType, IEnumerable<string>? tags = null, string tagMode = "all", string sourceState = "", int offset = 0);
        Task<ActionResponse> ResolveStagingItemAsync(int stagingId, string resolution);
        Task<StagingReplacementCheck> CheckStagingReplacementAsync(int stagingId, string replacementPath);
        Task<ActionResponse> AttachStagingReplacementAsync(int stagingId, string replacementPath, bool confirmed);

        Task<PersonsList> GetPersonsAsync();
        Task<ActionResponse> RenamePersonAsync(int id, string newName);
        Task<ActionResponse> MergePersonsAsync(int sourceId, int targetId, string batchId = "");
        IAsyncEnumerable<EventLogEntry> GetEventLogAsync(string filterActor);
        Task<ConfigResponse> GetConfigAsync();
        Task<ConfigResponse> UpdateConfigAsync(Dictionary<string, string> settings);
        Task<ActionResponse> CreatePersonAsync(string name, string samplePath);
        Task<ActionResponse> AddSampleAsync(int personId, string samplePath);
        Task<ActionResponse> DeletePersonAsync(int personId);
        Task<ActionResponse> UndoAsync(int eventId);
        Task<ActionResponse> UndoBatchAsync(string batchId);
        Task<ActionResponse> ResetDatabaseAsync();
        IAsyncEnumerable<ProgressUpdate> IngestPhotosAsync(List<string> paths, bool forceReprocess = false);
        IAsyncEnumerable<ProgressUpdate> TriggerRefinementAsync(int maxCandidates = 5000, string requestId = "");
        Task<ActionResponse> AssignFacesAsync(IEnumerable<int> faceIds, int personId = 0, int subclusterId = 0, string requestId = "");
        IAsyncEnumerable<ProgressUpdate> GetOperationProgressAsync(string jobId);
        Task<CompositeActionPreview> PreviewCompositeActionAsync(string actionType, int sourcePersonId = 0, int targetPersonId = 0);
        Task<ActionResponse> ApplyCompositeActionAsync(string actionType, int sourcePersonId = 0, int targetPersonId = 0, string requestId = "");
        Task<ScanProgressResponse> GetScanProgressAsync();
        Task<ActionResponse> StopScanAsync();
        Task<FoldersResponse> GetFoldersAsync();
        Task<ActionResponse> UpdateFoldersAsync(List<string> watchedFolders, List<string> excludeFolders);
        IAsyncEnumerable<EventLogEntry> GetAuditLogsAsync();
        Task<GpuBenchmarkResponse> RunGpuBenchmarkAsync();
        Task<ActionResponse> Launch3DSphereVisualizerAsync();
        Task<EerThresholdsResponse> GetEerThresholdsAsync();
        Task<ActionResponse> UpdatePersonThresholdAsync(int personId, float threshold);
    }
}
