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
    }
}
