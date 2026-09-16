# Face Pre-processing Hardening Design

## Goal

Make face ingestion use the input contract expected by InsightFace, reject unusable crops before they pollute identity clusters, preserve distinct detections in still images, and retain one representative face per identity found in videos.

## Design

- All production face detection accepts OpenCV BGR images. `FaceEngine.detect_faces(image_bgr)` is the single gateway to `FaceAnalysis.get()`; callers do not convert to RGB.
- The corrected preprocessing output is stored under model version tag `bgr-v1`. Matching only loads exemplars from that model version. Existing `latest` embeddings remain readable but are not mixed with corrected embeddings; a force rescan rebuilds them.
- Quality acceptance uses hard minimums before the existing composite score: clipped crop side at least 48 pixels and Laplacian variance at least 20. Missing pose is unknown, not frontal. InsightFace pose order is stored as pitch, yaw, roll.
- Overlap suppression may remove only near-identical duplicate detections: IoU above 0.90 and embedding cosine similarity above 0.98. Bounding-box overlap alone never deletes a face.
- Video sampling still uses eleven deterministic positions. Detections are grouped by cosine distance at most 0.35, and the highest-quality face in every group is persisted. This is representative sampling, not full video tracking.

## Data compatibility

The model weights remain `buffalo_l`, but `bgr-v1` is a new embedding space contract. Old and new embeddings must not be compared. Existing libraries require a force rescan after upgrading; automatic background migration is out of scope because embeddings cannot be corrected without decoding the source media again.

## Testing

- Unit tests prove BGR pixels reach the fake InsightFace app unchanged.
- Quality tests prove tiny, blurred, and pose-missing crops behave as specified.
- Overlap tests prove distinct faces survive and duplicate detections collapse.
- Video tests prove two identities produce two persisted faces while repeated sightings of one identity produce one representative.
- Existing backend tests and the release build remain regression gates.

