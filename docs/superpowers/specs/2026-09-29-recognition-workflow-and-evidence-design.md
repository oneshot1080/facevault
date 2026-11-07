# FaceVault: giảm công sức duyệt và chứng minh bằng số liệu

Ngày: 2026-09-29. Trạng thái: đề xuất thiết kế và tiêu chí nghiệm thu; chưa triển khai, chưa có kết quả thực nghiệm.

## 1. Mục tiêu và giới hạn

Người dùng ưu tiên giảm việc xác nhận/chỉnh sửa và yêu cầu giữ nguyên model. Thành công là hoàn thành cùng công việc phân loại với ít công sức hơn, không đạt được bằng cách bỏ qua ảnh khó, người chưa biết hoặc tăng gán nhầm.

- Giữ InsightFace `buffalo_l`, trọng số, YOLO hiện tại; không thêm model, ensemble, fine-tuning hoặc dịch vụ đám mây.
- Dùng Python/NumPy/SQLAlchemy/SQLite, WinUI và HTTP local hiện có; không thêm dependency cho chương trình này.
- Dữ liệu ảnh, embedding, nhãn chuẩn và telemetry nằm local, ngoài Git. Báo cáo chia sẻ chỉ chứa số liệu tổng hợp.
- Ưu tiên sửa luồng, chất lượng mẫu, phản hồi người dùng và giao diện; không viết lại ứng dụng.
- Mục tiêu sản phẩm đề xuất: giảm ít nhất 50% thao tác và 30% thời gian chủ động ở cùng mức hoàn thành. Đây là mục tiêu kiểm chứng, không phải kết quả hay lời hứa.

## 2. Cơ sở trong repo

Baseline ứng viên: commit `9c9aa4cbda60cf07f5173d2372a877361a24e9c7`, nhánh `master`. Khi bắt đầu triển khai phải chốt lại SHA và hash dữ liệu/model/config. GitNexus hiện khớp commit này.

| Thành phần | Hiện trạng đã đọc | Hướng sử dụng |
|---|---|---|
| `core/assignment.py` | Tự gán và cập nhật exemplars; nhóm mới có status `unidentified` | Tách quyết định với thay đổi dữ liệu; mẫu tự gán không tự trở thành mẫu tin cậy |
| `core/retroactive_matcher.py` | Xét nhóm không có người nhưng status `active`; chỉ lấy primary subcluster của người | Chuẩn hóa nhóm đủ điều kiện; xét tất cả mẫu tin cậy của người |
| `core/staging_merge_service.py` | Approve/dismiss, có batch | Phân biệt để sau và phản hồi phủ định, kiểm tra lại trước khi áp dụng |
| `core/exemplars.py` | Chỉ bảo vệ slot đầu khi loại mẫu | Bảo vệ mọi mẫu người dùng xác nhận; chọn tập mẫu làm việc riêng |
| `core/undo_service.py` | Phục hồi một số snapshot; chưa đủ mọi quan hệ của quyết định nhóm | Mở rộng snapshot/kiểm tra xung đột cho transaction danh tính |
| `PhotoIdentityAssignment`, `EventLog`, `BackgroundJob` | Đã có authority, log, job | Tái sử dụng, không thêm hệ thống event bus hoặc hàng đợi bên ngoài |
| `scripts/benchmark_system.py` | Đo inference/video/quality; có chế độ apply | Dùng tham khảo tốc độ; không chạy apply trên thư viện thật khi đánh giá |
| `scripts/analyze_thresholds.py` | Nhãn lấy từ membership hiện có | Chỉ chẩn đoán; không coi membership máy tạo là ground truth |
| `test_production_model_e2e.py` | Kiểm tra tích hợp bằng biến thể ảnh astronaut | Giữ làm smoke test; không chứng minh độ chính xác thư viện |

Các dấu hiệu trong code cần regression test trước khi gọi là nguyên nhân thực tế. Không suy ra mức cải thiện từ phân tích tĩnh.

## 3. Thiết kế hành vi

### A. Mẫu đáng tin và phản hồi có trí nhớ

Thêm `IdentityFeedback` trong schema hiện có: `feedback_id`, `face_id`, `person_id`, `label` (`anchor` hoặc `reject`), `source_event_id`, `active`, `created_at`; unique `(face_id, person_id)`. Phản hồi mới cập nhật bản ghi, EventLog lưu before/after. `Person.identity_revision` tăng khi mẫu, phản hồi hoặc membership đã xác nhận thay đổi.

- `anchor`: chỉ do người dùng xác nhận rõ ảnh đại diện; không suy ra từ việc batch-approve toàn nhóm hay `authority=manual` cũ.
- `reject`: chỉ có nghĩa “khuôn mặt này không phải người này”; không có nghĩa không phải bất kỳ ai khác.
- “Để sau” không tạo reject và không xóa khỏi mẫu số đánh giá.
- Từ chối cả nhóm chốt danh sách face ID hiện tại; không cấm vĩnh viễn mọi thành viên tương lai của một subcluster có thể đổi nội dung.
- Gán đúng sang B không tự sinh reject với mọi người khác. Sửa anchor sai phải thu hồi mẫu cũ và tìm lại những quyết định tự động phụ thuộc vào nó.
- Migration chỉ công nhận anchor khi có bằng chứng enrollment/manual cụ thể. Trạng thái cũ không rõ giữ `legacy`, không biến tất cả thành trusted. Báo cáo ảnh hưởng cold start trước khi bật cơ chế mới.
- Giữ toàn bộ anchor được xác nhận trong DB; tập so sánh làm việc tối đa 16 mẫu/người, chọn rõ và đa dạng góc trước, loại ảnh trùng. Không xóa nguồn xác nhận khi bỏ mẫu khỏi tập làm việc.
- Nhóm ảnh chưa biết vẫn dùng exemplars để gom nhóm; không được dùng làm mẫu danh tính đã biết.

### B. Một chính sách quyết định danh tính

Tạo `core/recognition_policy.py`: tính toán thuần, không DB, file hoặc log. Các adapter của scan ảnh/video, retroactive, auto-classify gọi chung; giữ DTO/route cũ tương thích.

`RecognitionDecision` có `state` (`auto`, `review`, `unknown`), `person_id`, `candidate_person_ids`, `best_distance`, `runner_up_distance`, `support_face_ids`, `reason_codes`, `policy_version`. Điểm cạnh tranh tính theo hai PERSON khác nhau, không theo hai subcluster cùng người.

- Lọc model version/dimension, vector không hữu hạn/zero, feedback bị cấm trước khi chấm điểm.
- Xét mẫu tin cậy của mọi subcluster thuộc người; dùng khoảng cách tuyệt đối, khoảng cách với đối thủ và số mẫu độc lập hỗ trợ.
- Hai ảnh gần như trùng hoặc khung cùng burst không được tính như hai bằng chứng độc lập.
- Trường hợp chỉ có một ứng viên vẫn có thể là người lạ; thiếu đối thủ không đồng nghĩa chắc chắn. Bản đầu trả review trừ khi profile riêng cho trường hợp này đã được hiệu chỉnh và vượt gate.
- Profile hiệu chỉnh trên DEV: ngưỡng khoảng cách 0.20–0.45 bước 0.01, khoảng cách hơn đối thủ 0.00–0.12 bước 0.02, số mẫu hỗ trợ 1 hoặc 2. Chọn cấu hình đạt gate lỗi trước rồi tối đa recall/giảm công sức; nếu không đạt thì giữ review. Không dùng TEST để chọn.
- `custom_threshold` cũ chỉ được làm chặt hơn mức auto an toàn; nếu người dùng muốn mở rộng tìm kiếm thì mở rộng tập review, không bỏ qua reject/margin.
- `unknown` là kết quả hợp lệ. Không tự gán cả nhóm từ một centroid; từng thành viên phải đủ điều kiện, còn ngoại lệ giữ review.
- Kết quả máy không được ghi `authority=manual`, kể cả khi dùng lại helper của luồng resolve.

### C. Hỏi theo nhóm và khai thác mỗi câu trả lời

Tái sử dụng StagingItem; `review_bundle` là item mới tham chiếu nhiều nhóm/face, không tạo kho dữ liệu nhóm thứ hai. Payload chứa IDs, person ứng viên, 3–5 ảnh đại diện, outlier IDs, số ảnh có thể xử lý, identity revision, policy version và chữ ký tập thành viên.

- Chọn ảnh rõ, khác góc/thời kỳ, kèm ảnh ngoại lệ; cho xem tất cả. Không chỉ trưng các ảnh dễ khiến người dùng đồng ý.
- Thao tác: “Cùng người”, “Khác người”, “Chọn ảnh đúng”, “Để sau”; keyboard navigation và undo. Một batch chỉ áp dụng tập được người dùng thấy/chọn; không có approve-all vô điều kiện.
- Xếp ưu tiên bản đầu bằng quy tắc xác định: số ảnh đủ điều kiện có thể giải quyết giảm dần, độ rõ đại diện giảm dần, thời gian tạo, ID. Gom các yêu cầu trùng nhau. Ảnh không đủ rõ ở nhóm riêng có bộ đếm, không mất khỏi thư viện.
- Cho chọn người ưu tiên. Phải báo song song số liệu người ưu tiên và toàn thư viện; không thay đổi phạm vi đo âm thầm.
- Sau xác nhận, enqueue job tìm lại cho người liên quan; gộp job trùng `(person_id, identity_revision)`, phục hồi khi restart. Dùng BackgroundJob và runner hiện có.
- Preview không phải quyền áp dụng vô thời hạn: khi apply kiểm tra revision và membership; stale trả HTTP 409 và refresh. `request_id` chống double-click/retry. Chốt thay đổi danh tính, feedback và EventLog trong một transaction.
- Thêm `EventLog.request_id` nullable với unique index, chỉ event quyết định gốc mang request ID; event con mang cause trong payload. Lưu hash request và response ở event gốc: retry cùng nội dung trả kết quả cũ, cùng ID khác nội dung trả 409. Constraint DB xử lý cả hai request đến đồng thời, không chỉ kiểm tra trước bằng SELECT.
- Một xác nhận không được làm mẫu lan truyền không kiểm soát: mẫu trusted chỉ là ảnh được xác nhận rõ; phần còn lại mang authority auto và lưu các mẫu đã dùng.

### D. Bổ sung mẫu có chủ đích

Persons page hiển thị mẫu đã xác nhận và gợi ý một ảnh còn thiếu góc/diện mạo. Không yêu cầu người dùng đăng ký lại tất cả. Tái sử dụng pose/quality hiện có; không thêm model quality.

Lưu các mẫu làm bằng chứng cho mỗi quyết định qua EventLog, kèm revision. Khi thu hồi anchor, chỉ xét lại quyết định auto liên quan; giữ nguyên quyết định manual còn hiệu lực. Gợi ý enrollment cũng tính vào công sức, không miễn phí trong benchmark.

### E. Album ảo và hoàn tác

`library.organization_mode`: `managed` cho thư viện cũ, `virtual` cho thư viện mới. Chuyển sang virtual không di chuyển file hiện có hoặc thu hồi bản sao cũ. Album query qua quan hệ danh tính, không dùng tên thư mục làm nguồn chân lý.

- Virtual: scan, sửa/gộp/xóa danh tính chỉ cập nhật DB; gọi allocator qua kiểm tra mode tập trung để không sót đường gọi.
- Một ảnh có thể thuộc nhiều người; trạng thái auto/manual/review hiển thị được. Media mất nguồn hiện rõ, không tự xóa danh tính.
- Tái sử dụng organizer/journal cho xuất bản sao theo người theo yêu cầu. Export không đổi vị trí gốc, không ghi đè file khác; đây là snapshot xuất ra, sửa nhãn sau đó không âm thầm sửa bản xuất cũ.
- Undo transaction phục hồi membership, assignment, feedback, revision và review state; kiểm tra có sửa mới hơn. Xung đột trả 409 thay vì đè sửa mới; undo lặp không gây tác dụng phụ.
- Không hứa hoàn tác toàn hệ thống phân tán. Job con lưu cause event; khi undo, hủy job chưa áp dụng và thu hồi auto descendants còn đúng revision, giữ sửa manual sau đó.

### F. Video và ảnh liên tiếp — cùng model

Ưu tiên sau A–E. Hiện video giữ một representative để assignment dù engine có nhiều embeddings. Bản đầu lưu các quan sát tốt khác góc cùng timestamp/shot, tổng hợp bằng chứng theo track trong đoạn liên tục; không làm person re-ID xuyên cảnh.

Track ngắt ở scene cut, occlusion/association mơ hồ; không gom chỉ vì trang phục hoặc xuất hiện gần nhau. Hai face box khác nhau trong cùng frame tạo cảnh báo xung đột, có ngoại lệ gương/collage cần review. Chuỗi giống nhau không được nhân độ tin cậy bằng số frame.

Ảnh burst chỉ gợi ý ứng viên và chọn đại diện. Khi thiếu EXIF hoặc timestamp đáng tin, fallback về từng ảnh, không suy diễn từ thứ tự file. Lưu tối đa 5 embedding đại diện/track theo quality và đa dạng pose; giữ provenance để sửa và undo.

## 4. Cơ chế chứng minh

### 4.1 Bộ dữ liệu và nhãn chuẩn

Chuẩn bị corpus local từ một bản sao thư viện, bằng SQLite backup API nếu DB đang WAL; không mở bản production bằng công cụ có thể migrate/apply. Khởi đầu mục tiêu 2.000–5.000 face observations, >=20 người nếu thư viện có đủ, >=30 event/burst/video độc lập. Đây là quy mô pilot, không bảo đảm lực thống kê.

Manifest JSONL có `media_id` (hash), `observation_id`, `bbox`, `frame_ms` nullable, `person_key` hoặc `unknown`/`unscorable`, `event_id`, `duplicate_group_id`, `split`, `difficulty_tags`, `label_source`, `reviewed_at`. Nhãn theo face, không chỉ theo file nhiều người. Lưu mapping đường dẫn riêng, không đưa đường dẫn cá nhân vào báo cáo.

- Lấy mẫu cả ảnh dễ/khó, nhỏ/mờ/nghiêng, trẻ em/thay đổi tuổi nếu thư viện có, người giống nhau, ảnh nhiều người, người chưa enroll và video. Report số lượng từng lát; không suy đoán thuộc tính nhạy cảm.
- Người dùng xác minh nhãn độc lập với dự đoán; lần gán đầu che tên máy đề xuất. Nhãn mơ hồ được rà soát lần hai; giữ `unscorable` riêng và công bố số lượng, không lặng lẽ loại để tăng điểm.
- Nhãn hiện tại của DB chỉ là gợi ý cần kiểm tra. BBox nhãn chuẩn phải gồm mặt detector bỏ sót để đo end-to-end recall.
- Split theo event và duplicate group, không theo từng ảnh: seed enrollment / DEV / TEST. Người quen có thể xuất hiện xuyên split nhưng ảnh cùng burst/video/trùng không được cắt đôi. Người unknown dùng hiệu chỉnh và kiểm tra là hai tập danh tính tách biệt.
- Bản đầu dùng seed 1–3 ảnh/người từ event riêng; DEV/TEST chia 50/50 các event còn lại theo seed cố định 20260929, lưu manifest thay vì dựa thứ tự thư mục. Bộ tăng cường mẫu được tính là thao tác trong replay.
- Không được dùng bất cứ feedback TEST nào để sửa threshold/config. Trong mô phỏng tương tác, oracle chỉ tiết lộ nhãn của câu hỏi được chọn; đó là phản hồi có tính phí của phiên, không dữ liệu huấn luyện dùng chung.

### 4.2 Hai phép thử khác nhau

1. **Replay chính sách**: dùng cùng embeddings đã đóng băng, trạng thái khởi đầu và chuỗi import. Chạy baseline nguyên bản B0; bản chỉ sửa lỗi B1; B1 + mẫu/feedback; + policy; + queue. Lưu riêng từng biến thể để biết phần nào tạo hiệu quả. Ground truth chỉ vào scorer/oracle, không vào thuật toán tìm ứng viên.
2. **End-to-end và người dùng thật**: cùng model/provider/hardware; gồm detect thất bại, I/O, nhập mẫu, thời gian xem ảnh, chờ, sửa, undo. Video chạy riêng vì lựa chọn/tổng hợp frame thay đổi dù model giữ nguyên. B0 và bản mới dùng các block event tương đương, đảo thứ tự AB/BA để giảm hiệu ứng học thuộc. Nếu chỉ một người thử thì kết luận cho người đó, không cho mọi người dùng.

Baseline không được bị thay bằng B1: mọi báo cáo có cả B0 và B1. Adapter replay B0 phải khớp output snapshot của đúng SHA. Chạy mỗi biến thể trên DB tạm riêng; không share feedback hoặc job từ phiên trước.

### 4.3 Chỉ số bắt buộc

| Chỉ số | Định nghĩa / chống tối ưu giả |
|---|---|
| Auto precision | Gán auto đúng / toàn bộ gán auto đã đánh giá; 0 gán = N/A, không phải 100% |
| Wrong-auto burden | Gán auto sai / 1.000 observation chuẩn cố định; tránh precision đẹp do thay mẫu số |
| Unknown false assignment | Observation của người chưa enroll bị gán tên / tất cả observation unknown |
| Recall end-to-end | Observation đúng người đã tìm được / mọi observation chuẩn của người trong phạm vi; bỏ sót detection là miss |
| Album recall/precision | Theo cặp `(media_id, person_key)`, không để hàng trăm frame một clip thống trị |
| Micro và macro-person | Báo cả trung bình theo ảnh và trung bình ngang nhau giữa người |
| Manual decisions | Số câu trả lời có nội dung danh tính, gồm enrollment/reject/correction/undo; batch = 1 quyết định nhưng thêm chỉ số thao tác |
| UI actions | Click, phím hành động, chọn/bỏ chọn, mở ảnh; không đếm từng ký tự của tên. Không gọi simulation là click thật |
| Active time | Đồng hồ monotonic khi app foreground; loại phần idle sau 30 giây không input; cũng báo wall time và wait time riêng |
| Effort@90 | Tổng action và active time để đạt >=90% recall chuẩn ở precision cuối >=99,5%; không đạt = `not_reached`, không 0 |
| Coverage@20/50/100 | Recall sau ngân sách 20/50/100 quyết định oracle; là chỉ số replay, không thay đo UI |
| Repeated question | Hỏi lại cùng face/person đã có reject còn hiệu lực, không có thay đổi người dùng |
| Latency | p50/p95 mở queue, apply, thời gian job hội tụ; tách cold/warm |

Giữ mẫu số trước/sau như nhau. Tách số liệu trước và sau sửa thủ công: precision cuối cao không che được auto ban đầu gán sai. Ảnh `deferred`, người không ưu tiên và lỗi decode phải có số lượng trong báo cáo toàn bộ.

### 4.4 Gate và mức độ bằng chứng

Ngưỡng sau là tiêu chí đề xuất, đóng băng trước khi mở TEST:

- **G0 — đo đúng**: replay deterministic; không rò nhãn; không đổi production DB/media; phân biệt missing/N/A/0; checksum manifest/model/config khớp.
- **G1 — đúng chức năng**: toàn bộ regression cho reject, provenance, stale, duplicate request, migration, undo, shutdown/restart pass. Không có mất file/ghi đè nhãn manual trong kịch bản kiểm thử.
- **G2 — chất lượng**: auto precision điểm đo >=99,5%; wrong-auto burden và unknown false assignment không tăng; macro recall không giảm so B0, cùng phạm vi. Báo CI cho mọi kết luận; chưa đủ dữ liệu thì `INCONCLUSIVE`, không ghi PASS.
- **G3 — công sức**: điểm đo UI actions@90 <=50% B0, active time@90 <=70% B0; cả hai phải đạt cùng recall/precision cuối. CI 95% của tỷ số phải dưới 1 để nói có cải thiện; muốn nói “đã chứng minh giảm 50%/30%” thì cận trên CI phải <=0,50/0,70 tương ứng.
- **G4 — vận hành**: p95 tải trang queue đầu <=1 giây và ACK quyết định <=500 ms trên máy chuẩn đã ghi cấu hình; việc tìm lại chạy nền. Bản policy trên cache không chậm quá 20% B0; benchmark I/O lạnh/video báo riêng, không trộn với cache.
- **G5 — phát hành**: chỉ bật tự động khi G0–G2 đạt; chỉ công bố giảm công sức khi G3 đạt. G4 không đạt thì chưa bật mặc định. Có đường quay về review-only và config cũ; thay đổi schema không yêu cầu xóa thư viện.

Báo cáo ba trạng thái: `PASS`, `FAIL`, `INCONCLUSIVE`. Unit test pass không phải evidence gate pass.

CI 95% tính paired bootstrap theo event/session, 2.000 lần, seed 20260929; baseline/candidate resample cùng block. Kiểm tra thêm macro theo người. Không coi frame hay ảnh burst là độc lập. Đối với tuyên bố “không tăng lỗi”, cần cận trên một phía của delta lỗi <=0, không chỉ p-value >0,05; nếu không đủ bằng chứng thì giữ inconclusive hoặc review-only.

Bootstrap toàn số 0 không chứng minh lỗi bằng 0. Báo upper bound exact binomial cho chỉ báo “block có ít nhất một lỗi” khi giả định các block độc lập hợp lý; không diễn giải bound này thành tỷ lệ lỗi từng face. Với n block độc lập không lỗi, upper 95% = `1 - 0.05**(1/n)`. Bộ dữ liệu nhỏ/correlated phải ghi giới hạn và thu thêm block; không đặt CI=[0,0] như bảo đảm an toàn.

Pre-register gate/profile trên DEV. TEST mở một lần cho mỗi bản phát hành ứng viên; nếu đã xem rồi sửa, tập đó thành regression và cần holdout mới cho tuyên bố xác nhận. Không thử liên tục đến khi CI vừa đạt. Dataset/tập pilot nhỏ chỉ chứng minh trên thư viện đó.

### 4.5 Telemetry và artifact

Tái sử dụng EventLog cho quyết định nghiệp vụ. Telemetry UI ghi JSONL local theo evaluation session, qua endpoint batch được xác thực như HTTP hiện có, tách khỏi EventLog tránh log từng click trong DB chính.

Các trường: `session_id`, `sequence`, `request_id`, `variant`, `dataset_version`, `policy_version`, `event_kind`, `item_id` local, `action_kind`, `monotonic_ms`, `active_ms`, `outcome`, `affected_face_count`. Backend gắn event nghiệp vụ/cause để phân biệt gửi click, apply thành công, retry và undo. Không log ảnh/tên/đường dẫn. Payload giới hạn 100 event/request và 256 KB; dedup theo `(session_id, sequence)`; flush định kỳ và khi kết thúc. Missing sequence/crash làm phiên không đủ điều kiện cho kết luận effort.

Mỗi run lưu: `run.json` (SHA, hardware, provider, trọng số hash, manifest hash, config, seed), `predictions.jsonl`, `actions.jsonl`, `metrics.json`, `comparison.md`. Kết quả chưa chạy ghi `NOT_RUN`, không điền số ước lượng. Raw local giữ cho đến khi chủ thư viện xóa; report export không chứa định danh cá nhân.

## 5. Các mốc độc lập

| Mốc | Kết quả có thể dùng | Phụ thuộc |
|---|---|---|
| M0 | Bộ đo, telemetry baseline và corpus có nhãn | Không |
| M1 | Các luồng nhất quán, trusted/reject, quyết định chung, undo | M0 |
| M2 | Duyệt nhóm, ưu tiên người, mẫu chủ động, tìm lại nền | M1 |
| M3 | Album ảo và xuất bản sao riêng | M1; triển khai sau M2 để không trộn tác động UX |
| M4 | Video/burst dùng nhiều quan sát với cùng model | M0–M2 |
| M5 | Báo cáo holdout, pilot thật và phát hành theo gate | Các mốc muốn đưa vào release |

M0–M2 là bản phát hành đầu tiên được ưu tiên. M3/M4 nằm trong phạm vi chương trình nhưng là các release riêng có phép đo riêng, không chặn giá trị của M2.

## 6. Nguồn phương pháp

- NIST, [Exact binomial confidence limits](https://itl.nist.gov/div898/software/dataplot/refman2/auxillar/exacbici.htm): giới hạn tin cậy cho tỷ lệ, khác với khẳng định không lỗi tuyệt đối.
- SciPy, [bootstrap documentation](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.bootstrap.html): paired resampling và cảnh báo phân phối suy biến. Có thể dùng NumPy đã có để resample block, không thêm thư viện.

## 7. Dữ liệu cần khi triển khai M0

Chưa có corpus nhãn chuẩn trong tác vụ này. Người dùng chọn thư viện/bản sao local và người xác minh danh tính khi bắt đầu thu dữ liệu. Việc đó không cản lập kế hoạch hoặc viết evaluator bằng fixture tổng hợp, nhưng chặn mọi tuyên bố cải thiện thực tế. Thời lượng gán nhãn và độ đa dạng corpus quyết định thời gian chứng minh, không thể thay bằng số unit test.
