# Backend Single-Instance Design

## Goal

Prevent competing FaceVault backend processes from binding the loopback gRPC port and leaving the WinUI client without a usable Named Pipe.

## Design

The backend owns a Windows named mutex, `Local\\FaceVault.Backend`, from before `serve()` until teardown completes. A second `run-grpc` invocation detects the existing mutex, logs a structured message, and exits without binding port 50051.

The frontend treats the backend as shared: it pings the Named Pipe before spawning, serializes startup/restart attempts behind one asynchronous gate, and waits for Ping readiness after it spawns a child. If another frontend has acquired the backend mutex, the new frontend waits for that backend to become ready instead of creating another process.

Closing a frontend only requests shutdown for a backend child it owns. It gives the request a short grace period, then force-kills that owned process tree as a fallback. It must not kill a shared backend started by another frontend.

## Error handling and tests

Backend mutex acquisition/release and duplicate invocation are unit-tested without opening a real server. The frontend coordinator is isolated from WinUI and tested with injected ping/spawn delegates for existing-backend reuse, one spawn during concurrent requests, readiness waiting, and timeout. Existing gRPC and frontend suites remain the regression gate.
