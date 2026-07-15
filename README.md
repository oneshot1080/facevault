# FaceVault

FaceVault is a Windows desktop application for locally organising photos and videos with face recognition. It combines a WinUI 3 frontend with a Python inference backend, keeping media files and recognition data on the local machine.

## Highlights

- Scan folders for supported images and videos.
- Detect faces and bodies, generate face embeddings, and group likely identities.
- Send uncertain matches to a Staging area for manual review.
- Maintain audit history, undo actions, person records, thresholds, and scan progress.
- Stream backend progress to the desktop UI over gRPC.

## Architecture

```text
WinUI 3 / .NET 8 frontend
        │ gRPC (loopback)
        ▼
Python backend
        ├─ SQLite metadata database
        ├─ face-recognition inference engine
        ├─ YOLO body detector
        └─ local filesystem organiser
```

The frontend sends commands and paths over gRPC; image/video bytes are not uploaded to a remote service. The backend reads and processes files locally.

## Prerequisites

- Windows 10 version 1809 or newer.
- .NET 8 SDK for building the frontend.
- Python 3.10+ with the backend's runtime dependencies installed.
- A compatible local inference environment for your selected GPU/CPU backend.

The repository intentionally does **not** contain runtime models, databases, scanned media, build output, logs, or local secrets. Obtain model files from their official upstream sources and keep them outside Git.

## Run locally

1. Create and activate your Python environment.
2. Install the backend dependencies required by the modules under `backend/facevault`.
3. Start the backend from `backend`:

   ```powershell
   python -m facevault.main run-grpc
   ```

4. Build and run the WinUI frontend:

   ```powershell
   dotnet build .\frontend\FaceVault.csproj
   ```

The frontend connects to `http://127.0.0.1:50051` by default. Set `FACEVAULT_GRPC_ENDPOINT` to override it; named-pipe endpoints are also supported by the client.

## Development

Run backend tests from the `backend` directory:

```powershell
python -m pytest tests -q
```

Run frontend tests from the repository root:

```powershell
dotnet test .\frontend.tests\FaceVault.Tests.csproj --no-restore
```

## Security and privacy

- Do not commit `.env` files, API tokens, certificates, private keys, local databases, or media.
- Do not commit downloaded model files or build artifacts.
- Review files before staging; the GitHub Actions public-repository guard rejects common local artifacts and token patterns.
- Face recognition can process biometric information. Obtain consent and comply with applicable privacy requirements before processing someone else's media.

## Repository hygiene

This public clone has had local runtime artifacts removed from Git history. The original development checkout is intentionally kept separate so local work, generated files, and private data are never pushed accidentally.

## License

No license has been selected yet. Add a license file before accepting external contributions or distributing the project.
