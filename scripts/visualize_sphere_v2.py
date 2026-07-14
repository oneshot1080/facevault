"""
overview_report.py
═══════════════════
Tổng quan nhanh cho quy mô lớn (hàng trăm người, hàng chục nghìn sample).

Khác với:
  - analyze_thresholds.py : số liệu chi tiết per-person (bảng + FAR/FRR/EER)
  - visualize_sphere_v2.py: chi tiết per-SAMPLE trên sphere 3D — chỉ hợp
    với vài chục người / vài trăm-nghìn sample, không scale tới hàng trăm
    người vì mỗi người là 1 trace riêng (→ hàng nghìn trace, browser lag).

File này vẽ Ở CẤP ĐỘ NGƯỜI (1 điểm / người, không phải 1 điểm / ảnh) nên
scale tốt tới hàng trăm người. Gồm 2 phần:

  1. Overview scatter — vị trí mỗi người trên mặt phẳng 2D bằng MDS
     (KHÔNG dùng UMAP). MDS tối ưu trực tiếp để giữ đúng khoảng cách toàn
     cục giữa các điểm, phù hợp hơn UMAP cho một bản đồ "tổng quan ai gần
     ai" (UMAP ưu tiên láng giềng cục bộ, xem giải thích trong
     visualize_sphere_v2.py — cùng cạm bẫy đó áp dụng ở đây nếu dùng UMAP).

  2. Clustered heatmap — ma trận cosine similarity giữa các người, được
     sắp xếp lại theo hierarchical clustering (dendrogram) thay vì thứ tự
     alphabet, để các khối người dễ nhầm nhau hiện rõ thành từng khối màu
     đậm liền nhau, nhìn phát hiện ngay không cần đọc số.

Muốn xem chi tiết per-sample của 1 người / 1 cặp nghi ngờ sau khi đã khoanh
vùng từ report này, dùng:
  python scripts/visualize_sphere_v2.py --person "Tên A" "Tên B"

Chạy:
  python scripts/overview_report.py
  python scripts/overview_report.py --top 300
"""
from __future__ import annotations

import io
import json
import sys
import webbrowser
from collections import defaultdict
from pathlib import Path

import numpy as np

try:
    if hasattr(sys.stdout, "buffer") and getattr(sys.stdout, "encoding", "utf-8").lower() != "utf-8":
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
except Exception:
    pass

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "backend"))


def _find_db() -> Path:
    for c in [Path.home() / ".facevault" / "facevault.db", PROJECT_ROOT / "facevault.db"]:
        if c.exists():
            return c
    return Path.home() / ".facevault" / "facevault.db"


# ─────────────────────────────────────────────────────────
# Load data
# ─────────────────────────────────────────────────────────
def load_data(session, top_n=None):
    from facevault.db.models import Person, Photo, Face, Embedding, Subcluster, SubclusterMember

    query = (
        session.query(Embedding.vector, Person.display_name)
        .join(Face, Embedding.embedding_id == Face.embedding_id)
        .join(SubclusterMember, Face.face_id == SubclusterMember.face_id)
        .join(Subcluster, SubclusterMember.subcluster_id == Subcluster.subcluster_id)
        .join(Person, Subcluster.person_id == Person.person_id)
        .filter(Person.status != 'deleted')
    )

    rows = query.all()
    if not rows:
        print("[ERR] No samples found.")
        sys.exit(1)

    if top_n:
        from collections import Counter
        counts = Counter(r[1] for r in rows)
        keep = {n for n, _ in counts.most_common(top_n)}
        rows = [r for r in rows if r[1] in keep]

    data: dict[str, list[np.ndarray]] = defaultdict(list)
    n_bad = 0
    for vec_bytes, name in rows:
        try:
            v = np.frombuffer(vec_bytes, dtype=np.float32)
            if v.shape[0] != 512:
                n_bad += 1
                continue
            v /= np.linalg.norm(v) + 1e-8
            data[name].append(v)
        except Exception:
            n_bad += 1
            continue

    if n_bad:
        print(f"[WARN] Skipped {n_bad} sample(s) with invalid/missing embedding.")

    print(f"[INFO] Loaded {sum(len(v) for v in data.values())} embeddings / {len(data)} people")
    # Giữ cả người chỉ có 1 sample — overview cần thấy TẤT CẢ mọi người,
    # không âm thầm loại bỏ như analyze_thresholds.py (nơi cần >=2 sample
    # để tính within-class stats).
    return {name: np.array(vecs, dtype=np.float32) for name, vecs in data.items() if len(vecs) >= 1}


# ─────────────────────────────────────────────────────────
# Leave-one-out within-class similarity (giống analyze_thresholds.py,
# xem giải thích chi tiết ở đó — tránh data leakage khi centroid được
# tính từ chính embedding đang so sánh).
# ─────────────────────────────────────────────────────────
def _loo_similarities(embs: np.ndarray) -> np.ndarray:
    n = len(embs)
    if n < 2:
        return np.ones(n, dtype=np.float64)
    total = embs.sum(axis=0)
    sims = np.empty(n, dtype=np.float64)
    for i in range(n):
        loo_centroid = (total - embs[i]) / (n - 1)
        loo_centroid = loo_centroid / (np.linalg.norm(loo_centroid) + 1e-8)
        sims[i] = float(embs[i] @ loo_centroid)
    return sims


# ─────────────────────────────────────────────────────────
# Per-person summary
# ─────────────────────────────────────────────────────────
def compute_person_stats(data: dict[str, np.ndarray]) -> dict:
    stats = {}
    for name, embs in data.items():
        centroid = embs.mean(axis=0)
        centroid /= np.linalg.norm(centroid) + 1e-8

        n = len(embs)
        insufficient = n < 2
        if insufficient:
            within_mean = float("nan")
            within_std = float("nan")
            threshold_recommended = float("nan")
        else:
            sims = _loo_similarities(embs)
            within_mean = float(sims.mean())
            within_std = float(sims.std())
            threshold_recommended = max(within_mean - 2 * within_std, 0.20)

        stats[name] = {
            "n": n,
            "centroid": centroid,
            "within_mean": within_mean,
            "within_std": within_std,
            "threshold_recommended": threshold_recommended,
            "insufficient_data": insufficient,
        }
    return stats


# ─────────────────────────────────────────────────────────
# Inter-person similarity matrix (centroid-to-centroid — không có
# data-leakage vì so sánh 2 người khác nhau, không phải chính nó)
# ─────────────────────────────────────────────────────────
def compute_similarity_matrix(stats: dict):
    persons = sorted(stats.keys())
    n = len(persons)
    mat = np.zeros((n, n), dtype=np.float64)
    for i, a in enumerate(persons):
        for j, b in enumerate(persons):
            if i == j:
                mat[i, j] = 1.0
            elif j > i:
                sim = float(stats[a]["centroid"] @ stats[b]["centroid"])
                mat[i, j] = sim
                mat[j, i] = sim
    return persons, mat


# ─────────────────────────────────────────────────────────
# Risk per person: người khác gần nhất + margin an toàn
# ─────────────────────────────────────────────────────────
def compute_risk(stats: dict, persons: list[str], mat: np.ndarray) -> dict:
    risk = {}
    n = len(persons)
    for i, name in enumerate(persons):
        if n < 2:
            nearest_name, nearest_sim = None, 0.0
        else:
            row = mat[i].copy()
            row[i] = -1.0  # loại chính nó
            j = int(row.argmax())
            nearest_name, nearest_sim = persons[j], float(row[j])

        tau = stats[name]["threshold_recommended"]
        if stats[name]["insufficient_data"] or nearest_name is None:
            margin = float("nan")
            status = "unknown"
        else:
            margin = tau - nearest_sim
            status = "ok" if margin > 0.10 else "warn" if margin > 0.02 else "risk"

        risk[name] = {
            "nearest_name": nearest_name,
            "nearest_sim": nearest_sim,
            "margin": margin,
            "status": status,
        }
    return risk


# ─────────────────────────────────────────────────────────
# 1. Overview scatter (MDS trên centroid mỗi người)
# ─────────────────────────────────────────────────────────
def build_overview_scatter(stats, persons, mat, risk):
    import plotly.graph_objects as go
    from sklearn.manifold import MDS

    n = len(persons)
    if n < 3:
        # MDS cần tối thiểu vài điểm để có ý nghĩa
        coords = np.zeros((n, 2))
    else:
        dist = np.clip(1.0 - mat, 0.0, 2.0)
        np.fill_diagonal(dist, 0.0)
        mds = MDS(
            n_components=2,
            metric=True,
            dissimilarity="precomputed",
            random_state=42,
            n_init=4,
            max_iter=300,
            normalized_stress=False,
        )
        coords = mds.fit_transform(dist)

    status_color = {"ok": "#22c55e", "warn": "#f59e0b", "risk": "#ef4444", "unknown": "#64748b"}
    colors = [status_color[risk[p]["status"]] for p in persons]
    sizes = [8 + 3.0 * np.sqrt(max(stats[p]["n"], 1)) for p in persons]

    hover = []
    for p in persons:
        r, s = risk[p], stats[p]
        if s["insufficient_data"]:
            hover.append(f"<b>{p}</b><br>{s['n']} ảnh — chưa đủ dữ liệu để đánh giá")
        else:
            hover.append(
                f"<b>{p}</b><br>{s['n']} ảnh<br>"
                f"Within sim: {s['within_mean']:.3f} ± {s['within_std']:.3f}<br>"
                f"Gần nhất: {r['nearest_name']} ({r['nearest_sim']:.3f})<br>"
                f"Margin an toàn: {r['margin']:.3f} ({r['status'].upper()})"
            )

    fig = go.Figure()
    fig.add_trace(go.Scattergl(
        x=coords[:, 0], y=coords[:, 1],
        mode="markers",
        marker=dict(size=sizes, color=colors, opacity=0.85,
                    line=dict(width=1, color="rgba(255,255,255,0.35)")),
        text=hover,
        hovertemplate="%{text}<extra></extra>",
        showlegend=False,
    ))
    # Chú thích màu (giả lập legend vì 1 trace duy nhất)
    for label, col in [("An toàn", "#22c55e"), ("Cảnh báo", "#f59e0b"),
                        ("Nguy hiểm", "#ef4444"), ("Chưa đủ dữ liệu", "#64748b")]:
        fig.add_trace(go.Scattergl(
            x=[None], y=[None], mode="markers",
            marker=dict(size=10, color=col), name=label, showlegend=True,
        ))

    fig.update_layout(
        title=dict(text=f"Person Overview Map — {n} người (vị trí = MDS trên cosine distance thật)",
                    font=dict(size=15, color="white"), x=0.5),
        paper_bgcolor="#080c14", plot_bgcolor="#0f1420",
        font=dict(color="#c9d1d9", size=11),
        xaxis=dict(visible=False), yaxis=dict(visible=False),
        legend=dict(bgcolor="rgba(8,12,20,0.7)", bordercolor="#333", borderwidth=1),
        height=650,
        margin=dict(l=10, r=10, t=60, b=10),
    )
    return fig


# ─────────────────────────────────────────────────────────
# 2. Clustered heatmap (dendrogram + heatmap sắp xếp lại)
# ─────────────────────────────────────────────────────────
def build_clustered_heatmap(stats, persons, mat):
    import plotly.figure_factory as ff
    import plotly.graph_objects as go
    from scipy.cluster.hierarchy import linkage
    from scipy.spatial.distance import pdist

    n = len(persons)
    centroid_matrix = np.array([stats[p]["centroid"] for p in persons])

    if n < 3:
        leaves_order = list(range(n))
        leaf_labels = persons
    else:
        dendro = ff.create_dendrogram(
            centroid_matrix,
            labels=persons,
            orientation="bottom",
            distfun=lambda X: pdist(X, metric="cosine"),
            linkagefun=lambda d: linkage(d, method="average"),
        )
        leaf_labels = list(dendro["layout"]["xaxis"]["ticktext"])
        leaves_order = [persons.index(name) for name in leaf_labels]

    reordered = mat[np.ix_(leaves_order, leaves_order)]

    fig = go.Figure(data=go.Heatmap(
        z=reordered,
        x=leaf_labels, y=leaf_labels,
        colorscale=[[0.0, "#1e3a5f"], [0.5, "#22c55e"], [0.75, "#f59e0b"], [1.0, "#ef4444"]],
        zmin=0, zmax=1,
        colorbar=dict(title="Cosine sim"),
        hovertemplate="<b>%{y} ↔ %{x}</b><br>Cosine: %{z:.3f}<extra></extra>",
    ))
    fig.update_layout(
        title=dict(
            text=f"Clustered Inter-Person Similarity — {n} người (sắp xếp theo hierarchical clustering)",
            font=dict(size=15, color="white"), x=0.5,
        ),
        paper_bgcolor="#080c14", plot_bgcolor="#0f1420",
        font=dict(color="#c9d1d9", size=10),
        xaxis=dict(showticklabels=n <= 80, tickangle=90),
        yaxis=dict(showticklabels=n <= 80),
        height=max(500, min(1400, 12 * n)),
        margin=dict(l=10, r=10, t=60, b=10),
    )
    if n > 80:
        fig.add_annotation(
            text="Quá nhiều người để hiện nhãn — dùng zoom/hover, hoặc lọc bằng --top",
            xref="paper", yref="paper", x=0.5, y=1.06, showarrow=False,
            font=dict(size=11, color="#94a3b8"),
        )
    return fig


# ─────────────────────────────────────────────────────────
# HTML report
# ─────────────────────────────────────────────────────────
def build_report(stats, persons, mat, risk, out_path: Path):
    fig_overview = build_overview_scatter(stats, persons, mat, risk)
    fig_heatmap = build_clustered_heatmap(stats, persons, mat)

    n_risk = sum(1 for p in persons if risk[p]["status"] == "risk")
    n_warn = sum(1 for p in persons if risk[p]["status"] == "warn")
    n_insufficient = sum(1 for p in persons if stats[p]["insufficient_data"])

    guide_html = f"""
    <div style='background:#0f172a; border: 1px solid #1e293b; border-radius: 8px; padding: 20px; margin-bottom: 20px; line-height: 1.6;'>
      <h3 style='color:#38bdf8; margin-top:0;'>📘 Cách đọc report tổng quan này</h3>
      <div style='display: grid; grid-template-columns: 1fr 1fr; gap: 20px; font-size:0.9em;'>
        <div>
          <h4 style='color:#f472b6; margin-bottom:5px;'>1. Overview Map</h4>
          <p style='color:#cbd5e1; margin:0 0 8px 0;'>
            Mỗi điểm = 1 người (không phải 1 ảnh). Vị trí tính bằng <b>MDS</b>
            (không phải UMAP như sphere plot) — MDS tối ưu để giữ đúng khoảng
            cách thật giữa các người, nên 2 điểm gần nhau trên map này đáng
            tin cậy hơn để kết luận "2 người này giống nhau".
          </p>
          <p style='color:#cbd5e1; margin:0;'>
            Kích thước điểm = số ảnh mẫu. Màu: 🟢 an toàn · 🟡 cảnh báo ·
            🔴 nguy hiểm (dễ nhầm với người gần nhất) · ⚪ chưa đủ dữ liệu.
          </p>
        </div>
        <div>
          <h4 style='color:#fbbf24; margin-bottom:5px;'>2. Clustered Heatmap</h4>
          <p style='color:#cbd5e1; margin:0;'>
            Ma trận cosine similarity giữa mọi cặp người, nhưng thứ tự
            hàng/cột được sắp xếp lại theo <b>hierarchical clustering</b>
            thay vì alphabet — người giống nhau tự động dồn lại gần nhau.
            Một khối màu đỏ/cam liền nhau ngoài đường chéo = một nhóm người
            dễ gây nhầm lẫn với nhau, nhìn ra ngay không cần đọc từng số.
          </p>
        </div>
      </div>
      <div style='margin-top:15px; padding-top:15px; border-top:1px solid #334155; font-size:0.9em; color:#cbd5e1;'>
        <b>Tổng quan nhanh:</b> {len(persons)} người ·
        <span style='color:#ef4444'>{n_risk} nguy hiểm</span> ·
        <span style='color:#f59e0b'>{n_warn} cảnh báo</span> ·
        <span style='color:#64748b'>{n_insufficient} chưa đủ dữ liệu (&lt;2 ảnh)</span><br>
        Muốn xem chi tiết per-sample của 1 người/cặp nghi ngờ: chạy
        <code style='color:#38bdf8'>python scripts/visualize_sphere_v2.py --person "Tên A" "Tên B"</code>
      </div>
    </div>
    """

    plot_html_1 = fig_overview.to_html(full_html=False, include_plotlyjs="cdn")
    plot_html_2 = fig_heatmap.to_html(full_html=False, include_plotlyjs=False)

    full_html = f"""<!DOCTYPE html>
<html><head><meta charset='utf-8'>
<title>FaceVault Overview Report</title>
<link href='https://fonts.googleapis.com/css2?family=Inter:wght@400;600&display=swap' rel='stylesheet'>
</head>
<body style='background:#080c14;margin:0;padding:20px;font-family:Inter,Arial,sans-serif;color:#c9d1d9'>
{guide_html}
{plot_html_1}
<br>
{plot_html_2}
</body></html>"""

    out_path.write_text(full_html, encoding="utf-8")
    print(f"[OK] Report saved: {out_path}")


# ─────────────────────────────────────────────────────────
def main():
    import argparse
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    parser = argparse.ArgumentParser()
    parser.add_argument("--top", type=int, default=None,
                        help="Chỉ lấy top N người nhiều sample nhất (khuyên dùng nếu >500 người)")
    parser.add_argument("--out", type=Path,
                        default=Path.home() / "Downloads" / "facevault_overview.html")
    args = parser.parse_args()

    db = _find_db()
    if not db.exists():
        print(f"[ERR] DB not found: {db}")
        sys.exit(1)

    engine = create_engine(f"sqlite:///{db}", connect_args={"check_same_thread": False})
    session = sessionmaker(bind=engine)()
    try:
        data = load_data(session, args.top)
    finally:
        session.close()

    print("[INFO] Computing per-person statistics...")
    stats = compute_person_stats(data)

    print("[INFO] Computing inter-person similarity matrix...")
    persons, mat = compute_similarity_matrix(stats)

    print("[INFO] Computing risk...")
    risk = compute_risk(stats, persons, mat)

    print("[INFO] Building report (MDS overview + clustered heatmap)...")
    build_report(stats, persons, mat, risk, args.out)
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