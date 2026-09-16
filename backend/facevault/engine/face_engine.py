"""Face detection and recognition engine.

Backend priority on Windows with Intel Arc A370M:
    1. DmlExecutionProvider  (DirectML — easiest GPU path on Windows)
    2. OpenVINOExecutionProvider (requires openvino package)
    3. CPUExecutionProvider  (always available fallback)
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class FaceResult:
    has_face:      bool
    embedding:     Optional[np.ndarray] = None
    bbox:          Optional[tuple[int, int, int, int]] = None
    det_score:     float = 0.0
    face_count:    int   = 0
    error:         Optional[str] = None
    embeddings:    list[np.ndarray] = field(default_factory=list)
    quality_score: float = 0.0
    pose_yaw:      Optional[float] = None
    pose_pitch:    Optional[float] = None



@dataclass
class PersonRecord:
    id:             int
    name:           str
    embedding_centroids: list[np.ndarray] = field(default_factory=list)
    sample_count:   int = 0
    custom_threshold: Optional[float] = None
    dynamic_threshold: Optional[float] = None
    dynamic_cluster_thresholds: Optional[dict[int, float]] = None


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

class FaceEngine:
    """Wraps InsightFace FaceAnalysis for detection + recognition."""

    MODEL_VERSION_TAG = "bgr-v1"
    SUPPORTED_EXT: frozenset[str] = frozenset({
        ".jpg", ".jpeg", ".png", ".bmp",
        ".webp", ".tiff", ".tif",
        ".heic", ".heif",
        ".mp4", ".avi", ".mov", ".mkv", ".flv",
    })

    def __init__(self, backend: str = "directml", threshold: float = 0.50, device_id: int = 0) -> None:
        self.backend   = backend
        self.threshold = threshold
        self.device_id = device_id
        self._app      = None
        self._active_backend: str = backend
        self.adaptive_video: bool = False

    # ------------------------------------------------------------------
    # Initialisation
    # ------------------------------------------------------------------

    def initialize(self) -> str:
        """Load InsightFace model. Returns the backend that succeeded."""
        providers = self._build_providers(self.backend)
        for attempt_providers in [
            providers,
            ["CPUExecutionProvider"],
        ]:
            try:
                self._app = self._load_model(attempt_providers, self.device_id)
                self._active_backend = (
                    attempt_providers[0].replace("ExecutionProvider", "").lower()
                )
                logger.info(
                    "FaceEngine ready | backend=%s providers=%s device_id=%d",
                    self._active_backend,
                    attempt_providers,
                    self.device_id,
                )
                return self._active_backend
            except Exception as exc:
                logger.warning("Backend %s failed: %s", attempt_providers, exc)

        raise RuntimeError("All FaceEngine backends failed.")

    def _load_model(self, providers: list[str], device_id: int = 0):
        from insightface.app import FaceAnalysis  # lazy import
        model_dir = str(Path.home() / ".insightface")
        
        provider_options = None
        if "DmlExecutionProvider" in providers:
            provider_options = [{"device_id": str(device_id)}, {}]
            
        app = FaceAnalysis(
            name="buffalo_l",
            root=model_dir,
            providers=providers,
            provider_options=provider_options,
        )
        app.prepare(ctx_id=0, det_size=(640, 640))
        return app

    def _build_providers(self, backend: str) -> list[str]:
        mapping = {
            "directml": ["DmlExecutionProvider", "CPUExecutionProvider"],
            "openvino": ["OpenVINOExecutionProvider", "CPUExecutionProvider"],
            "cpu":      ["CPUExecutionProvider"],
        }
        return mapping.get(backend, ["CPUExecutionProvider"])

    # ------------------------------------------------------------------
    # Image analysis
    # ------------------------------------------------------------------

    def detect_faces(self, image_bgr: np.ndarray) -> list:
        """Detect faces from an OpenCV BGR image without channel conversion."""
        if self._app is None:
            raise RuntimeError("Call initialize() first.")
        return self._app.get(image_bgr)

    def analyze_image(self, img_path: str | Path) -> FaceResult:
        """Detect faces and return embedding of the largest face."""
        if self._app is None:
            raise RuntimeError("Call initialize() first.")

        p = Path(img_path)
        if p.suffix.lower() not in self.SUPPORTED_EXT:
            return FaceResult(has_face=False)

        if not p.exists():
            return FaceResult(has_face=False, error=f"Not found: {p}")

        try:
            import cv2

            if p.suffix.lower() in {".mp4", ".avi", ".mov", ".mkv", ".flv"}:
                return self.analyze_video(p)

            if p.suffix.lower() in {".heic", ".heif"}:
                try:
                    from PIL import Image
                    from pillow_heif import register_heif_opener
                    register_heif_opener()

                    pil_img = Image.open(str(p))
                    rgb = np.array(pil_img.convert("RGB"))
                    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
                    del rgb
                except ImportError:
                    return FaceResult(has_face=False, error="pillow-heif library is required for HEIC/HEIF images")
            else:
                nparr = np.fromfile(str(p), dtype=np.uint8)
                bgr = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
                del nparr
                if bgr is None:
                    return FaceResult(has_face=False, error="cv2 could not read image")

            faces = self.detect_faces(bgr)
            del bgr
            if not faces:
                return FaceResult(has_face=False, face_count=0)

            # Largest face by bounding-box area
            primary = max(faces, key=lambda f: self._area(f.bbox))

            return FaceResult(
                has_face=True,
                embedding=primary.embedding,
                bbox=tuple(map(int, primary.bbox)),
                det_score=float(primary.det_score),
                face_count=len(faces),
                embeddings=[f.embedding for f in faces],
            )
        except Exception as exc:
            logger.error("analyze_image error for %s: %s", p, exc)
            return FaceResult(has_face=False, error=str(exc))

    @staticmethod
    def _area(bbox) -> float:
        x1, y1, x2, y2 = bbox
        return abs(x2 - x1) * abs(y2 - y1)

    # ------------------------------------------------------------------
    # Matching
    # ------------------------------------------------------------------

    def cosine_sim(self, a: np.ndarray, b: np.ndarray) -> float:
        na, nb = np.linalg.norm(a), np.linalg.norm(b)
        if na == 0 or nb == 0:
            return 0.0
        return float(np.dot(a, b) / (na * nb))

    def match(self, embedding: np.ndarray,
              persons: list[PersonRecord]) -> tuple[Optional[PersonRecord], float]:
        """Return best matching PersonRecord and cosine similarity score, taking per-person thresholds into account."""
        # Keep track of person and the centroid's index within their own list of centroids
        centroids_list = []
        person_centroid_mapping = [] # list of (person_record, centroid_index)
        
        for p in persons:
            if not p.embedding_centroids:
                continue
            for c_idx, c in enumerate(p.embedding_centroids):
                centroids_list.append(c)
                person_centroid_mapping.append((p, c_idx))
                
        if not centroids_list:
            return None, 0.0
            
        centroids_arr = np.array(centroids_list, dtype=np.float32)
        
        # Calculate norm for input embedding
        norm_emb = np.linalg.norm(embedding)
        if norm_emb == 0:
            return None, 0.0
        normalized_emb = embedding / norm_emb
        
        # Calculate norms for all centroids
        norms = np.linalg.norm(centroids_arr, axis=1, keepdims=True)
        # Avoid division by zero
        normalized_centroids = np.where(norms > 0, centroids_arr / norms, 0.0)
        
        # Vectorized dot product for cosine similarity
        scores = np.dot(normalized_centroids, normalized_emb)
        
        # Find matching candidates that pass their individual/cluster threshold
        valid_matches = [] # list of (person, score)
        for idx, score in enumerate(scores):
            p, c_idx = person_centroid_mapping[idx]
            
            # 1. Prioritize manual custom threshold if set
            if p.custom_threshold is not None:
                t = p.custom_threshold
            # 2. Check cluster-specific dynamic threshold
            elif p.dynamic_cluster_thresholds and c_idx in p.dynamic_cluster_thresholds:
                t = p.dynamic_cluster_thresholds[c_idx]
            # 3. Fallback to person-level dynamic threshold
            elif p.dynamic_threshold is not None:
                t = p.dynamic_threshold
            # 4. Global default threshold
            else:
                t = self.threshold
                
            if score >= t:
                valid_matches.append((p, float(score)))
                
        if not valid_matches:
            return None, 0.0
            
        # Pick the one with the highest score
        best_person, best_score = max(valid_matches, key=lambda x: x[1])
        return best_person, best_score

    # ------------------------------------------------------------------
    # Embedding helpers
    # ------------------------------------------------------------------

    @staticmethod
    def update_mean(current_mean: Optional[np.ndarray],
                    count: int,
                    new_vec: np.ndarray) -> np.ndarray:
        """Online running average of face embeddings."""
        if current_mean is None or count == 0:
            return new_vec.copy()
        return (current_mean * count + new_vec) / (count + 1)

    @staticmethod
    def embedding_to_json(vec: np.ndarray) -> str:
        return json.dumps(vec.tolist())

    @staticmethod
    def embedding_from_json(s: str | None) -> Optional[np.ndarray]:
        if not s:
            return None
        return np.array(json.loads(s), dtype=np.float32)

    @staticmethod
    def centroids_to_json(centroids: list[np.ndarray]) -> str:
        return json.dumps([c.tolist() for c in centroids])

    @staticmethod
    def centroids_from_json(s: str | None) -> list[np.ndarray]:
        if not s:
            return []
        try:
            lst = json.loads(s)
            return [np.array(item, dtype=np.float32) for item in lst]
        except Exception:
            return []

    def cluster_embeddings(self, embeddings: list[np.ndarray], threshold: float = 0.75) -> list[np.ndarray]:
        """Group embeddings using Hierarchical Agglomerative Clustering based on cosine similarity."""
        if not embeddings:
            return []
        
        embs = np.array(embeddings, dtype=np.float32)
        norms = np.linalg.norm(embs, axis=1, keepdims=True)
        # Normalize vectors for fast cosine similarity via dot product
        centroids = np.where(norms > 0, embs / norms, 0.0)
        clusters = [[i] for i in range(len(embeddings))]
        
        while len(centroids) > 1:
            # Pairwise cosine similarity matrix
            sim = np.dot(centroids, centroids.T)
            np.fill_diagonal(sim, -2.0) # avoid matching a cluster with itself
            
            max_idx = np.argmax(sim)
            i, j = np.unravel_index(max_idx, sim.shape)
            best_sim = sim[i, j]
            
            if best_sim >= threshold:
                # Merge j into i (indices are indices of original embeddings list)
                clusters[i].extend(clusters[j])
                
                # Recalculate normalized centroid for cluster i
                new_centroid = np.mean([embeddings[idx] for idx in clusters[i]], axis=0)
                norm = np.linalg.norm(new_centroid)
                centroids[i] = new_centroid / norm if norm > 0 else new_centroid
                
                # Remove centroid and cluster at index j (which is distinct from i)
                centroids = np.delete(centroids, j, axis=0)
                clusters.pop(j)
            else:
                break
                
        return [np.mean([embeddings[idx] for idx in c], axis=0) for c in clusters]

    def benchmark(self, iterations: int = 10) -> tuple[float, bool]:
        """Runs dummy face detection inference and returns (avg_latency_ms, is_gpu)."""
        import time
        if self._app is None:
            return 0.0, False

        # Construct a dummy black image (640x640x3 RGB)
        dummy_img = np.zeros((640, 640, 3), dtype=np.uint8)

        # Warm up (ONNX Runtime and drivers compile the model on the first runs)
        for _ in range(3):
            self.detect_faces(dummy_img)

        # Measure average speed over iterations
        start = time.perf_counter()
        for _ in range(iterations):
            self.detect_faces(dummy_img)
        end = time.perf_counter()

        avg_latency = ((end - start) / iterations) * 1000.0
        
        # Determine if GPU is active based on active provider and reasonable latency.
        # Laptop GPUs might have PCIe overhead resulting in ~35-48ms latency,
        # but it is still running on GPU (CPU takes > 55ms).
        is_gpu = False
        if self._app and 'detection' in self._app.models:
            provs = self._app.models['detection'].session.get_providers()
            if provs and provs[0] == 'DmlExecutionProvider' and avg_latency < 55.0:
                is_gpu = True

        return avg_latency, is_gpu

    def sample_adaptive_keyframes(
        self,
        cap,
        total_frames: int,
        fps: float = 25.0,
        max_frames: int = 20,
    ) -> list[int]:
        """Adaptively select keyframes by detecting scene changes (MAD) and prioritizing sharp frames.

        1. Previews frames at ~2 Hz (every ~0.5s) using downsampled grayscale thumbnails (160x120).
        2. Detects shot boundaries / sudden transitions where Mean Absolute Difference > 25.0.
        3. Enforces baseline cadence (at least 1 keyframe every 3.0s).
        4. In the local neighborhood of scene cuts, selects the sharpest frame (highest Laplacian variance).
        5. Always includes early stable frame and late stable frame, capped at max_frames.
        """
        import cv2

        if total_frames <= max_frames:
            return list(range(total_frames))

        effective_fps = float(fps) if fps and fps > 0 else 25.0
        step = max(1, int(effective_fps * 0.5))  # ~0.5s per step
        cadence_step = max(step, int(effective_fps * 3.0))  # ~3.0s max interval

        preview_data = []  # list of (pos, mad_diff, sharpness)
        prev_gray = None

        curr_pos = 0
        while curr_pos < total_frames:
            cap.set(cv2.CAP_PROP_POS_FRAMES, curr_pos)
            ret, frame = cap.read()
            if not ret or frame is None:
                break
            # Thumbnail 160x120 for fast difference computation
            thumb = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (160, 120))
            sharpness = float(cv2.Laplacian(thumb, cv2.CV_64F).var())
            if prev_gray is not None:
                diff = float(np.mean(np.abs(thumb.astype(np.float32) - prev_gray.astype(np.float32))))
            else:
                diff = 0.0
            prev_gray = thumb
            preview_data.append((curr_pos, diff, sharpness))
            curr_pos += step

        if not preview_data:
            ratios = [0.02, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 0.98]
            return [min(total_frames - 1, int(total_frames * r)) for r in ratios]

        # 1. Essential anchors: start (~2%) and end (~98%)
        start_anchor = max(0, min(total_frames - 1, int(total_frames * 0.02)))
        end_anchor = max(0, min(total_frames - 1, int(total_frames * 0.98)))
        selected = {start_anchor, end_anchor}

        # 2. Scene changes: positions where diff > 25.0
        scene_candidates = [item for item in preview_data if item[1] > 25.0]
        scene_candidates.sort(key=lambda x: x[1], reverse=True)

        for pos, diff, _sharp in scene_candidates:
            if len(selected) >= max_frames:
                break
            selected.add(pos)

        # 3. Cadence enforcement: ensure no gap exceeds cadence_step
        last_k = 0
        for item in preview_data:
            pos = item[0]
            if len(selected) >= max_frames:
                break
            if pos - last_k >= cadence_step:
                selected.add(pos)
                last_k = pos
            elif pos in selected:
                last_k = pos

        # 4. If we still have budget under max_frames, pick highest sharpness frames
        if len(selected) < max_frames:
            by_sharpness = sorted(preview_data, key=lambda x: x[2], reverse=True)
            for pos, _diff, _sharp in by_sharpness:
                if len(selected) >= max_frames:
                    break
                selected.add(pos)

        return sorted(list(selected))

    def analyze_video_faces(
        self,
        video_path: Path,
        sample_ratios: list[float] | None = None,
        cosine_threshold: float = 0.35,
        min_quality: float = 0.30,
        adaptive: bool = False,
        max_sampled_frames: int = 20,
    ) -> list[FaceResult]:
        """Scan frames and return one high-quality representative FaceResult per identity."""
        import cv2
        from facevault.core.exemplars import cosine_distance
        from facevault.core.quality import calculate_quality_score

        cap = cv2.VideoCapture(str(video_path))
        if not cap.isOpened():
            return [FaceResult(has_face=False, error="Could not open video file")]

        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        if total_frames <= 0:
            cap.release()
            return [FaceResult(has_face=False, error="Video has no frames")]

        use_adaptive = adaptive or getattr(self, "adaptive_video", False)
        if sample_ratios is not None:
            frame_indices = [int(total_frames * r) for r in sample_ratios]
        elif use_adaptive:
            fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
            frame_indices = self.sample_adaptive_keyframes(
                cap, total_frames, fps=fps, max_frames=max_sampled_frames
            )
        else:
            ratios = [0.02, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 0.98]
            frame_indices = [int(total_frames * r) for r in ratios]

        candidates = []
        try:
            for idx in frame_indices:
                cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                ret, frame = cap.read()
                if not ret or frame is None:
                    continue

                faces = self.detect_faces(frame)
                if not faces:
                    continue

                for f in faces:
                    if getattr(f, "embedding", None) is None:
                        continue
                    pitch_val = None
                    yaw_val = None
                    pose_tuple = None
                    if hasattr(f, "pose") and f.pose is not None and len(f.pose) >= 2:
                        pitch_val = float(f.pose[0])
                        yaw_val = float(f.pose[1])
                        pose_tuple = (yaw_val, pitch_val)

                    q_score = calculate_quality_score(frame, f.bbox, pose_tuple)
                    if q_score < min_quality:
                        continue

                    x1, y1, x2, y2 = map(int, f.bbox)
                    area = max(0, x2 - x1) * max(0, y2 - y1)
                    candidates.append({
                        "detection": f,
                        "embedding": np.asarray(f.embedding, dtype=np.float32),
                        "bbox": (x1, y1, x2, y2),
                        "det_score": float(f.det_score),
                        "quality_score": float(q_score),
                        "pose_pitch": pitch_val,
                        "pose_yaw": yaw_val,
                        "area": area,
                    })
        finally:
            cap.release()

        if not candidates:
            return [FaceResult(has_face=False, face_count=0)]

        # Group candidates by cosine distance <= cosine_threshold
        groups: list[list[dict]] = []
        for cand in candidates:
            assigned_group = None
            min_dist = float("inf")
            for group in groups:
                d = min(cosine_distance(cand["embedding"], member["embedding"]) for member in group)
                if d <= cosine_threshold and d < min_dist:
                    min_dist = d
                    assigned_group = group
            if assigned_group is not None:
                assigned_group.append(cand)
            else:
                groups.append([cand])

        results = []
        for group in groups:
            rep = max(group, key=lambda c: (c["quality_score"], c["area"]))
            results.append(
                FaceResult(
                    has_face=True,
                    embedding=rep["embedding"],
                    bbox=rep["bbox"],
                    det_score=rep["det_score"],
                    face_count=len(group),
                    quality_score=rep["quality_score"],
                    pose_yaw=rep["pose_yaw"],
                    pose_pitch=rep["pose_pitch"],
                    embeddings=[c["embedding"] for c in group],
                )
            )

        return results

    def analyze_video(self, video_path: Path) -> FaceResult:
        """Compatibility wrapper returning the best item from analyze_video_faces()."""
        results = self.analyze_video_faces(video_path)
        if not results:
            return FaceResult(has_face=False, face_count=0)
        valid = [r for r in results if r.has_face and r.embedding is not None]
        if not valid:
            return results[0]
        return max(valid, key=lambda r: (r.quality_score, self._area(r.bbox) if r.bbox else 0))

    def analyze_video_multiple_faces(self, video_path: Path) -> list[np.ndarray]:
        """Scan 11 frames at 1%, 10%, 20%, ..., 99% and return all detected face embeddings."""
        import cv2
        cap = cv2.VideoCapture(str(video_path))
        if not cap.isOpened():
            return []

        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        if total_frames <= 0:
            cap.release()
            return []

        ratios = [0.01, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 0.99]
        frame_indices = [int(total_frames * r) for r in ratios]
        
        embeddings = []
        try:
            for idx in frame_indices:
                cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                ret, frame = cap.read()
                if not ret or frame is None:
                    continue
                
                faces = self.detect_faces(frame)
                if faces:
                    for f in faces:
                        embeddings.append(f.embedding)
        finally:
            cap.release()
        return embeddings
