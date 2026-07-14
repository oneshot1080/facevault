using System.Collections.Generic;
using System.Threading.Tasks;
using FaceVault.Proto;
using MediatR;
using Microsoft.Extensions.DependencyInjection;

namespace FaceVault.Services
{
    // A small command boundary keeps UI event handlers independent from RPC
    // request construction and gives every mutation one execution seam.
    public interface IUserActionCommand<TResult> : IRequest<TResult> { }

    public sealed class UserActionCommandBus
    {
        private readonly IMediator _mediator;

        public UserActionCommandBus(IGrpcService service)
            : this(CreateMediator(service)) { }

        private UserActionCommandBus(IMediator mediator) => _mediator = mediator;

        public static UserActionCommandBus Create(IGrpcService service) => new(service);

        public Task<TResult> SendAsync<TResult>(IRequest<TResult> command)
            => _mediator.Send(command);

        public Task<TResult> ExecuteAsync<TResult>(IUserActionCommand<TResult> command)
            => SendAsync(command);

        private static IMediator CreateMediator(IGrpcService service)
        {
            var services = new ServiceCollection();
            services.AddSingleton<IGrpcService>(service);
            services.AddMediatR(config =>
                config.RegisterServicesFromAssembly(typeof(UserActionCommandBus).Assembly));
            return services.BuildServiceProvider().GetRequiredService<IMediator>();
        }
    }

    public sealed record ResolveStagingCommand(int StagingId, string Resolution)
        : IUserActionCommand<ActionResponse>;

    public sealed class ResolveStagingCommandHandler : IRequestHandler<ResolveStagingCommand, ActionResponse>
    {
        private readonly IGrpcService _service;
        public ResolveStagingCommandHandler(IGrpcService service) => _service = service;
        public Task<ActionResponse> Handle(ResolveStagingCommand request, CancellationToken cancellationToken)
            => _service.ResolveStagingItemAsync(request.StagingId, request.Resolution);
    }

    public sealed record RenamePersonCommand(int PersonId, string NewName)
        : IUserActionCommand<ActionResponse>;

    public sealed class RenamePersonCommandHandler : IRequestHandler<RenamePersonCommand, ActionResponse>
    {
        private readonly IGrpcService _service;
        public RenamePersonCommandHandler(IGrpcService service) => _service = service;
        public Task<ActionResponse> Handle(RenamePersonCommand request, CancellationToken cancellationToken)
            => _service.RenamePersonAsync(request.PersonId, request.NewName);
    }

    public sealed record MergePersonsCommand(int SourceId, int TargetId, string BatchId)
        : IUserActionCommand<ActionResponse>;

    public sealed class MergePersonsCommandHandler : IRequestHandler<MergePersonsCommand, ActionResponse>
    {
        private readonly IGrpcService _service;
        public MergePersonsCommandHandler(IGrpcService service) => _service = service;
        public Task<ActionResponse> Handle(MergePersonsCommand request, CancellationToken cancellationToken)
            => _service.MergePersonsAsync(request.SourceId, request.TargetId, request.BatchId);
    }

    public sealed record DeletePersonCommand(int PersonId)
        : IUserActionCommand<ActionResponse>;

    public sealed class DeletePersonCommandHandler : IRequestHandler<DeletePersonCommand, ActionResponse>
    {
        private readonly IGrpcService _service;
        public DeletePersonCommandHandler(IGrpcService service) => _service = service;
        public Task<ActionResponse> Handle(DeletePersonCommand request, CancellationToken cancellationToken)
            => _service.DeletePersonAsync(request.PersonId);
    }

    public sealed record UpdateConfigCommand(Dictionary<string, string> Settings)
        : IUserActionCommand<ConfigResponse>;

    public sealed class UpdateConfigCommandHandler : IRequestHandler<UpdateConfigCommand, ConfigResponse>
    {
        private readonly IGrpcService _service;
        public UpdateConfigCommandHandler(IGrpcService service) => _service = service;
        public Task<ConfigResponse> Handle(UpdateConfigCommand request, CancellationToken cancellationToken)
            => _service.UpdateConfigAsync(request.Settings);
    }

    public sealed record PreviewCompositeActionCommand(
        string ActionType,
        int SourcePersonId,
        int TargetPersonId)
        : IUserActionCommand<CompositeActionPreview>;

    public sealed class PreviewCompositeActionCommandHandler
        : IRequestHandler<PreviewCompositeActionCommand, CompositeActionPreview>
    {
        private readonly IGrpcService _service;
        public PreviewCompositeActionCommandHandler(IGrpcService service) => _service = service;
        public Task<CompositeActionPreview> Handle(
            PreviewCompositeActionCommand request,
            CancellationToken cancellationToken)
            => _service.PreviewCompositeActionAsync(
                request.ActionType, request.SourcePersonId, request.TargetPersonId);
    }

    public sealed record ApplyCompositeActionCommand(
        string ActionType,
        int SourcePersonId,
        int TargetPersonId,
        string RequestId)
        : IUserActionCommand<ActionResponse>;

    public sealed class ApplyCompositeActionCommandHandler
        : IRequestHandler<ApplyCompositeActionCommand, ActionResponse>
    {
        private readonly IGrpcService _service;
        public ApplyCompositeActionCommandHandler(IGrpcService service) => _service = service;
        public Task<ActionResponse> Handle(
            ApplyCompositeActionCommand request,
            CancellationToken cancellationToken)
            => _service.ApplyCompositeActionAsync(
                request.ActionType,
                request.SourcePersonId,
                request.TargetPersonId,
                request.RequestId);
    }
}
