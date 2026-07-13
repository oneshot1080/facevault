// OfflineFaceManager/Services/IGrpcService.cs
using System.Threading.Tasks;
using System.Collections.Generic;
using OfflineFaceManager.Proto;

namespace OfflineFaceManager.Services
{
    public interface IGrpcService
    {
        Task<Pong> PingAsync();
        Task<DashboardData> GetDashboardAsync();
        IAsyncEnumerable<StagingItem> GetStagingItemsAsync(string filterType);
        Task<ActionResponse> ResolveStagingItemAsync(int stagingId, string resolution);
    }
}
