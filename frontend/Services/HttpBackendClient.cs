using System;
using System.Collections.Generic;
using System.Linq;
using System.Net.Http;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;

namespace FaceVault.Services;

public class HttpBackendClient : IBackendClient
{
    private readonly HttpClient _client;
    private readonly Uri _baseUri;
    private readonly string _launchToken;

    public HttpBackendClient(HttpClient client, Uri baseUri, string launchToken)
    {
        _client = client ?? throw new ArgumentNullException(nameof(client));
        _baseUri = baseUri ?? throw new ArgumentNullException(nameof(baseUri));
        _launchToken = launchToken ?? string.Empty;
    }

    private Uri BuildUri(string relativePath, string? queryString = null)
    {
        var baseStr = _baseUri.AbsoluteUri.TrimEnd('/') + "/";
        var trimmedRelative = relativePath.TrimStart('/');
        var full = trimmedRelative + (string.IsNullOrEmpty(queryString) ? string.Empty : queryString);
        return new Uri(new Uri(baseStr), full);
    }

    private async Task<T> SendAsync<T>(
        HttpMethod method,
        string relativePath,
        object? body = null,
        string? queryString = null,
        CancellationToken cancellationToken = default)
    {
        var uri = BuildUri(relativePath, queryString);
        using var request = new HttpRequestMessage(method, uri);
        if (!string.IsNullOrEmpty(_launchToken))
        {
            request.Headers.TryAddWithoutValidation("X-FaceVault-Token", _launchToken);
        }
        if (body is not null)
        {
            var json = JsonSerializer.Serialize(body, BackendSerialization.Options);
            request.Content = new StringContent(json, Encoding.UTF8, "application/json");
        }

        using var response = await _client.SendAsync(request, cancellationToken).ConfigureAwait(false);
        if (!response.IsSuccessStatusCode)
        {
            var errorBody = await response.Content.ReadAsStringAsync(cancellationToken).ConfigureAwait(false);
            ApiErrorResponse? error = null;
            try
            {
                error = JsonSerializer.Deserialize<ApiErrorResponse>(errorBody, BackendSerialization.Options);
            }
            catch
            {
                // Fall back to HTTP status message if not a valid error response JSON.
            }
            throw new BackendException(
                error?.Code ?? "http_error",
                !string.IsNullOrWhiteSpace(error?.Message) ? error.Message : $"Request failed with status {(int)response.StatusCode}");
        }

        var responseJson = await response.Content.ReadAsStringAsync(cancellationToken).ConfigureAwait(false);
        return JsonSerializer.Deserialize<T>(responseJson, BackendSerialization.Options)
            ?? throw new BackendException("deserialization_error", "Failed to deserialize response.");
    }

    public Task<HealthResponse> PingAsync() =>
        SendAsync<HealthResponse>(HttpMethod.Get, "/health");

    public Task<ActionResult> ShutdownAsync() =>
        SendAsync<ActionResult>(HttpMethod.Post, "/backend/shutdown");

    public Task<DashboardData> GetDashboardAsync() =>
        SendAsync<DashboardData>(HttpMethod.Get, "/dashboard");

    public Task<ConfigResponse> GetConfigAsync() =>
        SendAsync<ConfigResponse>(HttpMethod.Get, "/config");

    public Task<ConfigResponse> UpdateConfigAsync(IReadOnlyDictionary<string, string> settings) =>
        SendAsync<ConfigResponse>(HttpMethod.Patch, "/config", new { settings });

    public Task<ConfigResponse> UpdateConfigAsync(Dictionary<string, string> settings) =>
        UpdateConfigAsync((IReadOnlyDictionary<string, string>)settings);

    public Task<FoldersResponse> GetFoldersAsync() =>
        SendAsync<FoldersResponse>(HttpMethod.Get, "/folders");

    public Task<ActionResult> UpdateFoldersAsync(IReadOnlyList<string> watchedFolders, IReadOnlyList<string> excludeFolders) =>
        SendAsync<ActionResult>(HttpMethod.Patch, "/folders", new FolderUpdateRequest(watchedFolders, excludeFolders));

    public Task<ActionResult> UpdateFoldersAsync(List<string> watchedFolders, List<string> excludeFolders) =>
        UpdateFoldersAsync((IReadOnlyList<string>)watchedFolders, (IReadOnlyList<string>)excludeFolders);

    public Task<PersonsList> GetPersonsAsync() =>
        SendAsync<PersonsList>(HttpMethod.Get, "/persons");

    public Task<ActionResult> CreatePersonAsync(string name, string samplePath) =>
        SendAsync<ActionResult>(HttpMethod.Post, "/persons", new PersonCreateRequest(name, samplePath));

    public Task<ActionResult> EnrollPersonAsync(
        string? name = null,
        IReadOnlyList<string>? samplePaths = null,
        IReadOnlyList<int>? faceIds = null,
        int? personId = null)
    {
        var isExistingPerson = personId.HasValue && personId.Value > 0;
        var path = isExistingPerson ? $"/persons/{personId!.Value}/enroll" : "/persons/enroll";
        var cleanName = isExistingPerson && string.IsNullOrWhiteSpace(name) ? null : name;
        var request = new PersonEnrollRequest(cleanName, samplePaths, faceIds);
        return SendAsync<ActionResult>(HttpMethod.Post, path, request);
    }

    public Task<ActionResult> UpdatePersonAsync(int personId, PersonPatchRequest request) =>
        SendAsync<ActionResult>(HttpMethod.Patch, $"/persons/{personId}", request);

    public Task<ActionResult> RenamePersonAsync(int id, string newName) =>
        UpdatePersonAsync(id, new PersonPatchRequest(Name: newName));

    public Task<ActionResult> UpdatePersonThresholdAsync(int personId, float threshold) =>
        UpdatePersonAsync(personId, new PersonPatchRequest(CustomThreshold: threshold));

    public Task<ActionResult> AddSampleAsync(int personId, string samplePath) =>
        SendAsync<ActionResult>(HttpMethod.Post, $"/persons/{personId}/samples", new PersonSampleRequest(samplePath));

    public Task<ActionResult> DeletePersonAsync(int personId) =>
        SendAsync<ActionResult>(HttpMethod.Delete, $"/persons/{personId}");

    public Task<ActionResult> MergePersonsAsync(int sourcePersonId, int targetPersonId, string batchId = "") =>
        SendAsync<ActionResult>(HttpMethod.Post, "/persons/merge", new PersonMergeRequest(sourcePersonId, targetPersonId, batchId));

    public Task<StagingListResponse> GetStagingItemsAsync(
        string filterType = "all",
        IReadOnlyList<string>? tags = null,
        string tagMode = "all",
        string sourceState = "",
        int limit = 50,
        int offset = 0)
    {
        var queryParams = new List<string>();
        if (!string.IsNullOrEmpty(filterType))
            queryParams.Add($"filterType={Uri.EscapeDataString(filterType)}");
        if (tags != null)
        {
            foreach (var tag in tags)
            {
                if (!string.IsNullOrWhiteSpace(tag))
                    queryParams.Add($"tag={Uri.EscapeDataString(tag)}");
            }
        }
        if (!string.IsNullOrEmpty(tagMode))
            queryParams.Add($"tagMode={Uri.EscapeDataString(tagMode)}");
        if (!string.IsNullOrEmpty(sourceState))
            queryParams.Add($"sourceState={Uri.EscapeDataString(sourceState)}");
        queryParams.Add($"limit={limit}");
        queryParams.Add($"offset={offset}");

        var queryString = "?" + string.Join("&", queryParams);
        return SendAsync<StagingListResponse>(HttpMethod.Get, "/staging", queryString: queryString);
    }

    public Task<StagingListResponse> GetStagingItemsAsync(
        string filterType,
        IEnumerable<string>? tags = null,
        string tagMode = "all",
        string sourceState = "",
        int offset = 0) =>
        GetStagingItemsAsync(filterType, tags?.ToList(), tagMode, sourceState, limit: 50, offset: offset);

    public Task<ActionResult> ResolveStagingItemsAsync(IReadOnlyList<int> stagingIds, string resolution) =>
        SendAsync<ActionResult>(HttpMethod.Post, "/staging/resolve", new StagingResolveRequest(stagingIds, resolution));

    public Task<ActionResult> ResolveStagingItemAsync(int stagingId, string resolution) =>
        ResolveStagingItemsAsync(new[] { stagingId }, resolution);

    public Task<ActionResult> ApproveMergeSuggestionAsync(int stagingId) =>
        SendAsync<ActionResult>(HttpMethod.Post, $"/staging/{stagingId}/approve");

    public Task<ActionResult> DismissMergeSuggestionAsync(int stagingId) =>
        SendAsync<ActionResult>(HttpMethod.Post, $"/staging/{stagingId}/dismiss");

    public Task<ActionResult> ApproveAllMergeSuggestionsAsync() =>
        SendAsync<ActionResult>(HttpMethod.Post, "/staging/approve-all");

    public Task<StagingReplacementCheck> CheckStagingReplacementAsync(int stagingId, string replacementPath) =>
        SendAsync<StagingReplacementCheck>(HttpMethod.Post, $"/staging/{stagingId}/replacement/check", new { replacementPath });

    public Task<ActionResult> AttachStagingReplacementAsync(int stagingId, string replacementPath, bool confirmed) =>
        SendAsync<ActionResult>(HttpMethod.Post, $"/staging/{stagingId}/replacement", new StagingReplacementAttachRequest(replacementPath, confirmed));

    public Task<AutoClassifyResult> AutoClassifyStagingAsync() =>
        SendAsync<AutoClassifyResult>(HttpMethod.Post, "/staging/auto-classify", new object());

    public Task<EventLogListResponse> GetEventLogAsync(string filterActor = "all", int limit = 100, int offset = 0)
    {
        var actor = string.IsNullOrWhiteSpace(filterActor) ? "all" : filterActor.ToLowerInvariant();
        var query = $"?filterActor={Uri.EscapeDataString(actor)}&limit={limit}&offset={offset}";
        return SendAsync<EventLogListResponse>(HttpMethod.Get, "/events", queryString: query);
    }

    public Task<EventLogListResponse> GetAuditLogsAsync(int limit = 100, int offset = 0) =>
        GetEventLogAsync("all", limit, offset);

    public Task<ActionResult> UndoAsync(int eventId) =>
        SendAsync<ActionResult>(HttpMethod.Post, $"/events/{eventId}/undo");

    public Task<ActionResult> UndoBatchAsync(string batchId) =>
        SendAsync<ActionResult>(HttpMethod.Post, "/events/undo-batch", new UndoBatchRequest(batchId));

    public Task<OperationDto> StartScanAsync(ScanStartRequest request) =>
        SendAsync<OperationDto>(HttpMethod.Post, "/operations/scan", request);

    public Task<OperationDto> StartRefinementAsync(RefinementStartRequest? request = null) =>
        SendAsync<OperationDto>(HttpMethod.Post, "/operations/refinement", request ?? new RefinementStartRequest());

    public Task<OperationDto> GetOperationAsync(string operationId) =>
        SendAsync<OperationDto>(HttpMethod.Get, $"/operations/{operationId}");

    public Task<ActionResult> CancelOperationAsync(string operationId) =>
        SendAsync<ActionResult>(HttpMethod.Post, $"/operations/{operationId}/cancel");

    public Task<ActionResult> AssignFacesAsync(FaceAssignmentRequest request) =>
        SendAsync<ActionResult>(HttpMethod.Post, "/operations/faces/assign", request);

    public Task<ActionResult> AssignFacesAsync(IEnumerable<int> faceIds, int personId = 0, int subclusterId = 0, string requestId = "") =>
        AssignFacesAsync(new FaceAssignmentRequest(faceIds.ToList(), personId, subclusterId, requestId));

    public Task<CompositeActionPreview> PreviewCompositeActionAsync(CompositeActionRequest request) =>
        SendAsync<CompositeActionPreview>(HttpMethod.Post, "/operations/composite/preview", request);

    public Task<CompositeActionPreview> PreviewCompositeActionAsync(string actionType, int sourcePersonId = 0, int targetPersonId = 0) =>
        PreviewCompositeActionAsync(new CompositeActionRequest(actionType, sourcePersonId, targetPersonId));

    public Task<ActionResult> ApplyCompositeActionAsync(CompositeActionRequest request) =>
        SendAsync<ActionResult>(HttpMethod.Post, "/operations/composite/apply", request);

    public Task<ActionResult> ApplyCompositeActionAsync(string actionType, int sourcePersonId = 0, int targetPersonId = 0, string requestId = "") =>
        ApplyCompositeActionAsync(new CompositeActionRequest(actionType, sourcePersonId, targetPersonId, RequestId: requestId));

    public Task<GpuBenchmarkResponse> RunGpuBenchmarkAsync() =>
        SendAsync<GpuBenchmarkResponse>(HttpMethod.Post, "/operations/gpu-benchmark");
}
