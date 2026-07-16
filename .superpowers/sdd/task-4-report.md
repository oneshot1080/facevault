# Task 4 report — typed staging gRPC

## Delivered

- Added typed staging response fields and deterministic, paged staging filters for tags and source state.
- Added replacement check/attach RPCs backed by `StagingMediaService`; successful attachment marks the case `replacement_pending` without resolving it.
- Routed staging resolution allocation through `StagingAllocationService`: group and bulk assignments use `allocate_group`, face/body evidence uses `allocate_photo`, and dismiss removes only the preview cache plus the case.
- Kept body-hint/low-quality resolution as `PhotoIdentityAssignment` evidence, without adding recognition membership.
- Regenerated Python and C# protobuf/gRPC bindings, and exposed frontend filter and replacement methods.

## TDD evidence

- RED (gpu_env): `test_get_staging_items_exposes_typed_fields_filters_tags_and_pages_deterministically` failed with `GetStagingRequest has no "tags" field`.
- GREEN (gpu_env): `backend/tests/test_grpc_staging.py` — `6 passed in 0.89s`.
- RED (frontend): new replacement contract test failed to compile because `StagingReplacementCheck` and the two `IGrpcService` methods did not exist.
- GREEN: `dotnet test frontend.tests\FaceVault.Tests.csproj --filter FullyQualifiedName~GrpcServiceTests -v minimal` — `8 passed`.

## Impact review

- Pre-edit GitNexus impact: backend `GetStagingItems` and `ResolveStagingItems` LOW (one direct servicer relation each); frontend `GetStagingItemsAsync` HIGH (four staging-page execution flows), so defaults/signature compatibility were preserved through optional parameters.
- Pre-commit `detect_changes` reports CRITICAL aggregate generated-binding impact. The changed source files are limited to the staging RPC implementation, proto/generated bindings, and focused tests; frontend test build artifacts were restored and excluded.

## Review follow-up

- `GetStagingItems` now computes its display payload once and uses the effective display preview, source state, and tags for both JSON and typed fields.
- `AttachStagingReplacement` rejects any resolved or dismissed case before consulting media replacement policy.
- RED: focused regressions failed with a stale typed preview and `Replacement was rejected` instead of the resolved-case guard.
- GREEN: `gpu_env` backend staging suite completed with `8 passed in 0.96s`; frontend `GrpcServiceTests` completed with `8 passed`.
