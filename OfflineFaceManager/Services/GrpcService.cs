// OfflineFaceManager/Services/GrpcService.cs
using System;
using System.Threading.Tasks;
using System.Collections.Generic;
using Grpc.Net.Client;
using OfflineFaceManager.Proto;

namespace OfflineFaceManager.Services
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
    }
}
