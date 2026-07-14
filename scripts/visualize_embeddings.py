"""
visualize_embeddings.py
═══════════════════════
Visualize face embedding clusters from FaceVault database.

Pipeline:
  PersonSample.embedding (512-dim)
      → UMAP (2D) hoặc t-SNE nếu UMAP không có
      → Plotly interactive scatter

Mỗi điểm = 1 ảnh sample của 1 người
Mỗi màu  = 1 người
Hover     = tên người + đường dẫn ảnh

Chạy:
  python scripts/visualize_embeddings.py
  python scripts/visualize_embeddings.py --method tsne
  python scripts/visualize_embeddings.py --method pca
  python scripts/visualize_embeddings.py --person "Alice" "Bob"   # chỉ xem một số người
  python scripts/visualize_embeddings.py --top 15                  # top 15 người có nhiều sample nhất
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import webbrowser
from pathlib import Path

import numpy as np

# Force UTF-8 on Windows
if hasattr(sys.stdout, "buffer") and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")


# ─────────────────────────────────────────────
# DB setup  (dùng engine của dự án)
# ─────────────────────────────────────────────
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from facevault.db.models import Person, PersonSample

# Search for DB in the same locations the app uses
def _find_db() -> Path:
    candidates = [
        Path.home() / ".facevault" / "facevault.db",   # default app location
        PROJECT_ROOT / "facevault.db",
        PROJECT_ROOT / "data" / "facevault.db",
    ]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]  # will trigger error message later

DB_PATH = _find_db()


def load_embeddings(
    session,
    person_filter: list[str] | None,
    top_n: int | None,
) -> tuple[np.ndarray, list[str], list[str]]:
    """
    Trả về:
      - embeddings  : ndarray (N, 512)
      - labels      : list[str] tên người (độ dài N)
      - hover_texts : list[str] tooltip khi hover
    """
    from facevault.db.models import Person, Photo, Face, Embedding, Subcluster, SubclusterMember

    query = (
        session.query(Embedding.vector, Person.display_name, Photo.file_path)
        .join(Face, Embedding.embedding_id == Face.embedding_id)
        .join(Photo, Face.photo_id == Photo.photo_id)
        .join(SubclusterMember, Face.face_id == SubclusterMember.face_id)
        .join(Subcluster, SubclusterMember.subcluster_id == Subcluster.subcluster_id)
        .join(Person, Subcluster.person_id == Person.person_id)
        .filter(Person.status != 'deleted')
    )

    if person_filter:
        query = query.filter(Person.display_name.in_(person_filter))

    rows = query.all()

    if not rows:
        print("[ERR] Không có sample nào trong DB. Hãy chạy sync trước.")
        sys.exit(1)

    # Nếu top_n: giữ N người có nhiều sample nhất
    if top_n:
        from collections import Counter
        counts = Counter(r[1] for r in rows)
        top_names = {name for name, _ in counts.most_common(top_n)}
        rows = [r for r in rows if r[1] in top_names]

    embeddings = []
    labels = []
    hover_texts = []

    for vec_bytes, name, file_path in rows:
        try:
            vec = np.frombuffer(vec_bytes, dtype=np.float32)
            if vec.shape[0] != 512:
                continue
            embeddings.append(vec)
            labels.append(name)
            fname = Path(file_path).name
            hover_texts.append(f"<b>{name}</b><br>{fname}")
        except Exception:
            continue

    if not embeddings:
        print("[ERR] Không parse được embedding nào.")
        sys.exit(1)

    print(f"[INFO] Loaded {len(embeddings)} samples từ {len(set(labels))} người.")
    return np.array(embeddings, dtype=np.float32), labels, hover_texts


# ─────────────────────────────────────────────
# Dimensionality reduction
# ─────────────────────────────────────────────
def reduce_dims(embeddings: np.ndarray, method: str) -> np.ndarray:
    """Giảm từ 512D → 2D."""
    n = len(embeddings)

    if method == "umap":
        try:
            import umap
            # n_neighbors: số láng giềng xét khi xây đồ thị → ảnh hưởng độ mịn cụm
            # min_dist: khoảng cách tối thiểu giữa các điểm trong 2D
            # metric: cosine phù hợp với face embedding đã L2-norm
            n_neighbors = min(15, n - 1)
            reducer = umap.UMAP(
                n_components=2,
                n_neighbors=n_neighbors,
                min_dist=0.1,
                metric="cosine",
                random_state=42,
                verbose=False,
            )
            print("[INFO] Đang chạy UMAP...")
            return reducer.fit_transform(embeddings)
        except ImportError:
            print("[WARN] umap-learn chưa cài, fallback sang t-SNE...")
            method = "tsne"

    if method == "tsne":
        from sklearn.manifold import TSNE
        # perplexity: tương tự n_neighbors trong UMAP
        # Nên từ 5–50, không vượt quá n//3
        perplexity = min(30, max(5, n // 3))
        print(f"[INFO] Đang chạy t-SNE (perplexity={perplexity})...")
        tsne = TSNE(
            n_components=2,
            perplexity=perplexity,
            n_iter=1000,
            metric="cosine",
            random_state=42,
            verbose=1,
        )
        return tsne.fit_transform(embeddings)

    if method == "pca":
        from sklearn.decomposition import PCA
        print("[INFO] Đang chạy PCA...")
        pca = PCA(n_components=2, random_state=42)
        return pca.fit_transform(embeddings)

    raise ValueError(f"Unknown method: {method}")


# ─────────────────────────────────────────────
# Tính centroids (điểm trung bình mỗi cụm)
# ─────────────────────────────────────────────
def compute_centroids(
    coords_2d: np.ndarray,
    labels: list[str],
) -> dict[str, tuple[float, float]]:
    """Trả về {tên_người: (x_centroid, y_centroid)}."""
    from collections import defaultdict
    groups: dict[str, list] = defaultdict(list)
    for coord, label in zip(coords_2d, labels):
        groups[label].append(coord)
    return {
        name: (
            float(np.mean([c[0] for c in coords])),
            float(np.mean([c[1] for c in coords])),
        )
        for name, coords in groups.items()
    }


# ─────────────────────────────────────────────
# Vẽ với Plotly
# ─────────────────────────────────────────────
def plot(
    coords_2d: np.ndarray,
    labels: list[str],
    hover_texts: list[str],
    method: str,
    output_path: Path,
) -> None:
    import plotly.graph_objects as go
    import plotly.express as px

    unique_persons = sorted(set(labels))
    n_persons = len(unique_persons)

    # Palette màu rõ ràng, tách biệt
    palette = px.colors.qualitative.Dark24 + px.colors.qualitative.Light24
    color_map = {name: palette[i % len(palette)] for i, name in enumerate(unique_persons)}

    centroids = compute_centroids(coords_2d, labels)

    fig = go.Figure()

    # 1 trace mỗi người → legend riêng, có thể bật/tắt
    for name in unique_persons:
        mask = [l == name for l in labels]
        xs = coords_2d[mask, 0]
        ys = coords_2d[mask, 1]
        htexts = [h for h, m in zip(hover_texts, mask) if m]
        sample_count = int(mask.count(True))

        fig.add_trace(go.Scatter(
            x=xs,
            y=ys,
            mode="markers",
            name=f"{name} ({sample_count})",
            marker=dict(
                color=color_map[name],
                size=9,
                opacity=0.80,
                line=dict(width=0.5, color="white"),
            ),
            text=htexts,
            hovertemplate="%{text}<extra></extra>",
        ))

    # Nhãn tên người ở centroid
    cx = [centroids[name][0] for name in unique_persons]
    cy = [centroids[name][1] for name in unique_persons]
    fig.add_trace(go.Scatter(
        x=cx, y=cy,
        mode="text",
        text=unique_persons,
        textfont=dict(size=11, color="white"),
        textposition="top center",
        showlegend=False,
        hoverinfo="skip",
    ))

    method_label = {"umap": "UMAP", "tsne": "t-SNE", "pca": "PCA"}[method]
    fig.update_layout(
        title=dict(
            text=f"Face Embedding Clusters — {method_label}  ({n_persons} người, {len(labels)} samples)",
            font=dict(size=18, color="white"),
            x=0.5,
        ),
        paper_bgcolor="#0f1117",
        plot_bgcolor="#1a1d27",
        font=dict(color="#c9d1d9"),
        xaxis=dict(showgrid=False, zeroline=False, showticklabels=False, title=""),
        yaxis=dict(showgrid=False, zeroline=False, showticklabels=False, title=""),
        legend=dict(
            title="Người (click để ẩn/hiện)",
            bgcolor="rgba(0,0,0,0.4)",
            bordercolor="#444",
            borderwidth=1,
            font=dict(size=11),
            itemclick="toggle",
            itemdoubleclick="toggleothers",  # double-click = chỉ xem người đó
        ),
        margin=dict(l=20, r=20, t=60, b=20),
        hovermode="closest",
    )

    # Vùng nền mỗi cụm (ellipse) — giúp thấy rõ ranh giới
    _add_cluster_ellipses(fig, coords_2d, labels, color_map)

    fig.write_html(str(output_path), include_plotlyjs="cdn")
    print(f"[OK] Chart saved: {output_path}")


def _add_cluster_ellipses(
    fig,
    coords: np.ndarray,
    labels: list[str],
    color_map: dict[str, str],
) -> None:
    """Vẽ hình ellipse bao quanh mỗi cụm (±1 std)."""
    import plotly.graph_objects as go
    from collections import defaultdict

    groups: dict[str, list] = defaultdict(list)
    for coord, label in zip(coords, labels):
        groups[label].append(coord)

    for name, pts in groups.items():
        if len(pts) < 3:
            continue
        arr = np.array(pts)
        mx, my = arr[:, 0].mean(), arr[:, 1].mean()
        sx, sy = arr[:, 0].std(), arr[:, 1].std()

        t = np.linspace(0, 2 * np.pi, 60)
        ex = mx + 1.5 * sx * np.cos(t)
        ey = my + 1.5 * sy * np.sin(t)

        hex_color = color_map[name].lstrip("#")
        r, g, b = int(hex_color[0:2], 16), int(hex_color[2:4], 16), int(hex_color[4:6], 16)

        fig.add_trace(go.Scatter(
            x=ex, y=ey,
            mode="lines",
            line=dict(color=f"rgba({r},{g},{b},0.35)", width=1.5, dash="dot"),
            fill="toself",
            fillcolor=f"rgba({r},{g},{b},0.06)",
            showlegend=False,
            hoverinfo="skip",
        ))


# ─────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────
def main() -> None:
    parser = argparse.ArgumentParser(description="Visualize FaceVault face embeddings")
    parser.add_argument("--method", choices=["umap", "tsne", "pca"], default="umap")
    parser.add_argument("--person", nargs="*", help="Chỉ hiện những người này")
    parser.add_argument("--top", type=int, default=None, help="Top N người nhiều sample nhất")
    parser.add_argument("--out", type=Path,
                        default=Path.home() / "Downloads" / "facevault_clusters.html",
                        help="Đường dẫn file HTML output")
    args = parser.parse_args()

    if not DB_PATH.exists():
        print(f"[ERR] DB not found: {DB_PATH}")
        print("      Try running sync first, or pass --db /path/to/facevault.db")
        sys.exit(1)

    engine = create_engine(f"sqlite:///{DB_PATH}", connect_args={"check_same_thread": False})
    Session = sessionmaker(bind=engine)
    session = Session()

    try:
        embeddings, labels, hover_texts = load_embeddings(
            session, args.person, args.top
        )
    finally:
        session.close()

    coords_2d = reduce_dims(embeddings, args.method)
    plot(coords_2d, labels, hover_texts, args.method, args.out)

    webbrowser.open(str(args.out))
    import time
    time.sleep(2)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        import traceback
        traceback.print_exc()
        input("\n[ERR] An error occurred. Press Enter to exit...")
