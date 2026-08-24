# FaceVault Codebase Remediation Design

## Goal

Bring the FaceVault desktop application to a release-ready state without
rewriting its working recognition pipeline. Complete the approved media-library
design, repair database/filesystem consistency defects, make the local gRPC
boundary private to the WinUI application, remove unsupported code paths, and
make every user-facing status truthful.

This design extends, rather than replaces, the approved
`2026-08-13-library-completion-design.md`. Its implementation must reuse the
existing library-completion plan where that plan already defines path policy,
physical locations, allocation, scan/rescan behavior, person-folder rename, and
placement reporting.

## Approved product decisions

- FaceVault is a single-user Windows desktop application.
- Only the bundled WinUI frontend calls the Python gRPC backend. Supporting
  third-party scripts or clients is not a requirement.
- One SHA-256 content hash represents one logical `Photo`.
- Media containing several confirmed people has one canonical file and one
  complete physical copy in every additional confirmed person's display-name
  folder.
- The broken Windows Service and automatic folder watcher are not required and
  will be removed instead of rewritten.
- Tests and migrations never operate on the real user library.

## Delivery structure

The remediation is split into independently reviewable plans. Each plan must
leave the repository in a testable state and may be rejected or rolled back
without requiring a later plan.

1. Baseline and path safety.
2. Physical-location persistence and filesystem atomicity.
3. Allocation, rescan, and recognition integrity.
4. RPC invariants and private desktop transport.
5. Truthful UI, reproducible tooling, and deletion of dead code.
6. Release acceptance.

The existing library-completion plan supplies the detailed work for path
policy, `PhotoLocation`, migration, allocation, Normal Scan, Force Rescan,
physical person-folder rename, and placement progress. New remediation plans
cover the defects that plan does not address.

## Baseline and path safety

Finish the currently staged path-policy work before any media migration. Wire
`validate_person_directory_name`, `managed_scan_exclusions`, and
`is_forbidden_path` into production callers rather than leaving them as
unit-tested helpers.

`DoNot_Scan` is a trust boundary, not a traversal preference. Every entry point
that can enumerate, hash, preview, recognize, move, copy, rename, or delete a
path validates the path before filesystem access. Normal Scan excludes every
managed output directory at all scan depths. Force Rescan may explicitly enter
person, `Unknown`, and `No_Face` directories, but rejects `DoNot_Scan` and its
descendants before enumeration or hashing.

The first gate is the current backend suite returning to zero failures. The
seven integration tests that currently observe `Person_<id>` destinations must
pass using validated display-name directories.

## Physical locations and filesystem atomicity

Use the approved `PhotoLocation` model to distinguish the canonical path from
person copies while preserving `Photo.file_path` as the temporary canonical
compatibility projection. The location migration is idempotent, coalesces
same-hash files into one logical media record, reports ambiguous legacy paths,
and never inventories `DoNot_Scan`.

All filesystem mutations use the existing durable journal. An operation
records its intended moves, copies, renames, removals, hashes, and compensation
steps before changing files. Required destinations are created and verified
before obsolete copies are removed. A database commit failure compensates all
filesystem changes; a filesystem failure leaves database state unchanged.

Undo and UndoBatch use the same journaled transaction boundary as allocation.
They must not move a file and then rely on a database rollback that cannot move
the file back. If both the source and destination exist during recovery, the
operation remains in the unresolved journal with a conflict disposition; it is
never silently discarded. No operation overwrites a different content hash or
deletes the last valid physical copy.

## Allocation and recognition integrity

`StagingAllocationService` is the only policy owner for converting confirmed
identities into desired physical locations. Organizer code executes an
explicit location plan but does not independently choose person, `Unknown`, or
`No_Face` destinations. Normal Scan, Force Rescan, Staging resolution, person
merge, person rename, and manual assignment all converge on this planner.

Manual identity decisions remain authoritative across rescans. Force Rescan
replaces only AI-derived recognition state, coalesces same-hash physical files
before inference, remaps unresolved Staging evidence where possible, and then
reconciles the complete desired location set.

Exemplar vectors and exemplar face IDs form one persisted value. The exemplar
update operation returns or records the selected `(face_id, vector)` pairs so a
rejected candidate adds neither value and a replacement changes the same
index in both collections. Centroid and distance statistics are computed from
exactly the persisted exemplar set. Focused tests cover rejection, arbitrary
index replacement, the eight-exemplar limit, automatic assignment, and manual
sample addition.

## RPC invariants and private desktop transport

Mutation invariants are enforced in backend handlers even when the current UI
already performs the same checks. Person merge rejects identical source and
target IDs, missing people, and inactive people before mutation. Folder
settings are validated first and committed in one transaction. Refinement uses
one process-wide single-flight guard so scheduled and manual runs cannot
overlap.

The frontend uses the existing Windows Named Pipe path by default. The Python
gRPC server binds an ephemeral loopback port only as the internal target of the
pipe proxy; it no longer exposes fixed port `50051` as the application
endpoint. On each backend launch, the frontend generates a cryptographically
random token, passes it to the child process through its environment, and adds
it to gRPC metadata. A server interceptor rejects every RPC without the token.
The token is not persisted or logged.

This token is a local process boundary, not a user-account system. The design
does not add login, roles, remote access, certificate management, or support
for external clients. The environment endpoint override is removed from the
normal application path.

The WinUI application owns one reusable `GrpcService` and one channel for its
lifetime. Heartbeat, startup readiness, scan coordination, pages, and shutdown
reuse that instance. The channel is disposed once during application shutdown.
If backend readiness fails, the application presents an actionable startup
error instead of opening a nonfunctional main window.

FaceVault permits one WinUI process per Windows user. A second activation uses
the native WinUI AppInstance redirection mechanism to activate the existing
process instead of starting another frontend that cannot possess the first
process's launch token. The existing backend mutex remains the final guard
against duplicate backend processes.

## Truthful UI and operational cleanup

Dashboard event filters count the events represented by their labels. GPU
status displays the backend and provider actually returned by the backend and
does not claim a fixed device or capacity. Hard-coded EER/FAR/FRR values are
removed from analytics; the UI either displays measured persisted values or
states that measurements are unavailable. The no-op 3D visualizer RPC and UI
entry are removed.

Delete `windows_service.py`, `watcher.py`, their CLI commands, and tests or
documentation that advertise them. Remove legacy `OperationHistory`, unused
`StagingFilterPolicy`, `BackendLifecyclePolicy`, `ScanPageDispatchPolicy`, and
`ScanSessionRegistration`. Inline their constants or one-line decisions at the
existing caller. Remove MediatR handlers that only delegate to `IGrpcService`;
pages call `IGrpcService` directly. Reuse that interface as the frontend test
seam and do not introduce a replacement service abstraction.

Declare the backend's runtime and development dependencies in the existing
`pyproject.toml`. Store the resolved Windows package set in
`backend/requirements.lock` using exact versions, and install it with standard
`pip`; do not add a second package manager. Backend startup resolves its
interpreter and source location from the packaged/development environment
rather than a hard-coded administrator path. CI runs the deterministic
CPU-safe test subset; the configured GPU environment remains the explicit full
local acceptance runner.

Generated protobuf sources have one owner. The frontend project either compiles
checked-in generated sources or generates them during build, but not both.
Release builds must not report duplicate protobuf compilation warnings.

## Error handling

- Validate names, paths, folder sets, RPC IDs, and authentication metadata at
  their trust boundaries before mutation.
- Record enough journal state to retry or compensate interrupted filesystem
  operations deterministically.
- Preserve the prior database and filesystem state on permission, decode,
  recognition, copy, move, rename, or commit failure.
- Keep unresolved recovery conflicts visible and actionable.
- Do not convert partial success into a successful terminal progress event.
- Do not expose secrets, user-library paths, or media content in routine logs.

## Verification strategy

Every implementation task follows the same gate:

1. Run GitNexus upstream impact for every production symbol to be edited and
   warn before HIGH or CRITICAL changes.
2. Add one focused failing test that demonstrates the contract or regression.
3. Make the minimum production change that passes the focused test.
4. Run the related backend or frontend suite.
5. Run `detect_changes()` and inspect affected execution flows before commit.
6. Commit only the task's files.

Required integration coverage includes:

- display-name folder allocation and multi-person full copies;
- no filesystem call beneath `DoNot_Scan`, including Force Rescan and migration;
- same-hash copies represented by one logical media record;
- allocation, rename, Undo, and UndoBatch compensation on commit failure;
- unresolved journal conflicts retained for recovery;
- exemplar face IDs matching persisted vectors after reject and replacement;
- merge and folder-setting validation before mutation;
- simultaneous manual and scheduled refinement requests producing one job;
- RPC rejection without the launch token and success through the Named Pipe;
- second frontend activation redirected to the token-owning WinUI process;
- one frontend channel reused by heartbeat, pages, and shutdown;
- actionable frontend behavior when backend startup fails;
- truthful dashboard, GPU, and analytics presentation;
- absence of removed service/watcher commands;
- idempotent schema and location migration.

The release gate requires:

- all backend tests pass except explicitly documented hardware-only skips;
- all frontend tests pass;
- Python module compilation succeeds;
- the WinUI `Release` `win-x64` build succeeds with zero errors and no duplicate
  protobuf warnings;
- `git diff --check` succeeds;
- GitNexus comparison against the remediation base contains only the expected
  database, migration, filesystem, recognition, RPC, frontend, tooling, test,
  and documentation flows;
- no automated command reads or mutates the real media library.

## Non-goals

- No cloud sync, multi-user access, remote API, or third-party gRPC clients.
- No rewrite of face detection, embedding models, or clustering algorithms.
- No replacement of gRPC with a custom RPC framework.
- No Windows Service or automatic filesystem watcher.
- No dry-run media organizer.
- No broad WinUI redesign.
- No new dependency injection or command-bus framework.
