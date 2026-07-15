# Responsive Scan Progress Design

## Problem

After the persistent scan-session refactor, pressing Start Scan can make the WinUI application appear unresponsive. The current coordinator consumes the gRPC stream on the captured WinUI synchronization context and publishes every progress update. `ScanPage` then enqueues a full render for every notification, including rebuilding the bounded log text and assigning every progress control.

The previous page-local implementation limited log rendering to one update per 100 milliseconds. That render pacing was lost when stream ownership moved into `ScanSessionCoordinator`.

## Goal

Keep scan ownership and the latest snapshot application-scoped while ensuring progress processing cannot monopolize the WinUI thread or flood its dispatcher queue.

## Scope

- Confirm the freeze mechanism with deterministic burst-progress tests and lightweight diagnostic counters.
- Process the server-streaming response without retaining the WinUI synchronization context.
- Keep `ScanSessionCoordinator.Current` current for every received progress update.
- Notify presentation subscribers at most once every 100 milliseconds during non-terminal progress.
- Notify Completed, Completed with errors, Cancelled, and Error states immediately.
- Preserve navigation restoration, exactly-one active scan, idempotent cancellation, and exactly-once successful completion notification.

Recovery after frontend process termination, backend/protobuf changes, and changes to scan algorithms are outside this scope.

## Chosen Architecture

### Stream processing

`GrpcService.IngestPhotosAsync` will use context-free awaits while reading the gRPC response stream. `ScanSessionCoordinator` will also consume the async enumerable without capturing the caller's synchronization context. Starting a scan therefore returns control to WinUI without making UI responsiveness depend on the server's first response or a buffered burst of responses.

### Durable state versus presentation notification

The coordinator will separate two responsibilities:

- Every progress update atomically replaces `Current` so a page loaded at any time sees the latest counters, file, status, and log.
- Non-terminal `StateChanged` notifications are coalesced to a maximum rate of one notification per 100 milliseconds. A pending notification always renders the newest snapshot rather than the snapshot that originally scheduled it.

This preserves state accuracy without creating one dispatcher job per gRPC message.

### Terminal states

Terminal states bypass throttling. Before publishing a terminal state, the coordinator cancels or supersedes any pending non-terminal notification. Subscribers receive the terminal snapshot immediately and cannot later receive an older running snapshot from the pending timer.

Terminal states are:

- `Completed`
- `Completed with errors`
- `Cancelled`
- `Error`

### WinUI rendering

`ScanPage` renders immediately when `DispatcherQueue.HasThreadAccess` is true. Otherwise it calls `DispatcherQueue.TryEnqueue`. Loaded pages subscribe and immediately render `Session.Current`; unloaded pages only unsubscribe. Failed enqueue attempts do not change session ownership or state.

### Diagnostics

Tests will use an injected monotonic clock/delay boundary or an isolated notification-throttle component so timing is deterministic. Production diagnostics will remain lightweight: debug logging records received progress count, emitted presentation notification count, and terminal publication. No per-file production log spam will be added.

## Alternatives Rejected

### Throttle only in ScanPage

This reduces control assignments but still sends every coordinator event through the page and dispatcher boundary. It does not prevent dispatcher queue growth.

### Move only stream processing off the UI context

This prevents gRPC consumption from directly occupying WinUI, but every progress message can still enqueue a render. A sufficiently fast discovery burst can still make the app unresponsive.

## Error and Concurrency Rules

- A second `StartAsync` while a scan is active returns without opening another stream.
- Concurrent `CancelAsync` calls share one `StopScanAsync` operation.
- A failed StopScan RPC publishes `Status = "Error"` while the active stream remains authoritative.
- A delayed cancellation failure cannot overwrite a terminal stream snapshot.
- Subscriber callbacks run outside the coordinator state lock.
- Subscriber exceptions must not terminate stream consumption; each callback invocation is isolated from scan ownership.
- A late or reloaded page always renders `Current`, even if intermediate notifications were coalesced while it was absent.

## Verification Strategy

### Root-cause confirmation

A controlled fake gRPC stream emits 1,000 non-terminal updates without delay. The pre-fix behavior must demonstrate notification amplification: presentation notifications track progress messages rather than the 100-millisecond budget. This establishes the regression before changing production behavior.

### Automated acceptance

- A 1,000-update burst updates `Current` to processed item 1,000.
- Non-terminal presentation notifications remain within the deterministic 100-millisecond throttle budget.
- A terminal update is delivered immediately even when a non-terminal notification is pending.
- No stale running notification is delivered after a terminal notification.
- Concurrent cancellation calls invoke `StopScanAsync` exactly once.
- Reentrant `StartAsync` opens one stream.
- Loading a new page projection renders the newest snapshot.
- Existing frontend tests remain green.
- WinUI Release build succeeds with zero errors.

### Manual acceptance

Run a scan over a directory large enough to produce a discovery burst, then verify:

1. The window remains movable and navigation remains responsive immediately after Start.
2. Progress visibly advances at up to 10 frames per second.
3. Cancel responds while discovery or ingestion is active.
4. Navigating away and returning restores the newest scan state.
5. Completed, Cancelled, and Error states appear without a perceptible throttle delay.

## GitNexus Safety

Before editing any existing function, class, or method, run upstream impact analysis for the exact symbol. Stop and warn before proceeding on HIGH or CRITICAL findings. Before every commit, run staged `detect_changes`; before handoff, compare the complete change range and review all affected scan/navigation processes.
