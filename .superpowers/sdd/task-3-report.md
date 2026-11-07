# Task 3 report: application scan session registration

## Changes

- Added UI-neutral `ScanSessionRegistration.Create(IGrpcService, Action)` factory.
- Added `App.ScanSession` application-scoped coordinator property.
- Initialized the coordinator once after backend readiness in `App.OnLaunched`, using `GrpcService` and `AppDataChangeNotifier.PublishScanCompleted`.
- Linked the factory into `frontend.tests` and added the registration policy test.

## Verification

- TDD RED: registration test initially failed with missing `ScanSessionRegistration.cs`.
- TDD GREEN: `dotnet test frontend.tests/FaceVault.Tests.csproj --filter "ScanSessionRegistrationTests|ScanSessionCoordinatorTests" --no-restore` — 14 passed, 0 failed.
- GitNexus impact (upstream): `App`, `OnLaunched`, and `PublishScanCompleted` were LOW risk; `PublishScanCompleted` had two direct callers.
- GitNexus `detect_changes` (staged): 3 changed symbols, 0 affected processes, low risk.

## Commit plan

`feat: register application scan session`

## Concerns

No blocking concerns. Existing compiler warnings in unrelated test sources remain unchanged.
