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

        Task<PersonsList> GetPersonsAsync();
        Task<ActionResponse> RenamePersonAsync(int id, string newName);
        Task<ActionResponse> MergePersonsAsync(int sourceId, int targetId);
        IAsyncEnumerable<EventLogEntry> GetEventLogAsync(string filterActor);
        Task<ConfigResponse> GetConfigAsync();
        Task<ConfigResponse> UpdateConfigAsync(Dictionary<string, string> settings);
    }
}
