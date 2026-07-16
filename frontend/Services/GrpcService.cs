// FaceVault.Core/Services/GrpcService.cs
using System;
using System.Threading.Tasks;
using System.Collections.Generic;
using System.Linq;
using System.IO.Pipes;
using System.Net.Http;
using Grpc.Core;
using Grpc.Net.Client;
using FaceVault.Proto;

namespace FaceVault.Services
{
    public class GrpcService : IGrpcService
    {
        public const string DefaultEndpoint = "http://127.0.0.1:50051";
        private readonly PhotoManagement.PhotoManagementClient _client;
        private static readonly object CircuitLock = new object();
        private static int _consecutiveFailures;
        private static DateTime _circuitOpenUntilUtc;

        public GrpcService()
        {
            var endpoint = Environment.GetEnvironmentVariable("FACEVAULT_GRPC_ENDPOINT") ?? DefaultEndpoint;
            if (endpoint.StartsWith("npipe://", StringComparison.OrdinalIgnoreCase))
            {
                var handler = new SocketsHttpHandler
                {
                    ConnectCallback = async (context, cancellationToken) =>
                    {
                        var pipeName = endpoint[(endpoint.LastIndexOf('/') + 1)..];
                        var stream = new NamedPipeClientStream(".", pipeName, PipeDirection.InOut, PipeOptions.Asynchronous);
                        await stream.ConnectAsync(cancellationToken);
                        return stream;
                    }
                };
                _client = new PhotoManagement.PhotoManagementClient(
                    GrpcChannel.ForAddress("http://localhost", new GrpcChannelOptions { HttpHandler = handler }));
                return;
            }
            _client = new PhotoManagement.PhotoManagementClient(GrpcChannel.ForAddress(endpoint));
        }

        private static async Task<T> WithRetry<T>(Func<Task<T>> operation)
        {
            lock (CircuitLock)
            {
                if (DateTime.UtcNow < _circuitOpenUntilUtc)
                    throw new RpcException(new Status(StatusCode.Unavailable, "Backend circuit breaker is open"));
            }
            RpcException? last = null;
            for (var attempt = 0; attempt < 3; attempt++)
            {
                try
                {
                    var result = await operation();
                    lock (CircuitLock) _consecutiveFailures = 0;
                    return result;
                }
                catch (RpcException ex) when (ex.StatusCode == StatusCode.Unavailable || ex.StatusCode == StatusCode.DeadlineExceeded)
                {
                    last = ex;
                    await Task.Delay(TimeSpan.FromMilliseconds(100 * (attempt + 1)));
                }
            }
            lock (CircuitLock)
            {
                _consecutiveFailures++;
                if (_consecutiveFailures >= 5)
                    _circuitOpenUntilUtc = DateTime.UtcNow.AddSeconds(60);
            }
            throw last ?? new RpcException(new Status(StatusCode.Unavailable, "RPC failed"));
        }

        public async Task<Pong> PingAsync()
        {
            return await _client.PingAsync(new Empty());
        }

        public async Task<ActionResponse> ShutdownAsync()
        {
            return await WithRetry(() => _client.ShutdownAsync(new Empty()).ResponseAsync);
        }

        public async Task<DashboardData> GetDashboardAsync()
        {
            return await _client.GetDashboardAsync(new Empty());
        }

        public async IAsyncEnumerable<StagingItem> GetStagingItemsAsync(string filterType, IEnumerable<string>? tags = null, string tagMode = "all", string sourceState = "", int offset = 0)
        {
            var request = new GetStagingRequest { Limit = 50, Offset = offset, FilterType = filterType ?? "", TagMode = tagMode ?? "all", SourceState = sourceState ?? "" };
            request.Tags.AddRange(tags ?? Enumerable.Empty<string>());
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

        public async Task<StagingReplacementCheck> CheckStagingReplacementAsync(int stagingId, string replacementPath)
        {
            return await _client.CheckStagingReplacementAsync(new StagingReplacementRequest
            {
                StagingId = stagingId, ReplacementPath = replacementPath ?? ""
            });
        }

        public async Task<ActionResponse> AttachStagingReplacementAsync(int stagingId, string replacementPath, bool confirmed)
        {
            return await _client.AttachStagingReplacementAsync(new AttachStagingReplacementRequest
            {
                StagingId = stagingId, ReplacementPath = replacementPath ?? "", Confirmed = confirmed
            });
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

        public async Task<ActionResponse> MergePersonsAsync(int sourceId, int targetId, string batchId = "")
        {
            var request = new MergeRequest { SourcePersonId = sourceId, TargetPersonId = targetId, BatchId = batchId ?? "" };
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

        public async IAsyncEnumerable<ProgressUpdate> IngestPhotosAsync(List<string> paths, bool forceReprocess = false)
        {
            var request = new IngestRequest { ForceReprocess = forceReprocess };
            foreach (var path in paths)
            {
                request.Paths.Add(path);
            }
            using var call = _client.IngestPhotos(request);
            while (await call.ResponseStream.MoveNext(default).ConfigureAwait(false))
            {
                yield return call.ResponseStream.Current;
            }
        }

        public async Task<ActionResponse> UndoBatchAsync(string batchId)
        {
            return await WithRetry(() => _client.UndoBatchAsync(new UndoBatchRequest { BatchId = batchId ?? "" }).ResponseAsync);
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

        public async Task<ActionResponse> AssignFacesAsync(IEnumerable<int> faceIds, int personId = 0, int subclusterId = 0, string requestId = "")
        {
            var request = new AssignFacesRequest { PersonId = personId, SubclusterId = subclusterId, RequestId = requestId ?? "" };
            request.FaceIds.AddRange(faceIds ?? Enumerable.Empty<int>());
            return await WithRetry(() => _client.AssignFacesAsync(request).ResponseAsync);
        }

        public async IAsyncEnumerable<ProgressUpdate> GetOperationProgressAsync(string jobId)
        {
            using var call = _client.GetOperationProgress(new OperationRequest { JobId = jobId ?? "" });
            while (await call.ResponseStream.MoveNext(default)) yield return call.ResponseStream.Current;
        }

        public async Task<CompositeActionPreview> PreviewCompositeActionAsync(string actionType, int sourcePersonId = 0, int targetPersonId = 0)
        {
            return await WithRetry(() => _client.PreviewCompositeActionAsync(new CompositeActionRequest
            {
                ActionType = actionType ?? "", SourcePersonId = sourcePersonId, TargetPersonId = targetPersonId
            }).ResponseAsync);
        }

        public async Task<ActionResponse> ApplyCompositeActionAsync(string actionType, int sourcePersonId = 0, int targetPersonId = 0, string requestId = "")
        {
            return await WithRetry(() => _client.ApplyCompositeActionAsync(new CompositeActionRequest
            {
                ActionType = actionType ?? "", SourcePersonId = sourcePersonId, TargetPersonId = targetPersonId, RequestId = requestId ?? ""
            }).ResponseAsync);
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
