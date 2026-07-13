# Đặc tả Kỹ thuật: Offline Face/Body Photo Management System

> Tài liệu mô tả đầy đủ kiến trúc, thuật toán, luồng dữ liệu, xử lý edge-case và cơ chế minh bạch dữ liệu của hệ thống. Mọi hành vi tự động đều có công thức/ngưỡng cụ thể (không mô tả định tính), phạm vi tính toán bị giới hạn rõ ràng (không có tác vụ nào chạy trên toàn bộ lịch sử dữ liệu), và mọi thay đổi dữ liệu đều sinh log tường minh dạng before/after.

---

## 1. Mục tiêu & Nguyên tắc Thiết kế

**Mục tiêu**: Quản lý, phân cụm khuôn mặt/người trong hàng chục nghìn ảnh, hoàn toàn offline, một người dùng (dev) kiểm soát toàn bộ từ input đến output.

**Nguyên tắc bắt buộc** (mọi thiết kế bên dưới phải tuân theo):

1. **Một nguồn sự thật cho mỗi loại quyết định** — không có hai thuật toán độc lập cùng quyết định một việc.
2. **Tính toán bị chặn phạm vi (bounded computation)** — không có tác vụ nền nào có độ phức tạp phụ thuộc vào *toàn bộ* kích thước lịch sử dữ liệu; mọi tác vụ định kỳ chỉ chạy trên tập con đã xác định rõ.
3. **Không có thay đổi im lặng đối với dữ liệu đã xác nhận** — hành động có rủi ro cao (gộp Person, xoá) luôn cần xác nhận thủ công.
4. **Mọi thay đổi dữ liệu đều được ghi log dạng before/after**, kể cả khi được kích hoạt bởi một nút gộp nhiều bước.
5. **Tham số phải là số cụ thể có mặc định**, không phải mô tả định tính ("ngưỡng phù hợp").

---

## 2. Tech Stack

| Thành phần | Lựa chọn | Ghi chú / Rủi ro cần theo dõi |
|---|---|---|
| Vector index | sqlite-vec | API còn ở giai đoạn pre-v1.0 (có thể có breaking changes) → bọc qua một interface nội bộ (`VectorIndex`) để logic nghiệp vụ không phụ thuộc trực tiếp SQL của sqlite-vec, có thể thay thế bằng FAISS local index nếu cần |
| Face detect + embedding | InsightFace ONNX: SCRFD (detect) + ArcFace r50 (embedding, 512-d, cosine metric) | Chuẩn công nghiệp, ONNX tương thích OpenVINO Execution Provider |
| Body detect | YOLOv8n (hoặc bản mới hơn tại thời điểm build), chỉ dùng bounding box | Không dùng embedding cho body — xem mục 5.5 |
| Runtime | ONNX Runtime + OpenVINO Execution Provider | Intel Arc A370M (4GB VRAM) → cần kernel Linux ≥ 6.2 hoặc cài `intel-i915-dkms`/`xpu-smi`; batch size tính theo VRAM thực tế, xem mục 5.1 |
| DB | SQLite (WAL mode) | Single-writer offline, đủ dùng ở quy mô hàng chục-hàng trăm nghìn ảnh |

---

## 3. Kiến trúc Tổng thể & Data Flow

```
                    ┌─────────────────────────────────────────┐
                    │              INGESTION                  │
                    │  file → hash dedup → detect face/body    │
                    │  → quality filter → embedding             │
                    └───────────────────┬───────────────────────┘
                                        │
                       ┌────────────────┴─────────────────┐
                       │                                   │
                 (có face hợp lệ)                    (chỉ có body)
                       │                                   │
                       ▼                                   ▼
          ┌─────────────────────────┐          ┌───────────────────────────┐
          │  ONLINE ASSIGNMENT       │          │  BODY CONTEXTUAL LINK      │
          │  NN + Exemplar-set       │          │  (chỉ gợi ý, không auto)   │
          │  → auto-assign /         │          └───────────────┬────────────┘
          │    staging / new cluster │                          │
          └───────────┬──────────────┘                          │
                       │                                        │
                       ▼                                        ▼
          ┌─────────────────────────────────────────────────────────┐
          │                    STAGING AREA                          │
          │  uncertain faces, suggested merges/splits, body hints     │
          └───────────────────────┬───────────────────────────────────┘
                                   │  (định kỳ hoặc theo ngưỡng số lượng)
                                   ▼
          ┌─────────────────────────────────────────────────────────┐
          │        LOCAL BOUNDED REFINEMENT (HDBSCAN/HAC)              │
          │  chỉ chạy trên candidate set đã xác định, KHÔNG toàn cục   │
          └───────────────────────┬───────────────────────────────────┘
                                   │
                                   ▼
          ┌─────────────────────────────────────────────────────────┐
          │        PERSON-LEVEL MERGE (luôn cần xác nhận thủ công)    │
          └───────────────────────┬───────────────────────────────────┘
                                   │
                                   ▼
                         ┌───────────────────┐
                         │    EVENT LOG        │  ← mọi bước trên đều ghi vào đây
                         └───────────────────┘
```

Mỗi hộp chỉ có một trách nhiệm, và mọi mũi tên cuối cùng đều đi vào Event Log — không bước nào được phép thay đổi dữ liệu mà không sinh log entry tương ứng (chi tiết mục 8).

---

## 4. Data Model (Schema)

```sql
-- Ảnh gốc
CREATE TABLE photos (
  photo_id        INTEGER PRIMARY KEY,
  file_path       TEXT NOT NULL,
  file_hash       TEXT NOT NULL UNIQUE,   -- dedup theo nội dung, không theo tên file
  taken_at        DATETIME,
  imported_at     DATETIME NOT NULL,
  width INTEGER, height INTEGER,
  import_batch_id TEXT,                    -- liên kết tới lần import hàng loạt
  status          TEXT CHECK(status IN ('active','corrupt','unreadable','deleted'))
);

-- Khuôn mặt phát hiện được
CREATE TABLE faces (
  face_id             INTEGER PRIMARY KEY,
  photo_id            INTEGER REFERENCES photos(photo_id),
  bbox_x REAL, bbox_y REAL, bbox_w REAL, bbox_h REAL,
  detection_confidence REAL,
  quality_score        REAL,   -- blur/pose/resolution composite, xem 6.3
  pose_yaw REAL, pose_pitch REAL,
  embedding_id          INTEGER REFERENCES embeddings(embedding_id),
  model_version_id      INTEGER REFERENCES model_versions(model_version_id),
  created_at             DATETIME
);

CREATE TABLE embeddings (
  embedding_id   INTEGER PRIMARY KEY,
  vector         BLOB NOT NULL,   -- float32[512], cosine metric
  dim            INTEGER NOT NULL
);

-- Body detect (độc lập, không có embedding_id bắt buộc)
CREATE TABLE bodies (
  body_id        INTEGER PRIMARY KEY,
  photo_id       INTEGER REFERENCES photos(photo_id),
  bbox_x REAL, bbox_y REAL, bbox_w REAL, bbox_h REAL,
  detection_confidence REAL,
  linked_face_id INTEGER REFERENCES faces(face_id) NULL  -- IoU trong cùng ảnh nếu có
);

-- Sub-cluster theo "sắc thái" (đơn vị nhỏ nhất của identity)
CREATE TABLE subclusters (
  subcluster_id   INTEGER PRIMARY KEY,
  person_id       INTEGER REFERENCES persons(person_id) NULL,
  exemplar_face_ids TEXT,   -- JSON array, kích thước bị chặn (mặc định tối đa 8, xem 5.2)
  centroid_vector   BLOB,   -- chỉ dùng lọc sơ bộ, KHÔNG dùng quyết định cuối
  member_count       INTEGER DEFAULT 0,
  intra_mean REAL, intra_std REAL,
  status TEXT CHECK(status IN ('active','staged','merged','deleted')),
  created_at DATETIME, updated_at DATETIME
);

CREATE TABLE subcluster_members (
  subcluster_id INTEGER REFERENCES subclusters(subcluster_id),
  face_id       INTEGER REFERENCES faces(face_id),
  distance_to_nearest_exemplar REAL,
  assignment_method TEXT CHECK(assignment_method IN ('auto','manual','refinement')),
  assigned_at DATETIME,
  PRIMARY KEY (subcluster_id, face_id)
);

CREATE TABLE persons (
  person_id           INTEGER PRIMARY KEY,
  display_name        TEXT,
  primary_subcluster_id INTEGER,
  created_at DATETIME,
  status TEXT CHECK(status IN ('active','merged','deleted'))
);

-- Khu vực chờ xử lý (mọi thứ không chắc chắn nằm ở đây, không auto-apply)
CREATE TABLE staging_items (
  staging_id   INTEGER PRIMARY KEY,
  item_type    TEXT CHECK(item_type IN (
                 'uncertain_face','suggested_subcluster_merge',
                 'suggested_person_merge','suggested_split','body_hint')),
  payload_json TEXT NOT NULL,   -- chi tiết cụ thể theo loại, xem 5.x
  created_at   DATETIME,
  resolved_at  DATETIME,
  resolution   TEXT CHECK(resolution IN ('accepted','rejected','ignored',NULL))
);

-- Nhật ký thay đổi — trung tâm của cơ chế minh bạch dữ liệu (mục 8)
CREATE TABLE event_log (
  event_id      INTEGER PRIMARY KEY,
  ts            DATETIME NOT NULL,
  event_type    TEXT NOT NULL,   -- enum, xem 8.2
  actor         TEXT CHECK(actor IN ('system','user')),
  target_type   TEXT NOT NULL,   -- 'face' | 'subcluster' | 'person' | 'photo'
  target_id     INTEGER NOT NULL,
  before_state  TEXT,   -- JSON, NULL nếu là tạo mới
  after_state   TEXT,   -- JSON, NULL nếu là xoá
  trigger_reason TEXT NOT NULL,  -- JSON: {"algorithm":..., "threshold_used":..., "distance":...}
  batch_id      TEXT   -- nếu hành động này là một phần của composite action (mục 8.3)
);

CREATE TABLE model_versions (
  model_version_id INTEGER PRIMARY KEY,
  model_name TEXT, version_tag TEXT, dim INTEGER,
  activated_at DATETIME, deprecated_at DATETIME
);
```

---

## 5. Thuật toán Chi tiết

### 5.1 Detection & Embedding Pipeline

```
for photo in ingestion_queue:
    if hash(photo) exists in photos.file_hash:
        skip (dedup)
    faces = SCRFD.detect(photo)              # trả bbox + confidence
    bodies = YOLO.detect(photo)
    for f in faces:
        if f.confidence < DETECT_CONF_MIN:          # mặc định 0.5
            discard f
        q = quality_score(f)   # composite: blur (Laplacian variance),
                                # kích thước bbox tuyệt đối, độ lệch pose (yaw/pitch)
        if q < QUALITY_MIN:                          # mặc định 0.3 (thang 0-1)
            store f với status='low_quality', KHÔNG sinh embedding, đẩy vào staging
            continue
        emb = ArcFace.embed(f)
        store f, emb
    link bodies to faces trong cùng ảnh bằng IoU > 0.3
```

**Batch size trên Intel Arc A370M (4GB VRAM)**: cần đo thực nghiệm trước khi chốt, nhưng khởi điểm đề xuất — SCRFD batch 8, ArcFace batch 16-32 ở FP16. Đây là tham số cấu hình, không hard-code; hệ thống phải tự giảm batch nếu gặp lỗi cấp phát bộ nhớ (OOM) và ghi lại vào log vận hành (không phải event_log nghiệp vụ, vốn chỉ dành cho thay đổi dữ liệu nghiệp vụ).

### 5.2 Online Assignment (Face) — cơ chế duy nhất cho luồng ảnh mới

**Cấu trúc đại diện cho một sub-cluster**: tập exemplar (tối đa `MAX_EXEMPLARS = 8`) — mỗi exemplar là embedding thật của một khuôn mặt cụ thể từng thuộc cluster, chọn theo k-center để tối đa hoá độ phủ đa dạng (biểu cảm/góc/ánh sáng khác nhau), không phải một vector trung bình. Centroid vẫn được lưu và cập nhật (moving average) nhưng chỉ dùng để lọc sơ bộ ứng viên qua ANN, không dùng để quyết định chấp nhận/từ chối cuối cùng.

**Metric**: cosine distance `d(a, b) = 1 - cos(a, b)`.

**Thuật toán**:
```
function assign(face_embedding e):
    candidates = ANN_search(e, top_k=20)   # qua sqlite-vec, dựa trên centroid các subcluster
    best = None
    for c in candidates:
        d = min( cosine_distance(e, ex) for ex in c.exemplars )   # so với exemplar gần nhất
        track (c, d)
    best, d_best = argmin(d)

    accept_threshold = compute_accept_threshold(best)
    review_threshold = accept_threshold + REVIEW_MARGIN     # mặc định 0.08

    if d_best <= accept_threshold:
        auto-assign e vào best.subcluster
        update exemplar set (xem dưới)
        log_event('auto_assign_face', ...)
    elif d_best <= review_threshold:
        push to staging_items('uncertain_face', {face_id, candidate_subcluster_id: best, distance: d_best})
    else:
        create new subcluster với e làm exemplar duy nhất
        log_event('new_subcluster_created', ...)


function compute_accept_threshold(subcluster c):
    HARD_CEILING = 0.42     # trần cứng cosine-distance cho ArcFace, KHÔNG BAO GIỜ vượt qua
    MIN_N_FOR_DYNAMIC = 5   # số exemplar tối thiểu để tin công thức động
    k = 1.5                  # tham số chỉnh được qua UI slider, xem 8.4

    if c.member_count < MIN_N_FOR_DYNAMIC:
        return DEFAULT_THRESHOLD   # 0.32, học từ tập validation nội bộ, cố định cho cold-start
    dynamic = c.intra_mean - k * c.intra_std
    return min(HARD_CEILING, max(DEFAULT_THRESHOLD_FLOOR, dynamic))  # FLOOR = 0.20, tránh cluster co siết vô hạn
```

**Cập nhật exemplar set khi có thành viên mới**:
```
function update_exemplars(subcluster c, new_face_embedding e):
    if len(c.exemplars) < MAX_EXEMPLARS:
        add e to c.exemplars
    else:
        # thay exemplar dư thừa nhất: exemplar có khoảng cách trung bình
        # tới các exemplar khác trong tập là NHỎ NHẤT (ít đóng góp đa dạng nhất)
        redundant = argmin( mean_pairwise_distance(ex, others) for ex in c.exemplars )
        if diversity_gain(e, c.exemplars) > diversity_gain(redundant, c.exemplars):
            replace redundant với e
    c.centroid = moving_average(c.centroid, e)   # chỉ phục vụ ANN lọc sơ bộ
    recompute intra_mean, intra_std từ exemplar set
```

Cơ chế này giữ cho tập exemplar phản ánh đúng các sắc thái khác nhau đã gặp, thay vì hội tụ về một vector trung bình mất thông tin.

### 5.3 Local Bounded Refinement (định kỳ)

**Kích hoạt khi** (bất kỳ điều kiện nào, cấu hình được):
- Có ≥ `REFINE_TRIGGER_COUNT` (mặc định 200) mục mới trong staging kể từ lần refine trước, HOẶC
- Đã qua `REFINE_INTERVAL` (mặc định 24h) kể từ lần refine trước, HOẶC
- Người dùng bấm "Refine now" thủ công

**Xây dựng candidate set (bắt buộc bị chặn kích thước)**:
```
candidate_faces = 
    faces mới thêm kể từ lần refine trước
    ∪ faces trong staging_items chưa resolve
    ∪ k-NN (k=20) của các face trên, lấy qua ANN (không toàn bộ dataset)
    ∪ toàn bộ member của subcluster có intra_std bất thường cao (> percentile 90 toàn hệ thống)

if len(candidate_faces) > MAX_REFINE_BATCH (mặc định 5000):
    chia thành nhiều lô độc lập theo subcluster gốc, không gộp cross-lô
```

Chạy HDBSCAN chỉ trên `candidate_faces` (không bao giờ trên toàn bộ `faces` table). Kết quả so sánh với gán hiện tại:
- Nếu HDBSCAN đề xuất tách một sub-cluster hiện có → tạo `staging_item('suggested_split')`, không tự áp dụng.
- Nếu HDBSCAN đề xuất gộp hai sub-cluster cùng một Person đã biết → tự áp dụng nếu độ tin cậy cao (silhouette/khoảng cách liên cụm dưới ngưỡng), log lại; ngược lại → staging.
- Nếu đề xuất gộp liên quan đến hai Person khác nhau → luôn vào staging, không bao giờ tự động (nguyên tắc 3, mục 1).

**Độ phức tạp**: O(k²) với k ≤ `MAX_REFINE_BATCH`, độc lập với tổng kích thước dataset.

### 5.4 Person-level Merge

Không bao giờ tự động. Hệ thống chỉ sinh gợi ý khi:
- Hai sub-cluster thuộc hai Person khác nhau có khoảng cách exemplar-to-exemplar nhỏ nhất < `PERSON_MERGE_SUGGEST_THRESHOLD` (mặc định = HARD_CEILING của 5.2, tức 0.42), HOẶC
- Có body-contextual hint mạnh (5.5) trùng khớp.

Người dùng xác nhận qua staging UI → hành động này sinh một `event_log` entry loại `person_merge_confirmed`, với `before_state` chứa cả hai person đầy đủ, `after_state` chứa person đã gộp — cho phép undo chính xác.

### 5.5 Body-based Contextual Suggestion

Không dùng "embedding fusion" giữa body và face. Một body detection chỉ tạo gợi ý trong staging dựa trên ngữ cảnh, theo thứ tự ưu tiên tín hiệu:

1. **Cùng burst**: ảnh cách nhau < `BURST_WINDOW_SEC` (mặc định 5s) và có face-cluster đã biết xuất hiện ở ảnh liền kề trong cùng burst → gợi ý body này thuộc cùng Person.
2. **Cùng ngày + đồng xuất hiện**: body xuất hiện nhiều lần trong cùng ngày cạnh một face-cluster đã xác định → tăng độ tin cậy gợi ý theo số lần đồng xuất hiện.
3. **Liên tục trang phục trong ngày** (tuỳ chọn, tắt mặc định vì rủi ro sai cao): so khớp màu/kết cấu áo quần thô trong cùng ngày.

Tất cả kết quả của mục này chỉ tạo `staging_item('body_hint')`, không bao giờ tự động gán Person cho một body.

### 5.6 Initial Bulk Import / Cold Start toàn hệ thống

Khi nhập hàng chục nghìn ảnh cũ lần đầu, không chạy Online Assignment tuần tự (vì chưa có cluster nào tồn tại, thứ tự ảnh sẽ ảnh hưởng ngẫu nhiên tới kết quả — xem edge case 6.13). Thay vào đó:

```
1. Detect + embed toàn bộ ảnh trong batch import (không assign)
2. Chạy HDBSCAN một lần trên toàn bộ embedding của riêng batch này
   (ngoại lệ DUY NHẤT được phép chạy trên tập lớn, vì:
    - chỉ chạy một lần khi hệ thống trống
    - có thể chia theo shard nếu vượt quá RAM khả dụng, ví dụ theo năm chụp ảnh)
3. Kết quả HDBSCAN → tạo các subcluster ban đầu, gán exemplar
4. Trình bày toàn bộ qua Onboarding Wizard để xác nhận trước khi coi là "active"
5. Từ sau bước này, mọi ảnh mới đi qua Online Assignment (5.2) như bình thường
```

---

## 6. Edge Case Handling

| # | Edge case | Nguyên nhân | Xử lý | Log sinh ra |
|---|---|---|---|---|
| 6.1 | Ảnh không có mặt nào, chỉ có body | Selfie sau lưng, chụp xa | Không tạo face record; body → 5.5 | `body_hint` nếu match |
| 6.2 | Nhiều mặt chồng lấn (occlusion) | Đám đông | SCRFD trả bbox riêng biệt nếu tách được; nếu IoU hai bbox > 0.6 → giữ bbox có confidence cao hơn, log loại bỏ bbox còn lại | `face_discarded_overlap` |
| 6.3 | Mặt mờ/nghiêng cực đoan/độ phân giải thấp | Ảnh chuyển động, xa | `quality_score < QUALITY_MIN` → không embed, đẩy vào staging loại `low_quality`, cho phép user xem lại thủ công sau | `face_low_quality_staged` |
| 6.4 | Ảnh trùng lặp/gần trùng (burst) | Chụp liên tiếp | Dedup theo `file_hash` cho trùng tuyệt đối; với gần-trùng (embedding distance ~0 nhưng file khác) vẫn xử lý bình thường, không coi là lỗi — hệ thống phân cụm sẽ tự nhóm chúng lại | không cần xử lý đặc biệt |
| 6.5 | Cluster cold-start (n=1, n=2) | Người mới xuất hiện lần đầu | Dùng `DEFAULT_THRESHOLD` cố định thay vì công thức động (5.2) | `new_subcluster_created` |
| 6.6 | Hai người giống nhau (sinh đôi, gia đình) | Embedding tự nhiên gần nhau | Không cố giải quyết tự động ở tầng thuật toán; `PERSON_MERGE_SUGGEST_THRESHOLD` đảm bảo luôn rơi vào staging nếu đủ gần, không bao giờ tự gộp Person (5.4) | `suggested_person_merge` |
| 6.7 | Người dùng sửa sai một gán tự động | Model sai | Sửa được ghi `assignment_method='manual'`; không propagate ngược để re-tính lại toàn bộ subcluster ngay — chỉ đưa subcluster liên quan vào candidate set của lần refine kế tiếp (5.3), tránh hiệu ứng dây chuyền tức thời khó kiểm soát | `user_correction` |
| 6.8 | Xoá ảnh/mặt | Người dùng dọn dẹp | Xoá `face` → nếu face đó là exemplar, chọn exemplar thay thế theo tiêu chí diversity (5.2); nếu subcluster về 0 thành viên → đánh dấu `deleted`, không xoá vật lý ngay (soft delete, cho phép undo) | `face_deleted`, có thể kèm `exemplar_replaced` |
| 6.9 | Gộp nhầm hai Person, cần tách lại | User undo | Dùng `event_log` để rollback chính xác về `before_state` đã lưu ở bước merge (5.4); không suy luận lại từ đầu | `person_merge_reverted` |
| 6.10 | Tách một cluster do gộp nhầm sub-cluster | Refinement hoặc user | Sinh `staging_item('suggested_split')`; nếu user xác nhận, các face liên quan được re-assign theo kết quả HDBSCAN cục bộ (5.3) | `subcluster_split_confirmed` |
| 6.11 | Nâng cấp model embedding (đổi ArcFace version) | Cải thiện độ chính xác | Embedding cũ và mới không so sánh được trực tiếp (không gian khác nhau) → `model_versions` table theo dõi; toàn bộ face phải re-embed bằng model mới trước khi tham gia bất kỳ so khớp nào với dữ liệu mới; trong lúc chuyển đổi, hệ thống chạy ở "chế độ hỗn hợp": face embedding cũ bị loại khỏi ANN search cho tới khi re-embed xong | `model_migration_started` / `..._completed`, tiến trình hiển thị % hoàn thành |
| 6.12 | Not-a-face (tượng, tranh, mascot, hình vẽ) | False positive detection | Không xử lý đặc biệt ở tầng thuật toán (SCRFD confidence threshold là hàng rào chính); nếu lọt qua, sẽ tự tạo subcluster riêng ít thành viên → hiển thị rõ trong staging để user xoá thủ công | `new_subcluster_created` (rồi user xoá) |
| 6.13 | Nhập hàng loạt lần đầu (bulk import) | Cold start toàn hệ thống | Không dùng Online Assignment tuần tự; dùng quy trình riêng 5.6 để tránh kết quả phụ thuộc thứ tự | `bulk_import_clustered` |
| 6.14 | Trẻ em / khuôn mặt thay đổi theo tuổi | Thay đổi tự nhiên theo thời gian, không phải lỗi hệ thống | Không phải "sắc thái" (nuance trong cùng thời điểm) — cần phân biệt rõ trong UI: sub-cluster theo sắc thái chỉ nhóm biến thể ngắn hạn (biểu cảm/góc/ánh sáng); biến đổi dài hạn theo tuổi được xử lý như chuỗi các subcluster riêng biệt dưới cùng một Person, liên kết qua gợi ý theo mốc thời gian ảnh, không qua embedding distance đơn thuần | `suggested_person_merge` (dựa thêm on time-continuity heuristic) |
| 6.15 | Trang điểm/kính/mũ/râu thay đổi mạnh → false negative | Biến đổi ngoại hình mạnh | Không tự sửa; đây là lý do `REVIEW_MARGIN` (5.2) tồn tại — case này thường rơi vào review band, hiển thị gợi ý gộp trong staging thay vì tạo subcluster mới im lặng | `uncertain_face` staged |
| 6.16 | File ảnh hỏng/không đọc được | Corrupt file | `photos.status = 'corrupt'`, không đưa vào detection pipeline, hiển thị trong Dashboard mục "cần chú ý" | `photo_marked_corrupt` |
| 6.17 | Batch import chạy đồng thời với ingestion ảnh mới | Người dùng vừa import cũ vừa chụp ảnh mới | Dùng `import_batch_id` để cô lập; Online Assignment cho ảnh mới không bị chặn bởi bulk import đang chạy, nhưng bulk import job giữ lock ghi trên `subclusters` liên quan để tránh race condition (SQLite WAL + transaction ngắn) | — |
| 6.18 | Watermark/text che một phần mặt | Ảnh có logo, chữ đè | Ảnh hưởng `quality_score` qua diện tích bbox hợp lệ bị che (ước lượng qua landmark visibility của SCRFD); nếu landmark chính (mắt/mũi/miệng) bị che → giảm mạnh quality_score, thường rơi vào 6.3 | `face_low_quality_staged` |

---

## 7. Trade-off Tổng hợp

| Quyết định thiết kế | Đánh đổi | Lý do chọn |
|---|---|---|
| Exemplar-set thay vì centroid làm cơ chế quyết định chính | Tốn bộ nhớ hơn (lưu nhiều vector/cluster), tính khoảng cách chậm hơn (k lần thay vì 1) | Giữ được phân biệt sắc thái — đúng mục tiêu cốt lõi của hệ thống; k ≤ 8 nên chi phí vẫn nhỏ |
| Refinement bị chặn phạm vi (bounded) | Có thể bỏ lỡ một số mối liên hệ xa trong toàn bộ lịch sử mà chỉ HAC toàn cục mới phát hiện được | Bắt buộc để hệ thống scale được tới hàng trăm nghìn face; đánh đổi chấp nhận được vì các trường hợp bỏ lỡ hiếm và có thể bắt bằng "Refine now" thủ công có chọn phạm vi rộng hơn khi cần |
| Person-merge luôn cần xác nhận thủ công | Chậm hơn, cần thao tác người dùng nhiều hơn | Sai lầm ở tầng Person (trộn hai danh tính) là loại lỗi tốn kém nhất để sửa — ưu tiên an toàn hơn tự động hoá ở đây |
| Body tách khỏi embedding space của face | Bỏ lỡ khả năng auto-match mạnh hơn nếu fusion làm tốt | Multi-modal re-id là bài toán chưa có giải pháp đơn giản đáng tin cậy; tín hiệu ngữ cảnh (burst/co-occurrence) rẻ hơn, dễ kiểm chứng, đủ tốt cho quy mô ảnh gia đình/cá nhân |
| Event log ghi mọi thay đổi (kể cả tự động) | Tăng dung lượng DB, cần chiến lược archive/nén log cũ | Là yêu cầu cứng của mục 8 — không có phương án thay thế rẻ hơn mà vẫn đạt minh bạch dữ liệu thực sự |
| sqlite-vec cho vector index | Chấp nhận API còn breaking changes (pre-v1.0) | Rủi ro dài hạn của việc dùng thư viện đã ngừng phát triển cao hơn rủi ro ngắn hạn của một thư viện đang tích cực phát triển nhưng chưa ổn định |

---

## 8. Data Transparency & Change Log

### 8.1 Nguyên tắc

Hệ thống không sinh diễn giải bằng ngôn ngữ tự nhiên sau hành động. Thay vào đó: mọi hành động — dù tự động hay do người dùng, dù đơn lẻ hay gộp nhiều bước — đều phải để lại một hoặc nhiều bản ghi `event_log` mô tả chính xác trạng thái dữ liệu trước và sau. Người dùng xem lịch sử qua truy vấn dữ liệu, không qua văn bản diễn giải.

### 8.2 Event Log — danh sách `event_type` bắt buộc hỗ trợ

```
auto_assign_face            new_subcluster_created        face_low_quality_staged
face_discarded_overlap      subcluster_split_confirmed    subcluster_merge_auto
person_merge_confirmed      person_merge_reverted         user_correction
face_deleted                exemplar_replaced             photo_marked_corrupt
model_migration_started     model_migration_completed     bulk_import_clustered
body_hint_created           body_hint_accepted            body_hint_rejected
config_changed              schema_migration
```

Mỗi entry bắt buộc có `trigger_reason` dạng JSON chứa số liệu cụ thể đã dùng để ra quyết định, ví dụ:
```json
{
  "algorithm": "online_assignment",
  "distance_to_nearest_exemplar": 0.281,
  "accept_threshold_used": 0.32,
  "subcluster_member_count_at_time": 14
}
```
Đây là dữ liệu thô đủ để người dùng (hoặc một script) tự tái hiện lý do quyết định, không cần hệ thống diễn giải hộ.

### 8.3 Composite Action Contract — quy tắc bắt buộc cho "nút gộp nhiều bước"

Bất kỳ nút UI nào kích hoạt nhiều thao tác cùng lúc (ví dụ "Áp dụng tất cả gợi ý gộp trong staging", "Refine now") phải tuân thủ:

1. **Trước khi chạy**: hiển thị preview — danh sách chính xác các item sẽ bị ảnh hưởng và trạng thái trước/sau dự kiến của từng item (dùng chung cơ chế preview với staging, không phải danh sách tóm tắt).
2. **Khi chạy**: mọi thay đổi thực tế phải sinh log entry riêng cho từng item, gắn chung một `batch_id` để nhóm lại khi hiển thị, nhưng vẫn truy vấn được từng item độc lập.
3. **Sau khi chạy**: có thể undo theo `batch_id` (rollback toàn bộ nhóm) hoặc undo từng item lẻ trong nhóm.
4. **Nhãn nút** phải liệt kê đúng các bước sẽ chạy theo thứ tự, không dùng tên mơ hồ. Ví dụ, "Refine now" phải có mô tả kèm theo: "1) Xây candidate set từ staging + hàng xóm gần nhất → 2) Chạy HDBSCAN cục bộ → 3) Sinh gợi ý merge/split vào staging".

### 8.4 Tính năng UI cần có

- **Face/Photo detail view**: mục "Lịch sử thay đổi" liệt kê toàn bộ `event_log` entry liên quan tới face đó theo thời gian, mỗi dòng hiển thị trực tiếp before→after (không văn xuôi).
- **Subcluster/Person detail view**: biểu đồ số lượng thành viên theo thời gian (dựng từ event_log, không phải trường đếm riêng) + danh sách các lần exemplar bị thay.
- **Dashboard "Thay đổi gần đây"**: truy vấn `event_log` theo khoảng thời gian, nhóm theo `event_type`, cho phép lọc theo actor (system/user).
- **Staging screen**: mỗi gợi ý hiển thị kèm số liệu quyết định thô (khoảng cách, ngưỡng đang dùng) lấy trực tiếp từ `trigger_reason`, không qua diễn giải.
- **Customization sliders**: chỉnh `k` (5.2), `REVIEW_MARGIN`, `REFINE_TRIGGER_COUNT`, `PERSON_MERGE_SUGGEST_THRESHOLD` — mỗi lần đổi giá trị slider tự sinh `event_log` loại `config_changed` với before/after giá trị, để biết một hành vi lạ có phải do đổi tham số hay không.
- **Undo**: nút undo ở mọi cấp (item lẻ, batch, config) hoạt động thuần bằng cách áp `before_state` từ event_log tương ứng — không có logic undo riêng biệt cần bảo trì song song.

---

## 9. Migration & Versioning

- `model_versions` theo dõi mọi model embedding đã dùng. Khi đổi model:
  1. Model mới được đánh dấu `active`, model cũ chuyển `deprecated_at`.
  2. Toàn bộ face có `model_version_id` cũ được xếp vào hàng đợi re-embed, chạy nền, hiển thị tiến độ (mục 6.11).
  3. Trong lúc chạy song song, ANN search chỉ so khớp trong cùng `model_version_id` — không bao giờ so sánh embedding hai không gian khác nhau.
- Schema thay đổi: dùng migration script có version number riêng, không nằm trong phạm vi đặc tả này nhưng bắt buộc log vào `event_log` với `event_type='schema_migration'` để nhất quán nguyên tắc minh bạch.

---

## 10. Giới hạn & Vấn đề chưa giải quyết

- Giá trị mặc định cụ thể (`HARD_CEILING=0.42`, `DEFAULT_THRESHOLD=0.32`, v.v.) là điểm khởi đầu hợp lý dựa trên đặc tính chung của ArcFace cosine distance, cần hiệu chỉnh bằng tập dữ liệu thật của người dùng trước khi coi là chính thức.
- Body-based contextual matching (5.5) chưa có công thức tính điểm tin cậy tổng hợp cụ thể khi nhiều tín hiệu (burst + co-occurrence) cùng xuất hiện — cần thêm một vòng thiết kế riêng nếu tính năng này trở thành ưu tiên cao.
- Chưa đặc tả chiến lược archive/nén `event_log` khi bảng này phình to sau nhiều năm sử dụng — cần bổ sung trước khi go-live dài hạn.
- Batch size chính xác cho Intel Arc A370M cần đo thực nghiệm, số trong mục 5.1 chỉ là điểm khởi đầu.

---

## 11. Kiến trúc Triển khai Desktop App (C# + Python)

**Mục tiêu**: Xây dựng ứng dụng desktop ổn định, dễ debug trên máy development cá nhân, ưu tiên tính ổn định và khả năng maintain lâu dài.

**Giải pháp duy nhất**:
* **Frontend**: C# .NET 8 + WinUI 3
* **Backend**: Python 3.11, chạy như process riêng
* **IPC**: gRPC qua Named Pipe
* **Packaging**: Chạy trực tiếp từ source (không cần installer phức tạp)

---

### 11.1 Cấu trúc Thư mục Project

```text
OfflineFaceManager
├── src/
│   ├── Frontend/                  # C# WinUI 3
│   │   ├── OfflineFaceManager.sln
│   │   ├── OfflineFaceManager/    # Main project
│   │   ├── Proto/                 # Generated C# from .proto
│   │   └── Services/              # gRPC clients
│   │
│   ├── Backend/                   # Python
│   │   ├── app/
│   │   │   ├── core/              # Use cases, services
│   │   │   ├── domain/            # Models, entities
│   │   │   ├── infrastructure/    # DB, VectorIndex, ML models
│   │   │   ├── ipc/               # gRPC server
│   │   │   └── utils/
│   │   ├── proto/                 # .proto files
│   │   ├── models/                # ONNX models
│   │   ├── main.py                # Entry point
│   │   └── requirements.txt
│   │
│   └── run_backend.bat / run_frontend.bat
├── data/                          # Runtime data (SQLite, logs)
│   ├── database.sqlite
│   └── logs/
│
├── protos/
│   └── photomgmt.proto
│
└── run_backend.bat / run_frontend.bat
```

---

### 11.2 gRPC Contract (protos/photomgmt.proto)

Các RPC chính (đầy đủ, type-safe):

```protobuf
service PhotoManagement {
  rpc IngestPhotos(IngestionRequest) returns (stream OperationProgress);
  rpc AssignFaces(AssignBatchRequest) returns (AssignBatchResponse);
  rpc GetStagingItems(GetStagingRequest) returns (stream StagingItem);
  rpc ResolveStagingItems(ResolveRequest) returns (ResolveResponse);
  rpc TriggerRefinement(RefineRequest) returns (stream OperationProgress);
  rpc GetEventLog(GetLogRequest) returns (stream EventLogEntry);
  rpc MergePersons(MergeRequest) returns (MergeResponse);
  rpc Undo(UndoRequest) returns (UndoResponse);
  rpc GetDashboard(DashboardRequest) returns (DashboardResponse);
  rpc UpdateConfig(ConfigUpdateRequest) returns (ConfigResponse);
}
```

Ngưỡng & Tham số mặc định (đồng bộ với mục 5):

| Tham số | Giá trị mặc định | Mô tả |
|---|---|---|
| `MAX_INGEST_BATCH` | 50 ảnh/lần | Giới hạn số lượng ảnh cho mỗi đợt Ingest |
| `REFINE_MAX_CANDIDATES` | 5000 | Số lượng candidate tối đa cho mỗi lượt refine |
| `GRPC_TIMEOUT_QUERY` | 30 giây | Thời gian timeout cho các truy vấn thông thường |
| `GRPC_TIMEOUT_HEAVY` | 300 giây | Thời gian timeout cho các tác vụ nặng (refine, ingest) |

---

### 11.3 Design Patterns & Exception Handling (Ổn định tối đa)

#### Backend (Python)
* **Clean Architecture + Unit of Work** cho mọi mutation.
* Mọi service method quan trọng được bọc bởi decorator:
  ```python
  @unit_of_work
  def assign_face(self, face_id: int):
      # logic
      self.event_log_repo.log(...)
  ```
* **Retry + Circuit Breaker** (sử dụng thư viện `tenacity`):
  * Tối đa 3 lần retry cho IPC calls.
  * Circuit breaker: 5 lỗi liên tiếp → backend tạm dừng heavy jobs trong 60 giây.

#### Frontend (C#)
* **MVVM Architecture** kết hợp với `CommunityToolkit.Mvvm`.
* **MediatR** cho internal commands.
* **Command Pattern** cho tất cả user actions (hỗ trợ preview + undo).

#### Global Error Handling
* **Backend**: Toàn bộ exception chưa catch sẽ được ghi vào `critical_errors.log` và trả về gRPC `StatusCode.Internal` kèm thông báo lỗi chi tiết.
* **Frontend**: Bắt sự kiện `App.UnhandledException` → hiển thị dialog *“Đã xảy ra lỗi, backend sẽ được khởi động lại”* + tự động restart backend (tối đa 2 lần).

---

### 11.4 Vòng đời Ứng dụng

1. **Khởi động**:
   * Chạy `run_backend.bat` → Python khởi tạo DB, load models, start gRPC server trên Named Pipe `\\.\pipe\OfflineFaceManager`.
   * Chạy Frontend → thiết lập gRPC channel với retry policy.
2. **Duy trì**:
   * **Heartbeat**: Frontend gửi ping định kỳ mỗi 8 giây đến Backend.
3. **Tắt ứng dụng**:
   * Khi đóng Frontend: Gửi tín hiệu `Shutdown` → Backend hoàn thành job đang chạy (tối đa 60 giây) rồi tự động dừng.

---

### 11.5 Background Processing

* Sử dụng `concurrent.futures.ProcessPoolExecutor` (tối đa `max_workers=2`) cho các tác vụ nặng như refinement và re-embed.
* Hàng đợi công việc (Job queue) được lưu trực tiếp trong bảng `background_jobs` (trạng thái: `pending` / `running` / `completed` / `failed`).
* Tiến trình thực hiện (Progress) được đẩy realtime qua gRPC streaming.

---

## 12. Data Access Rules

> [!IMPORTANT]
> **Bắt buộc**: Tất cả truy vấn và mutation đều phải đi qua gRPC. Tuyệt đối không cho phép Frontend kết nối trực tiếp đến SQLite database.

* Các truy vấn chỉ đọc (Read-only queries như Dashboard, EventLog, Staging) được cache ở phía Frontend sử dụng `MemoryCache` với thời gian sống (TTL) là 10 giây.

---

## 13. Logging & Minh bạch

* **`event_log`**: Thực hiện nghiêm ngặt theo đúng đặc tả tại [Mục 8](file:///D:/python/facevault/system_specification_final%20(2).md#L370).
* **Operational Log**: Sử dụng thư viện `structlog`, ghi log có cấu trúc vào file `backend_{date}.log`. Đặt log level thành `DEBUG` khi ở môi trường development.
* **Traceability**: Mọi IPC call đều được đính kèm một `request_id` duy nhất để dễ dàng theo vết.

---

## 14. Development Workflow

* **Backend**: Chạy debug bằng lệnh `python main.py --debug`.
* **Frontend**: Chạy trực tiếp từ Visual Studio 2022.
* **Proto regeneration**: Sử dụng script `generate_protos.bat` (`python -m grpc_tools.protoc` kết hợp C# generator).
* **Database reset**: Tích hợp nút “Reset DB” trong phần Settings (chỉ sử dụng cho môi trường development).

---

## 15. Giới hạn & Trade-off Triển khai

| Quyết định thiết kế | Đánh đổi | Lý do chọn |
|---|---|---|
| Chạy backend như process riêng | Khó debug hơn một chút so với chạy chung tiến trình | Đảm bảo tính ổn định tối đa cho Frontend khi backend xử lý nặng |
| Không bundle installer | Phải chạy thủ công từ source | Phù hợp với môi trường development cá nhân, giảm chi phí đóng gói |
| Giới hạn refinement batch | Giới hạn tối đa 5000 faces | Kiểm soát tài nguyên, tương đương mức sử dụng ~2-3GB RAM + VRAM |
