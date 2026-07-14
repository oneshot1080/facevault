// FaceVault.Core/Services/GrpcService.cs
using System;
using System.Threading.Tasks;
using System.Collections.Generic;
using Grpc.Net.Client;
using FaceVault.Proto;

namespace FaceVault.Services
{
    public class GrpcService : IGrpcService
    {
        private readonly PhotoManagement.PhotoManagementClient _client;

        public GrpcService()
        {
            var channel = GrpcChannel.ForAddress("http://localhost:50051");
            _client = new PhotoManagement.PhotoManagementClient(channel);
        }

        public async Task<Pong> PingAsync()
        {
            return await _client.PingAsync(new Empty());
        }

        public async Task<DashboardData> GetDashboardAsync()
        {
            return await _client.GetDashboardAsync(new Empty());
        }

        public async IAsyncEnumerable<StagingItem> GetStagingItemsAsync(string filterType)
        {
            var request = new GetStagingRequest { Limit = 50, Offset = 0, FilterType = filterType };
            using var call = _client.GetStagingItems(request);
            while (await call.ResponseStream.MoveNext(default))
            {
                yield return call.ResponseStream.Current;
            }
        }

        public async Task<ActionResponse> ResolveStagingItemAsync(int stagingId, string resolution)
        {
            var request = new ResolveRequest { StagingIds = { stagingId }, Resolution = resolution };
            return await _client.ResolveStagingItemsAsync(request);
        }

        public async Task<PersonsList> GetPersonsAsync()
        {
            return await _client.GetPersonsAsync(new Empty());
        }

        public async Task<ActionResponse> RenamePersonAsync(int id, string newName)
        {
            var request = new RenameRequest { PersonId = id, NewName = newName };
            return await _client.RenamePersonAsync(request);
        }

        public async Task<ActionResponse> MergePersonsAsync(int sourceId, int targetId)
        {
            var request = new MergeRequest { SourcePersonId = sourceId, TargetPersonId = targetId };
            return await _client.MergePersonsAsync(request);
        }

        public async IAsyncEnumerable<EventLogEntry> GetEventLogAsync(string filterActor)
        {
            var request = new GetLogRequest { Limit = 100, Offset = 0, FilterActor = filterActor };
            using var call = _client.GetEventLog(request);
            while (await call.ResponseStream.MoveNext(default))
            {
                yield return call.ResponseStream.Current;
            }
        }

        public async Task<ConfigResponse> GetConfigAsync()
        {
            return await _client.GetConfigAsync(new Empty());
        }

        public async Task<ConfigResponse> UpdateConfigAsync(Dictionary<string, string> settings)
        {
            var request = new ConfigUpdateRequest();
            if (settings != null)
            {
                foreach (var kvp in settings)
                {
                    request.Settings.Add(kvp.Key, kvp.Value);
                }
            }
            return await _client.UpdateConfigAsync(request);
        }

        public async Task<ActionResponse> CreatePersonAsync(string name, string samplePath)
        {
            var request = new CreatePersonRequest { Name = name, SamplePath = samplePath ?? "" };
            return await _client.CreatePersonAsync(request);
        }

        public async Task<ActionResponse> AddSampleAsync(int personId, string samplePath)
        {
            var request = new AddSampleRequest { PersonId = personId, SamplePath = samplePath };
            return await _client.AddSampleAsync(request);
        }

        public async Task<ActionResponse> DeletePersonAsync(int personId)
        {
            var request = new DeleteRequest { PersonId = personId, DeletePhysicalPhotos = false };
            return await _client.DeletePersonAsync(request);
        }

        public async Task<ActionResponse> UndoAsync(int eventId)
        {
            var request = new UndoRequest { EventId = eventId };
            return await _client.UndoAsync(request);
        }

        public async Task<ActionResponse> ResetDatabaseAsync()
        {
            return await _client.ResetDatabaseAsync(new Empty());
        }

        public async IAsyncEnumerable<ProgressUpdate> IngestPhotosAsync(List<string> paths)
        {
            var request = new IngestRequest();
            foreach (var path in paths)
            {
                request.Paths.Add(path);
            }
            using var call = _client.IngestPhotos(request);
            while (await call.ResponseStream.MoveNext(default))
            {
                yield return call.ResponseStream.Current;
            }
        }

        public async IAsyncEnumerable<ProgressUpdate> TriggerRefinementAsync(int maxCandidates = 5000, string requestId = "")
        {
            var request = new RefineRequest { MaxCandidates = maxCandidates, RequestId = requestId ?? "" };
            using var call = _client.TriggerRefinement(request);
            while (await call.ResponseStream.MoveNext(default))
            {
                yield return call.ResponseStream.Current;
            }
        }

        public async Task<ScanProgressResponse> GetScanProgressAsync()
        {
            return await _client.GetScanProgressAsync(new Empty());
        }

        public async Task<ActionResponse> StopScanAsync()
        {
            return await _client.StopScanAsync(new Empty());
        }

        public async Task<FoldersResponse> GetFoldersAsync()
        {
            return await _client.GetFoldersAsync(new Empty());
        }

        public async Task<ActionResponse> UpdateFoldersAsync(List<string> watchedFolders, List<string> excludeFolders)
        {
            var request = new FoldersUpdateRequest();
            request.WatchedFolders.AddRange(watchedFolders);
            request.ExcludeFolders.AddRange(excludeFolders);
            return await _client.UpdateFoldersAsync(request);
        }

        public async IAsyncEnumerable<EventLogEntry> GetAuditLogsAsync()
        {
            var request = new GetLogRequest { Limit = 100, Offset = 0, FilterActor = "all" };
            using var call = _client.GetEventLog(request);
            while (await call.ResponseStream.MoveNext(default))
            {
                yield return call.ResponseStream.Current;
            }
        }

        public async Task<GpuBenchmarkResponse> RunGpuBenchmarkAsync()
        {
            return await _client.RunGpuBenchmarkAsync(new Empty());
        }

        public async Task<ActionResponse> Launch3DSphereVisualizerAsync()
        {
            return await _client.Launch3DSphereVisualizerAsync(new Empty());
        }

        public async Task<EerThresholdsResponse> GetEerThresholdsAsync()
        {
            return await _client.GetEerThresholdsAsync(new Empty());
        }

        public async Task<ActionResponse> UpdatePersonThresholdAsync(int personId, float threshold)
        {
            var request = new UpdateThresholdRequest { PersonId = personId, Threshold = threshold };
            return await _client.UpdatePersonThresholdAsync(request);
        }
    }
}
