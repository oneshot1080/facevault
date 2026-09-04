# FaceVault Local HTTP Transport Design

## Goal

Replace FaceVault's gRPC, protobuf, and Named Pipe transport completely with
an authenticated local HTTP/JSON API. Preserve the existing desktop-only
product boundary and business behavior while removing generated contracts,
streaming RPC plumbing, and the fixed gRPC endpoint.

This design supersedes the transport portions of:

- `2026-08-13-library-completion.md` Tasks 5, 6, 7, and 8 where they name
  gRPC/protobuf transport;
- `2026-08-24-private-desktop-transport.md`; and
- `2026-08-24-truthful-ui-cleanup.md` where it names `IGrpcService`,
  `GrpcService`, protobuf, or gRPC-specific tests.

The approved library behavior, filesystem journal, allocation policy, UI
behavior, and single-user product scope remain unchanged.

## Product boundary

- FaceVault remains a single-user Windows desktop application.
- Only the bundled WinUI application calls the backend.
- The backend binds only to `127.0.0.1` on an ephemeral port.
- The frontend creates a cryptographically random 32-byte launch token,
  passes it and its parent PID to the backend, and sends the token as
  `X-FaceVault-Token` on every request.
- The backend rejects a missing or invalid token with HTTP `401`, never logs
  or persists the token, and exits when its parent process no longer exists.
- There is no CORS-enabled public API, remote access, user accounts, roles,
  third-party client support, TLS, or HTTP compatibility mode.

## Backend transport

The Python backend exposes a local HTTP server with JSON request and response
bodies. It reports readiness to stdout as structured JSON containing the
ephemeral loopback port. The frontend treats malformed readiness output,
timeout, and an early backend exit as actionable startup failures.

The HTTP layer is a thin adapter over existing business behavior. Transport
handlers validate JSON and authentication at the boundary, call the existing
application/database/filesystem services, and serialize only public results.
Business policy must not be copied into HTTP handlers.

Routes are grouped by resource:

- `GET /health`
- `GET /dashboard`
- `GET`, `POST`, `PATCH`, and `DELETE /persons...`
- `GET`, `POST`, and `PATCH /staging...`
- `GET` and `PATCH /config`
- `GET` and `PATCH /folders`
- `GET /events`
- `POST /operations/scan`, `POST /operations/refinement`, and other
  long-running actions
- `GET /operations/{operationId}` and `POST /operations/{operationId}/cancel`

Exact request and response DTOs preserve the current frontend-visible fields
and validation outcomes, but are JSON contracts rather than protobuf
messages. List endpoints use explicit pagination parameters. Mutations return
the current action-result shape as JSON.

## Operations and progress

Scan, force rescan, refinement, and any existing long-running operation start
with one HTTP request that returns an `operationId`. The frontend polls
`GET /operations/{operationId}` every 500–1000 ms until a terminal state.

An operation status includes the existing truthful counters, current message,
terminal state, and a safe error message. A partial filesystem/database result
is never reported as successful. Cancellation uses the existing cancellation
semantics through the HTTP operation endpoint.

The server does not add SSE, WebSockets, a message broker, or a second job
system. Existing scan/refinement state remains the source of truth.

## Frontend client

Replace `IGrpcService` with `IBackendClient` using the graph-aware rename
workflow. Replace `GrpcService` with `HttpBackendClient` backed by one
application-owned `HttpClient` for the process lifetime.

`App` creates the launch token and the single backend client before starting
or probing the backend. Startup, heartbeat, pages, scan coordination, and
shutdown reuse it. The client adds the token header, maps non-success HTTP
responses to the existing actionable UI errors, and is disposed once during
application shutdown.

Existing UI methods stay at the business-operation level. Page code must not
construct URLs, serialize DTOs, or contain token logic. Paged endpoint results
may be exposed through the existing asynchronous page-facing methods where it
avoids unrelated UI churn.

## Removal

After the HTTP client and backend routes are proven, delete:

- `photomgmt.proto`, generated Python/C# protobuf sources, and protobuf build
  entries;
- `grpc_server.py`, `named_pipe_proxy.py`, gRPC launch paths, generated
  transport tests, and gRPC-only test fixtures;
- gRPC/protobuf package references; and
- obsolete `GrpcService`/`IGrpcService` names.

Move business logic out of the current gRPC servicer only as needed to make it
transport-neutral. Do not retain a gRPC compatibility adapter or two live
protocols.

## Error handling and logging

JSON errors use `{ "code": string, "message": string }`. They do not expose
the launch token, user-library paths, or media content. The backend validates
authentication, IDs, JSON types, folder sets, names, and paths before invoking
mutations. Existing filesystem journal behavior remains the authority for
atomicity, compensation, and unresolved recovery conflicts.

## Verification

Required coverage includes:

- local HTTP request without a token is rejected and a valid token succeeds;
- ephemeral-port readiness and parent-process shutdown behavior;
- all migrated resource operations preserve current business outcomes;
- scan/refinement operation creation, polling, cancellation, terminal errors,
  and truthful placement counters;
- frontend startup failure, heartbeat, and shutdown through one
  `HttpBackendClient`;
- absence of gRPC/protobuf/Named Pipe imports, generated sources, launch
  commands, and package references;
- full backend tests, frontend tests, Python compilation, and WinUI Release
  `win-x64` build; and
- no automated test accesses the real media library.

## Non-goals

- No public HTTP API, browser UI, remote/mobile client, cloud sync, or
  third-party script support.
- No HTTPS, account system, CORS policy, token persistence, or multi-user
  authorization.
- No SSE, WebSocket, broker, or replacement job framework.
- No rewrite of face recognition, allocation, rescan, filesystem journal, or
  broad WinUI layout.
