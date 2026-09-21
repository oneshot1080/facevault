using System;
using System.Collections.Generic;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using Xunit;
using FluentAssertions;
using NSubstitute;
using FaceVault.Services;

namespace FaceVault.Tests.Services
{
    public sealed class HttpBackendClientTests
    {
        private sealed class TestHttpMessageHandler : HttpMessageHandler
        {
            private readonly Func<HttpRequestMessage, CancellationToken, Task<HttpResponseMessage>> _handler;
            public List<HttpRequestMessage> Requests { get; } = new();
            public int CallCount => Requests.Count;

            public TestHttpMessageHandler(Func<HttpRequestMessage, HttpResponseMessage> handler)
            {
                _handler = (req, _) => Task.FromResult(handler(req));
            }

            public TestHttpMessageHandler(Func<HttpRequestMessage, Task<HttpResponseMessage>> handler)
            {
                _handler = (req, _) => handler(req);
            }

            protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
            {
                if (request.Content != null)
                {
                    await request.Content.LoadIntoBufferAsync();
                }
                Requests.Add(request);
                return await _handler(request, cancellationToken);
            }
        }

        private static HttpResponseMessage JsonResponse<T>(T payload, HttpStatusCode statusCode = HttpStatusCode.OK)
        {
            var json = JsonSerializer.Serialize(payload, BackendSerialization.Options);
            return new HttpResponseMessage(statusCode)
            {
                Content = new StringContent(json, Encoding.UTF8, "application/json")
            };
        }

        private static HttpResponseMessage ErrorResponse(string code, string message, HttpStatusCode statusCode = HttpStatusCode.BadRequest)
        {
            var json = JsonSerializer.Serialize(new ApiErrorResponse(code, message), BackendSerialization.Options);
            return new HttpResponseMessage(statusCode)
            {
                Content = new StringContent(json, Encoding.UTF8, "application/json")
            };
        }

        [Fact]
        public async Task PingAsync_SendsGetToHealth_WithAuthHeader_AndParsesResponse()
        {
            var handler = new TestHttpMessageHandler(req =>
            {
                req.Method.Should().Be(HttpMethod.Get);
                req.RequestUri!.AbsolutePath.Should().Be("/health");
                req.Headers.GetValues("X-FaceVault-Token").Single().Should().Be("secret-token");
                return JsonResponse(new HealthResponse("ok", "2026-09-06T00:00:00Z"));
            });
            var client = new HttpClient(handler);
            var backend = new HttpBackendClient(client, new Uri("http://127.0.0.1:54321"), "secret-token");

            var result = await backend.PingAsync();

            result.Should().NotBeNull();
            result.Status.Should().Be("ok");
            result.Timestamp.Should().Be("2026-09-06T00:00:00Z");
            handler.CallCount.Should().Be(1);
        }

        [Fact]
        public async Task GetDashboardAsync_SendsGetToDashboard_AndParsesData()
        {
            var expected = new DashboardData(
                TotalPhotos: 120,
                ActivePersons: 8,
                StagingItemsCount: 3,
                CorruptPhotos: 1,
                DbSizeBytes: "2.4 MB",
                RecentLogsSummary: new[] { "Scanned 100 photos" },
                MovedToday: 5);

            var handler = new TestHttpMessageHandler(req =>
            {
                req.Method.Should().Be(HttpMethod.Get);
                req.RequestUri!.AbsolutePath.Should().Be("/dashboard");
                return JsonResponse(expected);
            });
            var client = new HttpClient(handler);
            var backend = new HttpBackendClient(client, new Uri("http://127.0.0.1:54321"), "secret-token");

            var result = await backend.GetDashboardAsync();

            result.Should().NotBeNull();
            result.TotalPhotos.Should().Be(120);
            result.ActivePersons.Should().Be(8);
            result.StagingItemsCount.Should().Be(3);
            result.CorruptPhotos.Should().Be(1);
            result.DbSizeBytes.Should().Be("2.4 MB");
            result.MovedToday.Should().Be(5);
        }

        [Fact]
        public async Task GetStagingItemsAsync_BuildsQueryParameters_AndParsesResponse()
        {
            var expected = new StagingListResponse(
                Items: new[]
                {
                    new StagingItemDto(1, "unmatched", "{}", "2026-09-04", 10, 20, "C:/preview.jpg", "pending", new[] { "front" }, "pending")
                },
                Limit: 25,
                Offset: 10,
                Total: 1);

            var handler = new TestHttpMessageHandler(req =>
            {
                req.Method.Should().Be(HttpMethod.Get);
                req.RequestUri!.AbsolutePath.Should().Be("/staging");
                var query = req.RequestUri.Query;
                query.Should().Contain("filterType=low_confidence");
                query.Should().Contain("tag=front");
                query.Should().Contain("tagMode=any");
                query.Should().Contain("sourceState=pending");
                query.Should().Contain("limit=25");
                query.Should().Contain("offset=10");
                return JsonResponse(expected);
            });
            var client = new HttpClient(handler);
            var backend = new HttpBackendClient(client, new Uri("http://127.0.0.1:54321"), "secret-token");

            var result = await backend.GetStagingItemsAsync(
                filterType: "low_confidence",
                tags: new[] { "front" },
                tagMode: "any",
                sourceState: "pending",
                limit: 25,
                offset: 10);

            result.Should().NotBeNull();
            result.Total.Should().Be(1);
            result.Items.Should().HaveCount(1);
            result.Items[0].Id.Should().Be(1);
        }

        [Fact]
        public async Task CreatePersonAsync_SendsPostWithCamelCaseJsonBody()
        {
            string? capturedBody = null;
            var handler = new TestHttpMessageHandler(async req =>
            {
                req.Method.Should().Be(HttpMethod.Post);
                req.RequestUri!.AbsolutePath.Should().Be("/persons");
                capturedBody = await req.Content!.ReadAsStringAsync();
                return JsonResponse(new ActionResult(true, "Person created"));
            });
            var client = new HttpClient(handler);
            var backend = new HttpBackendClient(client, new Uri("http://127.0.0.1:54321"), "secret-token");

            var result = await backend.CreatePersonAsync("Alice", "C:/samples/alice.jpg");

            result.Success.Should().BeTrue();
            result.Message.Should().Be("Person created");
            capturedBody.Should().NotBeNull();
            capturedBody.Should().Contain("\"name\":\"Alice\"");
            capturedBody.Should().Contain("\"samplePath\":\"C:/samples/alice.jpg\"");
        }

        [Fact]
        public async Task EnrollPersonAsync_WithoutPersonId_SendsPostToPersonsEnroll()
        {
            string? capturedBody = null;
            var handler = new TestHttpMessageHandler(async req =>
            {
                req.Method.Should().Be(HttpMethod.Post);
                req.RequestUri!.AbsolutePath.Should().Be("/persons/enroll");
                capturedBody = await req.Content!.ReadAsStringAsync();
                return JsonResponse(new ActionResult(true, "Person enrolled"));
            });
            var client = new HttpClient(handler);
            var backend = new HttpBackendClient(client, new Uri("http://127.0.0.1:54321"), "secret-token");

            var result = await backend.EnrollPersonAsync("Alice", new[] { "C:/samples/alice1.jpg", "C:/samples/alice2.jpg" }, new[] { 10, 20 });

            result.Success.Should().BeTrue();
            result.Message.Should().Be("Person enrolled");
            capturedBody.Should().NotBeNull();
            capturedBody.Should().Contain("\"name\":\"Alice\"");
            capturedBody.Should().Contain("\"samplePaths\":[\"C:/samples/alice1.jpg\",\"C:/samples/alice2.jpg\"]");
            capturedBody.Should().Contain("\"faceIds\":[10,20]");
        }

        [Fact]
        public async Task EnrollPersonAsync_WithPersonId_SendsPostToPersonsIdEnroll()
        {
            string? capturedBody = null;
            var handler = new TestHttpMessageHandler(async req =>
            {
                req.Method.Should().Be(HttpMethod.Post);
                req.RequestUri!.AbsolutePath.Should().Be("/persons/42/enroll");
                capturedBody = await req.Content!.ReadAsStringAsync();
                return JsonResponse(new ActionResult(true, "Enrolled into person"));
            });
            var client = new HttpClient(handler);
            var backend = new HttpBackendClient(client, new Uri("http://127.0.0.1:54321"), "secret-token");

            var result = await backend.EnrollPersonAsync(name: null, samplePaths: new[] { "C:/samples/alice3.jpg" }, faceIds: new[] { 30 }, personId: 42);

            result.Success.Should().BeTrue();
            result.Message.Should().Be("Enrolled into person");
            capturedBody.Should().NotBeNull();
            capturedBody.Should().NotContain("\"name\"");
            capturedBody.Should().Contain("\"samplePaths\":[\"C:/samples/alice3.jpg\"]");
            capturedBody.Should().Contain("\"faceIds\":[30]");
        }

        [Fact]
        public async Task UpdatePersonAsync_SendsPatchWithJsonBody_AndOmitsNullFields()
        {
            string? capturedBody = null;
            var handler = new TestHttpMessageHandler(async req =>
            {
                req.Method.Should().Be(HttpMethod.Patch);
                req.RequestUri!.AbsolutePath.Should().Be("/persons/42");
                capturedBody = await req.Content!.ReadAsStringAsync();
                return JsonResponse(new ActionResult(true, "Updated"));
            });
            var client = new HttpClient(handler);
            var backend = new HttpBackendClient(client, new Uri("http://127.0.0.1:54321"), "secret-token");

            var result = await backend.UpdatePersonAsync(42, new PersonPatchRequest(Name: "Bob"));

            result.Success.Should().BeTrue();
            capturedBody.Should().NotBeNull();
            capturedBody.Should().Contain("\"name\":\"Bob\"");
            capturedBody.Should().NotContain("customThreshold");
        }

        [Fact]
        public async Task DeletePersonAsync_SendsDeleteMethod()
        {
            var handler = new TestHttpMessageHandler(req =>
            {
                req.Method.Should().Be(HttpMethod.Delete);
                req.RequestUri!.AbsolutePath.Should().Be("/persons/15");
                return JsonResponse(new ActionResult(true, "Deleted"));
            });
            var client = new HttpClient(handler);
            var backend = new HttpBackendClient(client, new Uri("http://127.0.0.1:54321"), "secret-token");

            var result = await backend.DeletePersonAsync(15);

            result.Success.Should().BeTrue();
            handler.CallCount.Should().Be(1);
        }

        [Fact]
        public async Task MergePersonsAsync_SendsPostMethod()
        {
            string? capturedBody = null;
            var handler = new TestHttpMessageHandler(async req =>
            {
                req.Method.Should().Be(HttpMethod.Post);
                req.RequestUri!.AbsolutePath.Should().Be("/persons/merge");
                capturedBody = await req.Content!.ReadAsStringAsync();
                return JsonResponse(new ActionResult(true, "Merged"));
            });
            var client = new HttpClient(handler);
            var backend = new HttpBackendClient(client, new Uri("http://127.0.0.1:54321"), "secret-token");

            var result = await backend.MergePersonsAsync(10, 20, "batch-xyz");

            result.Success.Should().BeTrue();
            handler.CallCount.Should().Be(1);
            capturedBody.Should().Contain("\"sourcePersonId\":10");
            capturedBody.Should().Contain("\"targetPersonId\":20");
            capturedBody.Should().Contain("\"batchId\":\"batch-xyz\"");
        }

        [Fact]
        public async Task ErrorResponse_400WithApiErrorResponse_ThrowsBackendExceptionWithCodeAndMessage()
        {
            var handler = new TestHttpMessageHandler(_ =>
                ErrorResponse("invalid_argument", "Person name cannot be empty", HttpStatusCode.BadRequest));
            var client = new HttpClient(handler);
            var backend = new HttpBackendClient(client, new Uri("http://127.0.0.1:54321"), "secret-token");

            var act = async () => await backend.CreatePersonAsync("", "");

            var ex = await act.Should().ThrowAsync<BackendException>();
            ex.Which.Code.Should().Be("invalid_argument");
            ex.Which.Message.Should().Be("Person name cannot be empty");
        }

        [Fact]
        public async Task ErrorResponse_401Unauthorized_ThrowsBackendException()
        {
            var handler = new TestHttpMessageHandler(_ =>
                ErrorResponse("unauthorized", "Invalid or missing launch token", HttpStatusCode.Unauthorized));
            var client = new HttpClient(handler);
            var backend = new HttpBackendClient(client, new Uri("http://127.0.0.1:54321"), "bad-token");

            var act = async () => await backend.GetDashboardAsync();

            var ex = await act.Should().ThrowAsync<BackendException>();
            ex.Which.Code.Should().Be("unauthorized");
            ex.Which.Message.Should().Be("Invalid or missing launch token");
        }

        [Fact]
        public async Task MutatingRequest_OnHttpFailure_ThrowsImmediatelyWithoutRetrying()
        {
            var invocations = 0;
            var handler = new TestHttpMessageHandler(_ =>
            {
                invocations++;
                return ErrorResponse("server_error", "Internal database error", HttpStatusCode.InternalServerError);
            });
            var client = new HttpClient(handler);
            var backend = new HttpBackendClient(client, new Uri("http://127.0.0.1:54321"), "secret-token");

            var act = async () => await backend.CreatePersonAsync("Alice", "sample.jpg");

            await act.Should().ThrowAsync<BackendException>();
            invocations.Should().Be(1, "mutating requests must not be automatically retried");
        }

        [Fact]
        public async Task UserActionCommandBus_DispatchesStagingMutation()
        {
            var mockBackend = Substitute.For<IBackendClient>();
            var expected = new ActionResult(true, "accepted");
            mockBackend.ResolveStagingItemAsync(7, "accepted").Returns(Task.FromResult(expected));
            var bus = new UserActionCommandBus(mockBackend);

            var result = await bus.ExecuteAsync(new ResolveStagingCommand(7, "accepted"));

            result.Success.Should().BeTrue();
            await mockBackend.Received(1).ResolveStagingItemAsync(7, "accepted");
        }

        [Fact]
        public async Task StagingReplacementMethods_AreAvailableOnBackendContract()
        {
            var mockBackend = Substitute.For<IBackendClient>();
            var check = new StagingReplacementCheck(true, false, 0.2f, "Replacement valid");
            mockBackend.CheckStagingReplacementAsync(7, "C:/replacement.jpg").Returns(Task.FromResult(check));
            mockBackend.AttachStagingReplacementAsync(7, "C:/replacement.jpg", false)
                .Returns(Task.FromResult(new ActionResult(true)));

            var result = await mockBackend.CheckStagingReplacementAsync(7, "C:/replacement.jpg");
            var attached = await mockBackend.AttachStagingReplacementAsync(7, "C:/replacement.jpg", false);

            result.Accepted.Should().BeTrue();
            attached.Success.Should().BeTrue();
        }

        [Fact]
        public async Task ApproveMergeSuggestionAsync_SendsPostToStagingIdApprove()
        {
            var handler = new TestHttpMessageHandler(req =>
            {
                req.Method.Should().Be(HttpMethod.Post);
                req.RequestUri!.AbsolutePath.Should().Be("/staging/7/approve");
                return JsonResponse(new ActionResult(true, "Suggestion approved"));
            });
            var client = new HttpClient(handler);
            var backend = new HttpBackendClient(client, new Uri("http://127.0.0.1:54321"), "secret-token");

            var result = await backend.ApproveMergeSuggestionAsync(7);

            result.Success.Should().BeTrue();
            result.Message.Should().Be("Suggestion approved");
        }

        [Fact]
        public async Task DismissMergeSuggestionAsync_SendsPostToStagingIdDismiss()
        {
            var handler = new TestHttpMessageHandler(req =>
            {
                req.Method.Should().Be(HttpMethod.Post);
                req.RequestUri!.AbsolutePath.Should().Be("/staging/8/dismiss");
                return JsonResponse(new ActionResult(true, "Suggestion dismissed"));
            });
            var client = new HttpClient(handler);
            var backend = new HttpBackendClient(client, new Uri("http://127.0.0.1:54321"), "secret-token");

            var result = await backend.DismissMergeSuggestionAsync(8);

            result.Success.Should().BeTrue();
            result.Message.Should().Be("Suggestion dismissed");
        }

        [Fact]
        public async Task ApproveAllMergeSuggestionsAsync_SendsPostToStagingApproveAll()
        {
            var handler = new TestHttpMessageHandler(req =>
            {
                req.Method.Should().Be(HttpMethod.Post);
                req.RequestUri!.AbsolutePath.Should().Be("/staging/approve-all");
                return JsonResponse(new ActionResult(true, "All suggestions approved"));
            });
            var client = new HttpClient(handler);
            var backend = new HttpBackendClient(client, new Uri("http://127.0.0.1:54321"), "secret-token");

            var result = await backend.ApproveAllMergeSuggestionsAsync();

            result.Success.Should().BeTrue();
            result.Message.Should().Be("All suggestions approved");
        }

        [Fact]
        public async Task UserActionCommandBus_UsesMediatRHandlerForRename()
        {
            var mockBackend = Substitute.For<IBackendClient>();
            var expected = new ActionResult(true, "Renamed");
            mockBackend.RenamePersonAsync(3, "Alice").Returns(Task.FromResult(expected));
            var bus = UserActionCommandBus.Create(mockBackend);

            var result = await bus.SendAsync(new RenamePersonCommand(3, "Alice"));

            result.Success.Should().BeTrue();
            await mockBackend.Received(1).RenamePersonAsync(3, "Alice");
        }

        [Fact]
        public async Task UserActionCommandBus_DispatchesCompositePreviewAndApply()
        {
            var mockBackend = Substitute.For<IBackendClient>();
            var preview = new CompositeActionPreview(
                Allowed: true,
                PreviewJson: "[{\"target_id\":7}]",
                Message: "Ready to apply");
            mockBackend.PreviewCompositeActionAsync("merge_persons", 3, 4)
                .Returns(Task.FromResult(preview));
            mockBackend.ApplyCompositeActionAsync("merge_persons", 3, 4, "batch-1")
                .Returns(Task.FromResult(new ActionResult(true)));
            var bus = UserActionCommandBus.Create(mockBackend);

            var shown = await bus.SendAsync(new PreviewCompositeActionCommand("merge_persons", 3, 4));
            var applied = await bus.SendAsync(new ApplyCompositeActionCommand("merge_persons", 3, 4, "batch-1"));

            shown.Allowed.Should().BeTrue();
            applied.Success.Should().BeTrue();
            await mockBackend.Received(1).PreviewCompositeActionAsync("merge_persons", 3, 4);
            await mockBackend.Received(1).ApplyCompositeActionAsync("merge_persons", 3, 4, "batch-1");
        }

        [Fact]
        public void BackendRestartPolicy_AllowsOnlyTwoRestartsUntilHeartbeatSucceeds()
        {
            var policy = new BackendRestartPolicy();

            policy.TryAcquireRestart().Should().BeTrue();
            policy.TryAcquireRestart().Should().BeTrue();
            policy.TryAcquireRestart().Should().BeFalse();

            policy.RecordHeartbeatSuccess();
            policy.TryAcquireRestart().Should().BeTrue();
        }
    }
}
