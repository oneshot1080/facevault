"""
visualize_sphere.py
═══════════════════
Visualize face embeddings on a 3D unit sphere — như bản đồ thiên cầu.

Lý thuyết:
  - ArcFace/InsightFace L2-normalize embedding → mọi vector nằm trên
    hypersphere 512D (||e|| = 1)
  - Cosine similarity = dot product = cos(góc giữa 2 vector)
  - Chiếu 512D → 3D rồi L2-normalize lại → giữ nguyên cấu trúc góc

Hiển thị 2 lớp cụm:
  [Cụm lớn]   = một người  → màu riêng, centroid có nhãn nổi bật
  [Cụm nhỏ]   = một góc mặt / expression của người đó
                (phát hiện bằng mini k-means trong mỗi người)

Chạy:
  python scripts/visualize_sphere.py
  python scripts/visualize_sphere.py --top 15
  python scripts/visualize_sphere.py --person "Alice" "Bob"
  python scripts/visualize_sphere.py --subclusters 4   # số cụm nhỏ mỗi người
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import webbrowser
from collections import defaultdict
from pathlib import Path

import numpy as np

# Force UTF-8 on Windows
if hasattr(sys.stdout, "buffer") and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

# ─────────────────────────────────────────────────────────────
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from facevault.db.models import Person, PersonSample


def _find_db() -> Path:
    for c in [
        Path.home() / ".facevault" / "facevault.db",
        PROJECT_ROOT / "facevault.db",
    ]:
        if c.exists():
            return c
    return Path.home() / ".facevault" / "facevault.db"


# ─────────────────────────────────────────────────────────────
# 1. Load data
# ─────────────────────────────────────────────────────────────
def load_data(session, person_filter, top_n):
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
        print("[ERR] No samples found.")
        sys.exit(1)

    if top_n:
        from collections import Counter
        counts = Counter(r[1] for r in rows)
        keep = {n for n, _ in counts.most_common(top_n)}
        rows = [r for r in rows if r[1] in keep]

    embs, names, paths = [], [], []
    for vec_bytes, name, file_path in rows:
        try:
            v = np.frombuffer(vec_bytes, dtype=np.float32)
            if v.shape[0] != 512:
                continue
            embs.append(v)
            names.append(name)
            paths.append(Path(file_path).name)
        except Exception:
            continue

    print(f"[INFO] {len(embs)} samples / {len(set(names))} people")
    return np.array(embs, dtype=np.float32), names, paths


# ─────────────────────────────────────────────────────────────
# 2. Project 512D → unit 3-sphere
#    Strategy: UMAP 512D→3D (cosine) then L2-normalize
# ─────────────────────────────────────────────────────────────
def to_sphere_3d(embs: np.ndarray) -> np.ndarray:
    import umap
    n = len(embs)
    n_neighbors = min(15, n - 1)
    reducer = umap.UMAP(
        n_components=3,
        n_neighbors=n_neighbors,
        min_dist=0.05,      # compact clusters → cụm nét hơn
        metric="cosine",
        spread=1.5,         # tăng spread → các cụm cách xa nhau hơn
        random_state=42,
        verbose=False,
    )
    print("[INFO] Running UMAP 512D→3D...")
    coords3d = reducer.fit_transform(embs)

    # L2-normalize → chiếu lên mặt cầu đơn vị
    norms = np.linalg.norm(coords3d, axis=1, keepdims=True)
    norms = np.where(norms < 1e-8, 1.0, norms)
    sphere = coords3d / norms
    print("[INFO] Projected onto unit sphere.")
    return sphere


# ─────────────────────────────────────────────────────────────
# 3. Detect sub-clusters (micro: góc mặt / expression)
#    Mini k-means on each person's 512D embeddings
# ─────────────────────────────────────────────────────────────
def detect_subclusters(embs: np.ndarray, names: list[str], k: int) -> list[int]:
    """
    Gán nhãn cụm nhỏ (0..k-1) cho mỗi sample.
    Mỗi người được cluster độc lập → nhãn per-person (0,1,2…)
    """
    from sklearn.cluster import KMeans

    sub_labels = [0] * len(embs)
    person_indices: dict[str, list[int]] = defaultdict(list)
    for i, name in enumerate(names):
        person_indices[name].append(i)

    for name, idxs in person_indices.items():
        if len(idxs) < 2:
            continue
        k_actual = min(k, len(idxs))
        vecs = embs[idxs]
        km = KMeans(n_clusters=k_actual, random_state=42, n_init=5)
        labels = km.fit_predict(vecs)
        for local_i, global_i in enumerate(idxs):
            sub_labels[global_i] = int(labels[local_i])

    return sub_labels


# ─────────────────────────────────────────────────────────────
# 4. Sphere surface geometry (wireframe)
# ─────────────────────────────────────────────────────────────
def make_sphere_mesh(r: float = 1.0, n: int = 60):
    u = np.linspace(0, 2 * np.pi, n)
    v = np.linspace(0, np.pi, n)
    x = r * np.outer(np.cos(u), np.sin(v))
    y = r * np.outer(np.sin(u), np.sin(v))
    z = r * np.outer(np.ones(n), np.cos(v))
    return x, y, z


# ─────────────────────────────────────────────────────────────
# 5. Plot
# ─────────────────────────────────────────────────────────────
def plot(
    sphere_coords: np.ndarray,
    names: list[str],
    paths: list[str],
    sub_labels: list[int],
    n_subclusters: int,
    output_path: Path,
) -> None:
    import plotly.graph_objects as go
    import plotly.express as px

    unique_persons = sorted(set(names))
    n_persons = len(unique_persons)

    # Palette per person
    palette = px.colors.qualitative.Dark24 + px.colors.qualitative.Light24
    color_map = {name: palette[i % len(palette)] for i, name in enumerate(unique_persons)}

    def hex_to_rgba(hexcol: str, alpha: float) -> str:
        h = hexcol.lstrip("#")
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        return f"rgba({r},{g},{b},{alpha})"

    fig = go.Figure()

    # ── Sphere surface (ghost transparent) ──────────────────────
    sx, sy, sz = make_sphere_mesh(r=1.0)
    fig.add_trace(go.Surface(
        x=sx, y=sy, z=sz,
        opacity=0.04,
        colorscale=[[0, "#1e3a5f"], [1, "#1e3a5f"]],
        showscale=False,
        hoverinfo="skip",
        name="sphere",
        lighting=dict(ambient=0.8, diffuse=0.5),
    ))

    # ── Latitude/longitude grid lines ───────────────────────────
    for lat_deg in range(-75, 90, 30):
        lat = np.radians(lat_deg)
        lon = np.linspace(0, 2 * np.pi, 120)
        fig.add_trace(go.Scatter3d(
            x=np.cos(lat) * np.cos(lon),
            y=np.cos(lat) * np.sin(lon),
            z=np.full_like(lon, np.sin(lat)),
            mode="lines",
            line=dict(color="rgba(100,130,180,0.12)", width=1),
            showlegend=False, hoverinfo="skip",
        ))
    for lon_deg in range(0, 360, 30):
        lon = np.radians(lon_deg)
        lat = np.linspace(-np.pi / 2, np.pi / 2, 60)
        fig.add_trace(go.Scatter3d(
            x=np.cos(lat) * np.cos(lon),
            y=np.cos(lat) * np.sin(lon),
            z=np.sin(lat),
            mode="lines",
            line=dict(color="rgba(100,130,180,0.12)", width=1),
            showlegend=False, hoverinfo="skip",
        ))

    # ── Per-person traces ────────────────────────────────────────
    for name in unique_persons:
        mask = [l == name for l in names]
        idxs = [i for i, m in enumerate(mask) if m]
        xs = sphere_coords[idxs, 0]
        ys = sphere_coords[idxs, 1]
        zs = sphere_coords[idxs, 2]
        subs = [sub_labels[i] for i in idxs]
        ps = [paths[i] for i in idxs]
        base_color = color_map[name]
        n_samples = len(idxs)

        # Marker size varies by sub-cluster — lớn hơn = centroid sub-cluster
        # Tính centroid của mỗi sub-cluster
        sub_centroids: dict[int, np.ndarray] = {}
        for k in set(subs):
            sub_idxs = [idxs[j] for j, s in enumerate(subs) if s == k]
            sub_centroids[k] = sphere_coords[sub_idxs].mean(axis=0)

        # Khoảng cách mỗi điểm đến centroid sub-cluster của nó
        dist_to_sub_center = []
        for j, (x_, y_, z_, s_) in enumerate(zip(xs, ys, zs, subs)):
            cen = sub_centroids[s_]
            d = np.linalg.norm(np.array([x_, y_, z_]) - cen)
            dist_to_sub_center.append(d)
        max_d = max(dist_to_sub_center) if dist_to_sub_center else 1

        # Màu nhạt/đậm theo sub-cluster
        sub_colors = []
        sub_symbols = ["circle", "diamond", "square", "cross", "x",
                       "circle-open", "diamond-open", "square-open"]
        marker_symbols = []
        for s in subs:
            frac = s / max(n_subclusters - 1, 1)
            sub_colors.append(frac)
            marker_symbols.append(sub_symbols[s % len(sub_symbols)])

        hover_texts = [
            f"<b>{name}</b><br>"
            f"File: {p}<br>"
            f"Sub-cluster (góc mặt): #{s}"
            for p, s in zip(ps, subs)
        ]

        fig.add_trace(go.Scatter3d(
            x=xs, y=ys, z=zs,
            mode="markers",
            name=f"{name} ({n_samples})",
            marker=dict(
                size=5,
                color=sub_colors,
                colorscale=[
                    [0.0, base_color],
                    [1.0, hex_to_rgba(base_color, 0.4)],
                ],
                opacity=0.85,
                symbol=[sub_symbols[s % len(sub_symbols)] for s in subs],
                line=dict(width=0.3, color="white"),
            ),
            text=hover_texts,
            hovertemplate="%{text}<extra></extra>",
        ))

        # ── Sub-cluster centroids (điểm lớn = trung tâm góc mặt) ──
        for sub_k, cen in sub_centroids.items():
            # Normalize centroid lên mặt cầu
            cen_n = cen / (np.linalg.norm(cen) + 1e-8)
            count_sub = sum(1 for s in subs if s == sub_k)
            fig.add_trace(go.Scatter3d(
                x=[cen_n[0]], y=[cen_n[1]], z=[cen_n[2]],
                mode="markers+text",
                name=f"  ↳ {name}·#{sub_k}",
                marker=dict(
                    size=10 + count_sub * 0.5,   # to hơn nếu có nhiều ảnh
                    color=base_color,
                    symbol="circle",
                    opacity=0.9,
                    line=dict(width=2, color="white"),
                ),
                text=[f"#{sub_k}"],
                textfont=dict(size=8, color="rgba(255,255,255,0.7)"),
                textposition="top center",
                showlegend=False,
                hovertemplate=(
                    f"<b>{name}</b> – góc mặt #{sub_k}<br>"
                    f"{count_sub} ảnh<extra></extra>"
                ),
            ))

    # ── Person macro-centroids (điểm rất lớn + tên người) ───────
    for name in unique_persons:
        mask = [l == name for l in names]
        idxs = [i for i, m in enumerate(mask) if m]
        cen = sphere_coords[idxs].mean(axis=0)
        cen_n = cen / (np.linalg.norm(cen) + 1e-8)
        # Đẩy nhãn ra ngoài mặt cầu một chút
        label_pos = cen_n * 1.18

        fig.add_trace(go.Scatter3d(
            x=[label_pos[0]], y=[label_pos[1]], z=[label_pos[2]],
            mode="text",
            text=[f"<b>{name}</b>"],
            textfont=dict(
                size=13,
                color=color_map[name],
                family="Inter, Arial, sans-serif",
            ),
            showlegend=False,
            hoverinfo="skip",
        ))

    # ── Great-circle arcs nối các sub-cluster centroids mỗi người ─
    for name in unique_persons:
        mask = [l == name for l in names]
        idxs = [i for i, m in enumerate(mask) if m]
        subs_person = list(set(sub_labels[i] for i in idxs))
        if len(subs_person) < 2:
            continue
        # Centroids sub-cluster trên sphere
        sub_cens = {}
        for k in subs_person:
            si = [idxs[j] for j, i in enumerate(idxs) if sub_labels[i] == k]
            c = sphere_coords[si].mean(axis=0)
            sub_cens[k] = c / (np.linalg.norm(c) + 1e-8)
        # Arc nối từng cặp liền kề (sort by first sub)
        cen_list = [sub_cens[k] for k in sorted(subs_person)]
        col = color_map[name]
        for i in range(len(cen_list)):
            a, b = cen_list[i], cen_list[(i + 1) % len(cen_list)]
            # Nội suy great-circle
            arc_pts = []
            for t in np.linspace(0, 1, 30):
                p = (1 - t) * a + t * b
                n_ = np.linalg.norm(p)
                arc_pts.append(p / n_ if n_ > 1e-8 else p)
            arc_pts = np.array(arc_pts)
            fig.add_trace(go.Scatter3d(
                x=arc_pts[:, 0], y=arc_pts[:, 1], z=arc_pts[:, 2],
                mode="lines",
                line=dict(color=col.replace("rgb", "rgba").replace(")", ",0.25)") if "rgb" in col
                          else col, width=2),
                showlegend=False, hoverinfo="skip",
            ))

    # ── Layout ───────────────────────────────────────────────────
    fig.update_layout(
        title=dict(
            text=(
                f"Face Embedding Hypersphere  —  {n_persons} people, {len(names)} samples<br>"
                f"<sup>Mỗi màu = 1 người · Điểm lớn = trung tâm góc mặt · "
                f"Ký hiệu khác = góc mặt khác nhau</sup>"
            ),
            font=dict(size=16, color="white"),
            x=0.5,
        ),
        paper_bgcolor="#080c14",
        scene=dict(
            bgcolor="#0a0f1e",
            xaxis=dict(showgrid=False, zeroline=False, showticklabels=False,
                       showbackground=False, title=""),
            yaxis=dict(showgrid=False, zeroline=False, showticklabels=False,
                       showbackground=False, title=""),
            zaxis=dict(showgrid=False, zeroline=False, showticklabels=False,
                       showbackground=False, title=""),
            camera=dict(
                eye=dict(x=1.6, y=1.6, z=0.8),
                up=dict(x=0, y=0, z=1),
            ),
            aspectmode="cube",
        ),
        legend=dict(
            title="<b>Người</b> (click ẩn/hiện)",
            bgcolor="rgba(8,12,20,0.8)",
            bordercolor="rgba(100,130,180,0.3)",
            borderwidth=1,
            font=dict(size=11, color="#c9d1d9"),
            itemclick="toggle",
            itemdoubleclick="toggleothers",
            x=1.0, y=0.98,
        ),
        margin=dict(l=0, r=260, t=80, b=0),
        font=dict(color="#c9d1d9"),
        height=820,
        annotations=[
            dict(
                text=(
                    "💡 <b>Đọc biểu đồ:</b>  "
                    "Cụm lớn = 1 người  ·  "
                    "Cụm nhỏ (ký hiệu khác nhau) = 1 góc mặt  ·  "
                    "Arc nối các góc mặt trong cùng 1 người<br>"
                    "Khoảng cách góc trên mặt cầu = cosine distance giữa 2 embedding"
                ),
                xref="paper", yref="paper",
                x=0.01, y=0.01,
                showarrow=False,
                font=dict(size=11, color="rgba(180,200,230,0.7)"),
                align="left",
            )
        ],
    )

    fig.write_html(str(output_path), include_plotlyjs="cdn")
    print(f"[OK] Sphere chart saved: {output_path}")


# ─────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--method", choices=["umap", "pca"], default="umap")
    parser.add_argument("--person", nargs="*")
    parser.add_argument("--top", type=int, default=None)
    parser.add_argument("--subclusters", type=int, default=4,
                        help="So cum nho (goc mat) moi nguoi (default: 4)")
    parser.add_argument("--out", type=Path,
                        default=Path.home() / "Downloads" / "facevault_sphere.html")
    args = parser.parse_args()

    db_path = _find_db()
    if not db_path.exists():
        print(f"[ERR] DB not found: {db_path}")
        sys.exit(1)

    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    session = sessionmaker(bind=engine)()
    try:
        embs, names, paths = load_data(session, args.person, args.top)
    finally:
        session.close()

    sphere_coords = to_sphere_3d(embs)

    print(f"[INFO] Detecting sub-clusters (k={args.subclusters} per person)...")
    sub_labels = detect_subclusters(embs, names, args.subclusters)

    plot(sphere_coords, names, paths, sub_labels, args.subclusters, args.out)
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
