using System.Collections.Generic;
using System.Threading;
using System.Threading.Tasks;
using MediatR;
using Microsoft.Extensions.DependencyInjection;

namespace FaceVault.Services
{
    public interface IUserActionCommand<TResult> : IRequest<TResult> { }

    public sealed class UserActionCommandBus
    {
        private readonly IMediator _mediator;

        public UserActionCommandBus(IBackendClient service)
            : this(CreateMediator(service)) { }

        private UserActionCommandBus(IMediator mediator) => _mediator = mediator;

        public static UserActionCommandBus Create(IBackendClient service) => new(service);

        public Task<TResult> SendAsync<TResult>(IRequest<TResult> command)
            => _mediator.Send(command);

        public Task<TResult> ExecuteAsync<TResult>(IUserActionCommand<TResult> command)
            => SendAsync(command);

        private static IMediator CreateMediator(IBackendClient service)
        {
            var services = new ServiceCollection();
            services.AddSingleton<IBackendClient>(service);
            services.AddMediatR(config =>
                config.RegisterServicesFromAssembly(typeof(UserActionCommandBus).Assembly));
            return services.BuildServiceProvider().GetRequiredService<IMediator>();
        }
    }

    public sealed record ResolveStagingCommand(int StagingId, string Resolution)
        : IUserActionCommand<ActionResult>;

    public sealed class ResolveStagingCommandHandler : IRequestHandler<ResolveStagingCommand, ActionResult>
    {
        private readonly IBackendClient _service;
        public ResolveStagingCommandHandler(IBackendClient service) => _service = service;
        public Task<ActionResult> Handle(ResolveStagingCommand request, CancellationToken cancellationToken)
            => _service.ResolveStagingItemAsync(request.StagingId, request.Resolution);
    }

    public sealed record ResolveStagingBatchCommand(IReadOnlyList<int> StagingIds, string Resolution)
        : IUserActionCommand<ActionResult>;

    public sealed class ResolveStagingBatchCommandHandler : IRequestHandler<ResolveStagingBatchCommand, ActionResult>
    {
        private readonly IBackendClient _service;
        public ResolveStagingBatchCommandHandler(IBackendClient service) => _service = service;
        public Task<ActionResult> Handle(ResolveStagingBatchCommand request, CancellationToken cancellationToken)
            => _service.ResolveStagingItemsAsync(request.StagingIds, request.Resolution);
    }

    public sealed record AutoClassifyStagingCommand()
        : IUserActionCommand<AutoClassifyResult>;

    public sealed class AutoClassifyStagingCommandHandler : IRequestHandler<AutoClassifyStagingCommand, AutoClassifyResult>
    {
        private readonly IBackendClient _service;
        public AutoClassifyStagingCommandHandler(IBackendClient service) => _service = service;
        public Task<AutoClassifyResult> Handle(AutoClassifyStagingCommand request, CancellationToken cancellationToken)
            => _service.AutoClassifyStagingAsync();
    }

    public sealed record RenamePersonCommand(int PersonId, string NewName)
        : IUserActionCommand<ActionResult>;

    public sealed class RenamePersonCommandHandler : IRequestHandler<RenamePersonCommand, ActionResult>
    {
        private readonly IBackendClient _service;
        public RenamePersonCommandHandler(IBackendClient service) => _service = service;
        public Task<ActionResult> Handle(RenamePersonCommand request, CancellationToken cancellationToken)
            => _service.RenamePersonAsync(request.PersonId, request.NewName);
    }

    public sealed record MergePersonsCommand(int SourceId, int TargetId, string BatchId)
        : IUserActionCommand<ActionResult>;

    public sealed class MergePersonsCommandHandler : IRequestHandler<MergePersonsCommand, ActionResult>
    {
        private readonly IBackendClient _service;
        public MergePersonsCommandHandler(IBackendClient service) => _service = service;
        public Task<ActionResult> Handle(MergePersonsCommand request, CancellationToken cancellationToken)
            => _service.MergePersonsAsync(request.SourceId, request.TargetId, request.BatchId);
    }

    public sealed record DeletePersonCommand(int PersonId)
        : IUserActionCommand<ActionResult>;

    public sealed class DeletePersonCommandHandler : IRequestHandler<DeletePersonCommand, ActionResult>
    {
        private readonly IBackendClient _service;
        public DeletePersonCommandHandler(IBackendClient service) => _service = service;
        public Task<ActionResult> Handle(DeletePersonCommand request, CancellationToken cancellationToken)
            => _service.DeletePersonAsync(request.PersonId);
    }

    public sealed record UpdateConfigCommand(Dictionary<string, string> Settings)
        : IUserActionCommand<ConfigResponse>;

    public sealed class UpdateConfigCommandHandler : IRequestHandler<UpdateConfigCommand, ConfigResponse>
    {
        private readonly IBackendClient _service;
        public UpdateConfigCommandHandler(IBackendClient service) => _service = service;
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
        private readonly IBackendClient _service;
        public PreviewCompositeActionCommandHandler(IBackendClient service) => _service = service;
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
        : IUserActionCommand<ActionResult>;

    public sealed class ApplyCompositeActionCommandHandler
        : IRequestHandler<ApplyCompositeActionCommand, ActionResult>
    {
        private readonly IBackendClient _service;
        public ApplyCompositeActionCommandHandler(IBackendClient service) => _service = service;
        public Task<ActionResult> Handle(
            ApplyCompositeActionCommand request,
            CancellationToken cancellationToken)
            => _service.ApplyCompositeActionAsync(
                request.ActionType,
                request.SourcePersonId,
                request.TargetPersonId,
                request.RequestId);
    }
}
