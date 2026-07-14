using System.Collections.Generic;
using System.Threading.Tasks;
using FaceVault.Proto;

namespace FaceVault.Services
{
    // A small command boundary keeps UI event handlers independent from RPC
    // request construction and gives every mutation one execution seam.
    public interface IUserActionCommand<TResult>
    {
        Task<TResult> ExecuteAsync(IGrpcService service);
    }

    public sealed class UserActionCommandBus
    {
        private readonly IGrpcService _service;

        public UserActionCommandBus(IGrpcService service) => _service = service;

        public Task<TResult> ExecuteAsync<TResult>(IUserActionCommand<TResult> command)
            => command.ExecuteAsync(_service);
    }

    public sealed record ResolveStagingCommand(int StagingId, string Resolution)
        : IUserActionCommand<ActionResponse>
    {
        public Task<ActionResponse> ExecuteAsync(IGrpcService service)
            => service.ResolveStagingItemAsync(StagingId, Resolution);
    }

    public sealed record RenamePersonCommand(int PersonId, string NewName)
        : IUserActionCommand<ActionResponse>
    {
        public Task<ActionResponse> ExecuteAsync(IGrpcService service)
            => service.RenamePersonAsync(PersonId, NewName);
    }

    public sealed record MergePersonsCommand(int SourceId, int TargetId, string BatchId)
        : IUserActionCommand<ActionResponse>
    {
        public Task<ActionResponse> ExecuteAsync(IGrpcService service)
            => service.MergePersonsAsync(SourceId, TargetId, BatchId);
    }

    public sealed record DeletePersonCommand(int PersonId)
        : IUserActionCommand<ActionResponse>
    {
        public Task<ActionResponse> ExecuteAsync(IGrpcService service)
            => service.DeletePersonAsync(PersonId);
    }

    public sealed record UpdateConfigCommand(Dictionary<string, string> Settings)
        : IUserActionCommand<ConfigResponse>
    {
        public Task<ConfigResponse> ExecuteAsync(IGrpcService service)
            => service.UpdateConfigAsync(Settings);
    }
}
