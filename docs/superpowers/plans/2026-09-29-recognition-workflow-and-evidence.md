# Recognition Workflow and Evidence Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Giảm >=50% thao tác và >=30% thời gian chủ động ở cùng mức hoàn thành, giữ nguyên model và đo rõ lỗi/recall trước khi công bố cải thiện.

**Architecture:** Dùng policy thuần chung cho các luồng nhận diện; feedback và trusted samples lưu trong SQLite, review/job/event dùng cấu trúc hiện có. Xây phép đo trước, phát hành M0–M2 trước, album ảo và video ở các mốc riêng.

**Tech Stack:** Python 3.10–3.12, NumPy, SQLAlchemy/SQLite, InsightFace hiện có, WinUI/C#, HTTP local, pytest và xUnit hiện có.

**Spec:** `docs/superpowers/specs/2026-09-29-recognition-workflow-and-evidence-design.md` — thiết kế đề xuất, viết cùng yêu cầu lập kế hoạch; chưa phải phê duyệt thực thi.

## Global Constraints

- Giữ InsightFace `buffalo_l`, trọng số, YOLO hiện tại; không thêm model, ensemble, fine-tuning hoặc dịch vụ đám mây.
- Dùng Python/NumPy/SQLAlchemy/SQLite, WinUI và HTTP local hiện có; không thêm dependency cho chương trình này.
- Dữ liệu ảnh, embedding, nhãn chuẩn và telemetry nằm local, ngoài Git. Báo cáo chia sẻ chỉ chứa số liệu tổng hợp.
- Ưu tiên sửa luồng, chất lượng mẫu, phản hồi người dùng và giao diện; không viết lại ứng dụng.
- Tất cả đường dẫn dưới đây tương đối với `D:/python/facevault`; lệnh chạy từ root trừ khi ghi khác. Tài liệu này chưa tạo các file code được đề xuất.
- Trước sửa mỗi symbol, chạy GitNexus impact upstream và báo callers/process/risk; cảnh báo HIGH/CRITICAL. Chạy detect_changes trước mỗi commit; dùng default branch thực tế (`master` hiện tại) khi so sánh hồi quy, không giả định `main` tồn tại.
- Chạy regression mới để thấy FAIL trước sửa, rồi PASS sau sửa. Không dùng assertion phản chiếu implementation; test invariant/nghiệp vụ.
- Commit từng task sau kiểm tra: stage đúng file của task, không gom thay đổi người dùng. Không push/deploy trong kế hoạch này.

## Review Focus

1. Feedback cũ bị gán nhầm `manual`: chỉ backfill trusted khi có bằng chứng xác nhận — Task 4.
2. Hai người giống nhau, một ứng viên, ảnh trùng: không auto vì top-1 hoặc đếm bằng chứng lặp — Task 5.
3. Người dùng sửa khi job/preview cũ đang chạy, retry và undo sau sửa mới: không đè quyết định mới — Tasks 6–7.
4. DB WAL, nguồn thiếu, Unicode/long path, ảnh nhiều người: không mất file/quan hệ khi chuyển album — Tasks 1, 9.
5. Ít dữ liệu/zero errors/không đạt recall: không báo PASS, precision 100% hoặc effort 0 giả — Tasks 2, 11.

## Bản đồ phạm vi và phụ thuộc

`1 → 2 → 3 → baseline B0 → 4 → 5 → 6 → 7 → 8 → release M2`

`6 + 8 → 9 (album ảo)`; `5 + 7 → 10 (video)`; `11` là cổng kết luận cho từng release. Task 9 và 10 không cần chờ nhau, nhưng thực thi tuần tự để đo riêng hiệu quả.

| Mốc | Tasks | Bàn giao |
|---|---|---|
| M0 | 1–3 | Manifest chuẩn, replay và baseline UX có thể lặp lại |
| M1 | 4–6 | Dữ liệu tin cậy, policy nhất quán, sửa/undo an toàn |
| M2 | 7–8 | Duyệt nhóm và bổ sung mẫu có ích |
| M3 | 9 | Album ảo, export rõ ràng |
| M4 | 10 | Nhận diện video bằng nhiều quan sát |
| M5 | 11 | Báo cáo có CI và quyết định phát hành |

Ước lượng sơ bộ cho một người triển khai: M0 4–6 ngày, M1 5–8, M2 5–8, M3 4–6, M4 5–8, M5 2–4 ngày kỹ thuật; chưa gồm chờ gán nhãn/pilot. Chốt lại sau M0; không coi đây là hạn giao bảo đảm. Các lần refactor lớn ngoài phạm vi cần tách task.

## Task 1 — Corpus, snapshot và ground truth độc lập

**Files:** tạo `scripts/evaluate_workflow.py`, `backend/tests/test_workflow_evaluation.py`; sửa `.gitignore` cho `.facevault-eval/`; tài liệu schema tại spec mục 4.1. Đọc/reuse hash helper `backend/facevault/core/file_hash.py`, không chạy benchmark `--apply`.

**Interfaces:** `validate_manifest(rows: list[dict]) -> None`; `snapshot_database(source: Path, destination: Path) -> None`; CLI `prepare --db PATH --manifest PATH --output DIR`. Manifest theo spec, schema_version=1; cấm source=destination và output trùng thư viện media. SQLite source read-only + backup API, không gọi init_db trên nguồn.

- [ ] Viết test `test_manifest_rejects_cross_split_duplicates`, `test_snapshot_preserves_source_with_wal`, `test_multi_face_labels_and_missing_detection`; assertions: burst/duplicate ở hai split bị từ chối, snapshot đọc được transaction đã commit, hash DB/media nguồn không đổi, hai người trong một ảnh giữ hai observation.
- [ ] Chạy `& .\backend\scripts\run_tests_gpu.ps1 -q -k workflow_evaluation`; xác nhận FAIL vì API chưa có.
- [ ] Implement validation/snapshot và manifest loader tối thiểu; dữ liệu tổng hợp nhỏ nằm trong test, không commit ảnh thật.
- [ ] Chạy lại PASS; prepare hai lần cùng input cho cùng manifest hash, output mới độc lập.
- [ ] Chốt corpus local với người dùng: seed/DEV/TEST theo spec, số nhãn xác minh và unscorable ghi rõ; chưa có dữ liệu thì đánh dấu baseline NOT_RUN.
- [ ] Kiểm tra diff/detect_changes và commit `test: add isolated workflow evaluation corpus`.

## Task 2 — Replay và scorer không rò nhãn

**Files:** mở rộng `scripts/evaluate_workflow.py`, `backend/tests/test_workflow_evaluation.py`. Không sửa thuật toán production trong task này.

**Interfaces:** `score_run(truth: list[dict], predictions: list[dict], actions: list[dict]) -> dict`; `compare_runs(baseline: dict, candidate: dict, *, seed: int = 20260929, resamples: int = 2000) -> dict`; CLI `replay --manifest PATH --snapshot PATH --variant NAME --output DIR`, `compare --baseline DIR --candidate DIR --output DIR`. Adapter nhận observations không có `person_key`; scorer/oracle giữ truth riêng. Baseline chạy bằng entrypoints của checkout SHA B0, lưu output đóng băng để đối chiếu adapter.

- [ ] Test `test_metrics_do_not_reward_abstaining_or_deferring`: 10 truth, 8 predicted gồm 7 đúng/1 sai => precision=7/8, recall=7/10; 0 prediction => precision=None, recall=0; Effort@90=`not_reached`.
- [ ] Test `test_oracle_only_reveals_requested_labels`, `test_paired_blocks_and_zero_error_uncertainty`, `test_replay_matches_baseline_snapshot`; bootstrap resample cùng block, zero-error không được coi CI=[0,0] như bảo đảm, seed lặp lại khớp output (trừ timing).
- [ ] Chạy lệnh pytest Task 1 để thấy FAIL, implement scoring/replay/JSON+Markdown report, chạy lại PASS.
- [ ] Chạy B0 nguyên bản và B1 sau Task 4 trong hai DB clone; khóa model/config/hash, giữ import order giống nhau. Replay 20/50/100 quyết định, không gọi đó là click/time thật.
- [ ] Review report mẫu: mọi metric có numerator/denominator, N/A, số block, split, SHA; chưa chạy thực tế phải NOT_RUN.
- [ ] detect_changes và commit `test: add paired recognition workflow evaluation`.

## Task 3 — Đo thao tác baseline và thời gian người dùng

**Files:** tạo `frontend/Services/ReviewSessionTelemetry.cs`, `frontend.tests/Services/ReviewSessionTelemetryTests.cs`; sửa `frontend/Services/BackendContracts.cs`, `IBackendClient.cs`, `HttpBackendClient.cs`, `frontend/Views/StagingPage.xaml.cs`, `PersonsPage.xaml.cs`, `frontend.tests/FaceVault.Tests.csproj`; backend thêm handler ở `service/http_server.py`, `service/backend_api.py`, test `backend/tests/test_http_resources.py`.

**Interfaces:** `POST /evaluation/sessions/{sessionId}/events` body `{events:[...]}`, response `{accepted,duplicates}`; `GET /evaluation/sessions/{sessionId}` trả `{complete,missingSequences,eventCount}`. C# `RecordAction(string actionKind, string? itemId)`/`FlushAsync()`; server `record_evaluation_events(session_id: str, events: list[dict]) -> dict`, `get_evaluation_session(session_id: str) -> dict`. Scope chỉ local evaluation session được bật rõ; output JSONL ngoài repo.

- [ ] Test idle 45s chỉ tính 30s, background không tính active, wall time vẫn đầy đủ; batch 50 face = 1 semantic decision nhưng selection/click riêng; retry sequence không nhân action. Endpoint sai auth/oversize/invalid timestamps không ghi file tùy ý từ session ID.
- [ ] Chạy `dotnet test .\frontend.tests\FaceVault.Tests.csproj --filter FullyQualifiedName~ReviewSessionTelemetry` và backend `-k 'evaluation or http_resources'`, xác nhận FAIL.
- [ ] Implement theo schema/limits spec; UI flush không khóa thread, log business event bằng request_id. Thêm Compile Include cho helper vào csproj test theo pattern hiện có.
- [ ] Chạy PASS, build `dotnet build .\frontend\FaceVault.csproj`; thử crash/retry/keyboard bằng UI thật, missing events làm session incomplete.
- [ ] Thu baseline B0+telemetry trên corpus pilot trước thay UX. Kiểm tra instrumentation không thay output nhận diện; label variant này `B0-instrumented` và đo overhead.
- [ ] detect_changes và commit `feat: measure local review effort`.

## Task 4 — Sửa vòng tìm lại, lưu trusted/reject đúng nguồn

**Files:** sửa `backend/facevault/db/models.py`, `db/migrations/versioned.py`, `core/enrollment_service.py`, `core/exemplars.py`, `core/loader.py`, `core/retroactive_matcher.py`, `core/staging_merge_service.py`, `core/event_types.py`; tạo `core/identity_feedback.py`, `tests/test_identity_feedback.py`; mở rộng `tests/test_schema_migration.py`, `test_exemplars.py`, `test_retroactive_matcher.py`.

**Interfaces:** `IdentityFeedbackService.set_feedback(face_ids: list[int], person_id: int, label: str, source_event_id: int) -> int` trả revision mới, không commit ngoài UoW caller; `load_trusted_samples(session, model_version_id: int) -> dict[int, list[tuple[int, np.ndarray]]]`. Schema/semantics ở spec A. Giữ loader hiện có cho clustering unknown.

- [ ] Regression status: nhóm `unidentified` hợp lệ phải được tìm lại; inactive/dismissed không tự quay lại; các mẫu ở subcluster phụ cũng được xét.
- [ ] Regression trust: 3 anchor vẫn tồn tại sau 20 auto faces; auto không trở thành anchor; legacy manual mơ hồ không được nâng cấp; reject chỉ khóa đúng face/person, defer không khóa.
- [ ] Chạy backend `-k 'identity_feedback or schema_migration or exemplars or retroactive_matcher'` FAIL, rồi implement migration idempotent theo version kế tiếp thực tế (hiện tại 4, không ghi đè migration cũ).
- [ ] Chạy PASS và migration trên snapshot thư viện, giữ count/hash media; replay B1 riêng cho status fix trước khi thêm trust để cô lập hiệu quả.
- [ ] detect_changes và commit `feat: preserve confirmed identity evidence and feedback`.

## Task 5 — Chính sách chung và phân biệt đối thủ

**Files:** tạo `backend/facevault/core/recognition_policy.py`, `tests/test_recognition_policy.py`; sửa `core/assignment.py`, `core/retroactive_matcher.py`, `service/backend_api.py` (`auto_classify_staging`), `core/loader.py`; mở rộng `tests/test_assignment.py`, `test_backend_api.py`, `test_retroactive_matcher.py`, evaluator Task 2.

**Interfaces:** dataclasses `CandidateEvidence(person_id: int, samples: list[dict], rejected_face_ids: set[int])`, `PolicyConfig(accept_distance: float, review_distance: float, min_person_margin: float, min_support: int, policy_version: str)`; `decide_identity(face_id: int, embedding: np.ndarray, candidates: list[CandidateEvidence], config: PolicyConfig) -> RecognitionDecision`. `samples` mang face ID, vector, duplicate/event key, model version; result theo spec B. Policy không truy cập truth hoặc tự mutate.

- [ ] Test cùng input ba adapter cho cùng decision; hai subcluster cùng người không là runner-up; reject thắng score; zero/NaN/mixed model => review/unknown có reason; người lạ với chỉ một ứng viên không auto; ảnh trùng không tăng min_support.
- [ ] Chạy backend `-k 'recognition_policy or assignment or retroactive_matcher or backend_api'` FAIL; implement một policy và adapter, bỏ logic chấm điểm lặp đúng phạm vi.
- [ ] Giữ output contract cũ; thêm reason codes, không trình bày similarity như xác suất. Auto-classify không gọi resolve theo cách biến authority thành manual.
- [ ] Chạy PASS; hiệu chỉnh grid DEV spec B, lưu profile hash và replay ablation. Nếu profile không đạt chất lượng, giữ review-only và ghi FAIL/INCONCLUSIVE.
- [ ] detect_changes và commit `feat: share conservative identity decisions across workflows`.

## Task 6 — Transaction quyết định, provenance và undo

**Files:** dưới `backend/facevault`, sửa `core/staging_merge_service.py`, `core/identity_feedback.py`, `core/undo_service.py`, `core/event_types.py`, `db/models.py`, `db/migrations/versioned.py`, `service/backend_api.py`, `service/http_server.py`; dưới `backend/tests`, mở rộng `test_staging_merge_service.py`, `test_undo.py`, `test_http_operations.py`.

**Interfaces:** `apply_review_decision(staging_id: int, action: str, person_id: int | None, face_ids: list[int], anchor_face_ids: list[int], expected_revision: int, membership_digest: str, request_id: str) -> dict`; trả `{eventId,identityRevision,changedFaceIds,operationId}`. `POST /staging/{id}/decision` dùng body camelCase tương ứng. Actions `confirm`, `reject`, `partial`, `defer`; partial face_ids là tập dương được chọn, phần còn lại giữ review. `anchorFaceIds` là subset được xác nhận rõ; không mặc định mọi face thành anchor. Reuse route undo hiện có. Thêm unique nullable EventLog.request_id theo spec C, request hash/response lưu ở event gốc.

- [ ] Test stale membership/revision =>409 không mutation; request_id retry (cả hai request đồng thời) trả cùng event; cùng request_id khác payload=>409; anchorFaceIds ngoài tập chọn=>400; auto không ghi đè manual; undo phục hồi đủ relations và lần 2 không đổi.
- [ ] Test undo sau manual correction mới => conflict/giữ sửa mới, hủy job con chưa chạy; thu hồi auto descendants có source anchor đã bị thu hồi, giữ nhãn manual mới.
- [ ] Chạy backend `-k 'staging_merge or undo or http_operations'` FAIL; implement một transaction + before/after snapshots, request dedup trên business event, revision check trong transaction.
- [ ] Chạy PASS; thêm failure injection trước commit, bảo đảm không có mutation nửa chừng.
- [ ] detect_changes và commit `feat: make identity review reversible and retry safe`.

## Task 7 — Queue theo nhóm, ưu tiên và job tìm lại

**Files:** tạo `backend/facevault/core/review_queue.py`, `tests/test_review_queue.py`; sửa `core/refinement_scheduler_runner.py`, `core/retroactive_matcher.py`, `service/backend_api.py`, `service/http_server.py`; frontend sửa `Views/StagingPage.xaml`, `.xaml.cs`, `Services/BackendContracts.cs`, `IBackendClient.cs`, `HttpBackendClient.cs`; test `test_http_resources.py`, `test_refinement_scheduler_runner.py`, `frontend.tests/Services/HttpBackendClientTests.cs`.

**Interfaces:** `build_review_bundles(session, person_id: int | None, limit: int = 50) -> list[dict]`; `GET /staging/review-queue?personId=&cursor=&limit=50`, trả `{items,nextCursor,totalPending,totalDeferred}` với bundle schema spec C. Cursor ổn định trên queue revision; revision đổi trả refresh indication. `enqueue_identity_refresh(session, person_id: int, revision: int, cause_event_id: int) -> str` dùng BackgroundJob và runner hiện có.

- [ ] Test đại diện gồm outlier, thứ tự deterministic, nhóm trùng không hỏi lặp, reject/defer khác nhau, pagination không mất item; 1 feedback chỉ enqueue một job theo revision; restart tiếp tục job, stale job không overwrite.
- [ ] Chạy backend `-k 'review_queue or http_resources or refinement_scheduler_runner'` FAIL; implement grouping/ranking quy tắc spec C và dùng Task 6 khi apply. Không thêm learned ranker.
- [ ] UI hiển thị 3–5 mặt và số ảnh, xem tất cả/ngoại lệ, confirm/reject/partial/defer, keyboard, undo; thay approve-all bằng áp dụng tập chọn có preview. Hiển thị progress finding-more qua operations hiện có.
- [ ] Chạy backend PASS, `dotnet test .\frontend.tests\FaceVault.Tests.csproj`, WinUI build; kiểm tra UI với nhóm trộn hai người, hàng nghìn item, resize/keyboard, missing source.
- [ ] Replay Coverage@20/50/100 và đo action thật; report hàng đợi giảm nhưng recall không tăng phải ghi rõ, không tính thành improvement.
- [ ] detect_changes và commit `feat: review high value identity groups and refresh in background`.

## Task 8 — Gợi ý mẫu và người ưu tiên

**Files:** sửa `core/review_queue.py`, `core/identity_feedback.py`, `core/enrollment_service.py`, `service/backend_api.py`, `service/http_server.py`, `config.py`, `frontend/Views/PersonsPage.xaml`, `.xaml.cs`, `frontend/Services/BackendContracts.cs`, `IBackendClient.cs`, `HttpBackendClient.cs`; test `test_enrollment_service.py`, `test_review_queue.py`, `test_http_enrollment.py`, frontend HTTP client tests.

**Interfaces:** `suggest_anchor_faces(session, person_id: int, limit: int = 3) -> list[dict]`; `GET /persons/{id}/anchor-suggestions`, trả faceId/quality/pose/reason (không phần trăm xác suất); xác nhận qua enrollment hiện có, revoke qua `POST /persons/{id}/anchors/{faceId}/revoke` với revision/requestId. `review.priority_person_ids` lưu bằng config hiện có.

- [ ] Test không đề nghị duplicate/đã reject, mẫu khác góc thắng bản sao, pose thiếu vẫn hoạt động không đoán góc, reject không xuất hiện lại, revoke enqueue reevaluation đúng dependencies; ưu tiên không làm mất global counters.
- [ ] Chạy backend `-k 'enrollment or review_queue'` FAIL; implement lựa chọn dựa quality/pose hiện có và profile DEV, không yêu cầu đủ mọi góc mới dùng app.
- [ ] UI một đề nghị rõ mỗi lần, hiện nguồn trusted/auto, nút thu hồi mẫu; mọi thao tác tính vào session effort.
- [ ] Chạy PASS và frontend tests/build. Thu pilot M2, chạy Task 11 để quyết định phát hành đầu tiên trước M3/M4.
- [ ] detect_changes và commit `feat: suggest useful identity anchors and focus review`.

## Task 9 — Album ảo và export riêng

**Files:** dưới `backend/facevault`, sửa `core/staging_allocation_service.py`, `engine/organizer.py`, `config.py`, `service/backend_api.py`, `service/http_server.py`; frontend sửa `frontend/Views/PersonsPage.xaml`, `frontend/Views/PersonsPage.xaml.cs`, `frontend/Views/SettingsPage.xaml`, `frontend/Views/SettingsPage.xaml.cs`, `frontend/Services/BackendContracts.cs`, `frontend/Services/IBackendClient.cs`, `frontend/Services/HttpBackendClient.cs`; mở rộng `backend/tests/test_staging_allocation_service.py`, `backend/tests/test_library_workflow.py`, `backend/tests/test_organizer.py`, `backend/tests/test_config.py`, `frontend.tests/Services/HttpBackendClientTests.cs`.

**Interfaces:** config `library.organization_mode=managed|virtual`, migration old=>managed/new=>virtual; `GET /persons/{id}/photos?cursor=&limit=100` trả canonical media ID + source state + authority; `POST /persons/{id}/export` body `{destination,requestId}`, trả operationId qua job hiện có. `export_person_photos(person_id: int, destination: Path, request_id: str) -> dict` chỉ copy.

- [ ] Test virtual mọi đường scan/assign/merge/delete/undo không move/copy media; multi-person query trả cùng media ID đúng hai album; đổi mode không chuyển file; nguồn thiếu và Unicode/long path báo đúng; export collision không ghi đè.
- [ ] Chạy backend `-k 'staging_allocation or library_workflow or organizer or config'` FAIL, implement guard mode tại điểm phân bổ chung và export dùng journal hiện có. Không chỉ bỏ một call ở UI.
- [ ] Chạy PASS, frontend tests/build; snapshot migration và kiểm chứng hash/số lượng file trước/sau scan/sửa/undo. Export cancellation dọn phần tạm của chính operation, không đụng bản nguồn/bản xuất cũ.
- [ ] Pilot riêng M3: đo thời gian sửa/undo, I/O và dung lượng; kết quả model phải giữ nguyên với cùng feedback, nếu không phải điều tra trước phát hành.
- [ ] detect_changes và commit `feat: separate virtual person albums from file export`.

## Task 10 — Video nhiều quan sát, burst context có giới hạn

**Files:** sửa `engine/face_engine.py`, `core/ingestion_service.py`, `core/body_context.py`, `db/models.py`, `db/migrations/versioned.py`, `core/recognition_policy.py`; mở rộng `tests/test_face_engine_video.py`, `test_ingestion_service.py`, `test_body_context.py`, `test_recognition_policy.py`, evaluator.

**Interfaces:** bổ sung observation provenance `frame_ms`, `shot_id`, `track_id` nullable vào Face/schema; `FaceResult` bổ sung representatives có vector/bbox/time/quality/pose, giữ compatibility wrapper. `decide_track(observations: list[dict], candidates: list[CandidateEvidence], config: PolicyConfig) -> RecognitionDecision` dùng policy Task 5, tối đa 5 representative/track.

- [ ] Test scene cut/mất dấu mơ hồ tách track; hai người giao nhau không gộp chỉ theo bbox; một người nhiều góc dùng nhiều representative; lặp frame không nhân support; cùng khung có hai mặt khác nhau không auto gộp tùy tiện; thiếu EXIF fallback từng ảnh.
- [ ] Chạy backend `-k 'face_engine_video or ingestion_service or body_context or recognition_policy'` FAIL; implement association cục bộ bảo thủ bằng công cụ hiện có, ambiguity=>split/review; không thêm re-ID/tracker model.
- [ ] Không auto body chỉ vì quần áo/burst; body_context vẫn là hint. Lưu timestamp và lý do để người dùng kiểm tra/sửa track.
- [ ] Chạy PASS, benchmark video riêng end-to-end bằng cùng trọng số/provider: album recall, track purity, wrong identity, runtime/clip và effort/clip; giữ B0 sampling làm comparator.
- [ ] detect_changes và commit `feat: aggregate bounded video identity evidence`.

## Task 11 — Báo cáo bằng chứng và cổng phát hành

**Files:** hoàn thiện `scripts/evaluate_workflow.py`, `backend/tests/test_workflow_evaluation.py`; tạo mẫu báo cáo `docs/superpowers/acceptance/recognition-workflow-evidence-template.md` trong triển khai. Kết quả thật lưu ngoài Git hoặc bản tổng hợp được kiểm tra không chứa dữ liệu cá nhân.

**Interfaces:** CLI `report --runs DIR --output DIR`; `evaluate_gates(metrics: dict, baseline: dict) -> dict[str, dict]` trả từng gate `{status,reason,evidenceRefs}`. Status chỉ PASS/FAIL/INCONCLUSIVE; thiếu run => NOT_RUN ở run metadata và INCONCLUSIVE ở gate.

- [ ] Test mẫu số=0, baseline effort=0, thiếu session events, bootstrap suy biến, không đạt 90% recall, mismatch hash/model/split: không chia zero, không PASS giả. Point improvement nhưng CI cắt 1 phải inconclusive cho tuyên bố cải thiện.
- [ ] Chạy backend `-k workflow_evaluation` FAIL, implement gates đúng spec 4.4, chạy PASS.
- [ ] Chốt profile DEV/manifest và lịch pilot trước mở TEST; chạy baseline B0, B1 và ablations cùng seed/state. Với workflow interactive, oracle chỉ trả lời nội dung được hỏi; phân biệt mô phỏng thuận lợi với người dùng thật.
- [ ] Pilot thật theo block AB/BA, ghi cả setup/enrollment/correction/undo/time chờ; kiểm tra ngẫu nhiên kết quả đúng và mọi trường hợp disagreement, không chỉ các ảnh người dùng sửa.
- [ ] Report micro/macro và slices, numerator/denominator, số event/person/session, CI 95%, effort@90, Coverage budgets, latency và limitations. Nguồn thống kê theo spec; không dùng p>0,05 làm bằng chứng bằng nhau.
- [ ] Chạy regression backend `& .\backend\scripts\run_tests_gpu.ps1 -q -m 'not production'`, frontend tests và build. Production smoke có opt-in, model hiện có; báo rõ skipped nếu thiếu môi trường, không đánh đồng skip với pass.
- [ ] Chọn release theo gates: không đủ dữ liệu => pilot/review-only; chức năng lỗi => sửa và chạy lại DEV; đã mở TEST mà sửa profile=>holdout mới. Bật/tắt revision policy có audit, rollback không xóa dữ liệu.
- [ ] detect_changes và commit `test: document recognition workflow release evidence`.

## Self-review và trạng thái bàn giao

- Phạm vi user: không thêm model; đủ các tính năng feedback, mẫu, policy, duyệt nhóm, album và video, đo trước phát hành.
- Mọi mốc có file, interface, test hành vi, lệnh và điều kiện dừng. Model accuracy, policy quality, simulated decisions và UI effort không bị trộn.
- Baseline hiện chưa đo; mọi con số giảm công sức là mục tiêu. Corpus và người gán nhãn sẽ được chọn ở Task 1.
- Kế hoạch này chỉ tạo tài liệu. Chưa chạy benchmark thư viện thật, chưa migration, chưa thay model, chưa bật tính năng.
- Bước triển khai đầu tiên đề xuất: Tasks 1–3, hoàn thành baseline trước Tasks 4–8. Thực thi trực tiếp trong chat là đủ; không cần hệ thống nhiều agent cho các task phụ thuộc chặt này.
