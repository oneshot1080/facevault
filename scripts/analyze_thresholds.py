"""
analyze_thresholds.py
═════════════════════
Đo threshold tối ưu từ data thực tế trong DB.

Output:
  - Bảng per-person: within-class mean, std, recommended threshold
  - Ma trận cosine distance giữa các cặp người
  - FAR/FRR curve ở các threshold khác nhau
  - EER (Equal Error Rate) tổng thể
  - HTML report tương tác

Chạy:
  python scripts/analyze_thresholds.py
  python scripts/analyze_thresholds.py --top 10
"""
from __future__ import annotations

import io
import json
import sys
import webbrowser
from collections import defaultdict
from itertools import combinations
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

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from facevault.db.models import Person


def _find_db() -> Path:
    candidates = [
        Path.home() / ".facevault" / "facevault.db",
        PROJECT_ROOT / "facevault.db",
        PROJECT_ROOT / "data" / "facevault.db",
    ]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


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
    for vec_bytes, name in rows:
        try:
            v = np.frombuffer(vec_bytes, dtype=np.float32).copy()
            if v.shape[0] != 512:
                continue
            v /= np.linalg.norm(v) + 1e-8
            data[name].append(v)
        except Exception:
            continue

    print(f"[INFO] Loaded {sum(len(v) for v in data.values())} embeddings / {len(data)} people")
    return {name: np.array(vecs) for name, vecs in data.items() if len(vecs) >= 2}


# ─────────────────────────────────────────────────────────
# Leave-one-out within-class similarity
# ─────────────────────────────────────────────────────────
def _loo_similarities(embs: np.ndarray) -> np.ndarray:
    """
    Cosine similarity của mỗi embedding so với centroid của CHÍNH người đó,
    nhưng tính centroid theo kiểu leave-one-out (loại trừ chính embedding
    đang xét ra khỏi centroid).

    Nếu dùng centroid tính từ toàn bộ embedding (kể cả chính nó), similarity
    sẽ bị "leakage" và bị thổi phồng — nhất là khi n nhỏ (n=2 → mỗi ảnh
    chiếm 50% centroid, sim gần như luôn ≈1.0 một cách giả tạo). Điều này
    khiến within-class mean/std, threshold khuyến nghị, và EER toàn hệ
    thống đều bị lạc quan hơn thực tế.
    """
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
# Per-person statistics
# ─────────────────────────────────────────────────────────
def compute_person_stats(data: dict[str, np.ndarray]) -> dict:
    stats = {}
    for name, embs in data.items():
        # Centroid "đầy đủ" — chỉ dùng để so sánh LIÊN-người (an toàn, vì
        # không có leakage khi so centroid người A với centroid người B).
        centroid = embs.mean(axis=0)
        centroid /= np.linalg.norm(centroid) + 1e-8

        # Within-class cosine similarities — dùng leave-one-out để tránh
        # data leakage (xem _loo_similarities).
        sims = _loo_similarities(embs)
        mu   = float(sims.mean())
        std  = float(sims.std())
        mn   = float(sims.min())

        # κ proxy (concentration): cao → cụm chặt, thấp → cụm rộng
        kappa = mu / (1 - mu + 1e-8)  # approximation

        stats[name] = {
            "n": len(embs),
            "centroid": centroid,
            "within_mean": mu,
            "within_std": std,
            "within_min": mn,
            "kappa": kappa,
            # Threshold tối ưu: mean - 2*std (bao phủ 95% genuine)
            "threshold_recommended": max(mu - 2 * std, 0.20),
        }
    return stats


# ─────────────────────────────────────────────────────────
# Inter-person cosine distances (centroid-to-centroid)
# ─────────────────────────────────────────────────────────
def compute_inter_distances(stats: dict) -> dict[tuple, float]:
    persons = list(stats.keys())
    dists = {}
    for a, b in combinations(persons, 2):
        sim = float(stats[a]["centroid"] @ stats[b]["centroid"])
        dists[(a, b)] = sim
    return dists


# ─────────────────────────────────────────────────────────
# FAR / FRR simulation
# ─────────────────────────────────────────────────────────
def compute_far_frr(data: dict, stats: dict, thresholds: np.ndarray):
    """
    Genuine pairs:  cùng người khác nhau
    Impostor pairs: khác người
    """
    genuine_sims = []
    impostor_sims = []

    persons = list(data.keys())

    # Genuine: mỗi embedding vs centroid cùng người (leave-one-out để
    # tránh data leakage — xem _loo_similarities)
    for name, embs in data.items():
        genuine_sims.extend(_loo_similarities(embs).tolist())

    # Impostor: mỗi embedding vs centroid người khác (lấy max để simulate attack)
    for name, embs in data.items():
        other_centroids = np.array([
            stats[n]["centroid"] for n in persons if n != name
        ])
        if len(other_centroids) == 0:
            continue
        # Max similarity với bất kỳ người nào khác
        max_sims = (embs @ other_centroids.T).max(axis=1).tolist()
        impostor_sims.extend(max_sims)

    genuine_sims  = np.array(genuine_sims)
    impostor_sims = np.array(impostor_sims)

    FAR = np.array([np.mean(impostor_sims >= τ) for τ in thresholds])
    FRR = np.array([np.mean(genuine_sims  <  τ) for τ in thresholds])

    # EER: điểm FAR ≈ FRR
    diff = np.abs(FAR - FRR)
    eer_idx = diff.argmin()
    eer = float((FAR[eer_idx] + FRR[eer_idx]) / 2)
    eer_threshold = float(thresholds[eer_idx])

    return FAR, FRR, eer, eer_threshold, genuine_sims, impostor_sims


# ─────────────────────────────────────────────────────────
# HTML Report
# ─────────────────────────────────────────────────────────
def build_report(stats, inter_dists, FAR, FRR, eer, eer_tau,
                 thresholds, genuine_sims, impostor_sims,
                 current_threshold: float, out_path: Path):
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots
    import plotly.express as px

    persons = sorted(stats.keys())
    n = len(persons)
    palette = px.colors.qualitative.Dark24 + px.colors.qualitative.Light24
    color_map = {p: palette[i % len(palette)] for i, p in enumerate(persons)}

    # ── Figure: 2×2 subplots ──────────────────────────────────
    fig = make_subplots(
        rows=2, cols=2,
        subplot_titles=[
            "1. FAR / FRR vs Threshold",
            "2. Distribution: Genuine vs Impostor",
            "3. Within-class mean cosine (concentration κ)",
            "4. Inter-person cosine similarity heatmap",
        ],
        horizontal_spacing=0.12,
        vertical_spacing=0.18,
    )

    # ── Plot 1: FAR/FRR curve ─────────────────────────────────
    fig.add_trace(go.Scatter(
        x=thresholds, y=FAR * 100,
        mode="lines", name="FAR (%)", line=dict(color="#ef4444", width=2),
        hovertemplate="τ=%{x:.3f}<br>FAR=%{y:.2f}%<extra></extra>",
    ), row=1, col=1)

    fig.add_trace(go.Scatter(
        x=thresholds, y=FRR * 100,
        mode="lines", name="FRR (%)", line=dict(color="#3b82f6", width=2),
        hovertemplate="τ=%{x:.3f}<br>FRR=%{y:.2f}%<extra></extra>",
    ), row=1, col=1)

    # EER point
    fig.add_trace(go.Scatter(
        x=[eer_tau], y=[eer * 100],
        mode="markers+text",
        name=f"EER = {eer*100:.2f}%",
        marker=dict(size=12, color="#f59e0b", symbol="star"),
        text=[f"EER={eer*100:.2f}%<br>τ={eer_tau:.3f}"],
        textposition="top right",
        textfont=dict(size=10, color="#f59e0b"),
    ), row=1, col=1)

    # Current threshold
    fig.add_vline(
        x=current_threshold, line=dict(color="#22c55e", width=2, dash="dash"),
        row=1, col=1,
        annotation=dict(text=f"Hiện tại τ={current_threshold}", font=dict(color="#22c55e", size=10)),
    )

    # ── Plot 2: Genuine vs Impostor distribution ──────────────
    fig.add_trace(go.Histogram(
        x=genuine_sims,
        nbinsx=60,
        name="Genuine (cùng người)",
        marker_color="#3b82f6",
        opacity=0.65,
        hovertemplate="Cosine: %{x:.3f}<br>Count: %{y}<extra>Genuine</extra>",
    ), row=1, col=2)

    fig.add_trace(go.Histogram(
        x=impostor_sims,
        nbinsx=60,
        name="Impostor (khác người)",
        marker_color="#ef4444",
        opacity=0.65,
        hovertemplate="Cosine: %{x:.3f}<br>Count: %{y}<extra>Impostor</extra>",
    ), row=1, col=2)

    fig.add_vline(
        x=eer_tau, line=dict(color="#f59e0b", width=2, dash="dot"),
        row=1, col=2,
    )
    fig.add_vline(
        x=current_threshold, line=dict(color="#22c55e", width=2, dash="dash"),
        row=1, col=2,
    )

    # ── Plot 3: Per-person within-class mean + threshold ──────
    sorted_persons = sorted(persons, key=lambda p: stats[p]["within_mean"])
    wm  = [stats[p]["within_mean"]         for p in sorted_persons]
    ws  = [stats[p]["within_std"]          for p in sorted_persons]
    tau = [stats[p]["threshold_recommended"] for p in sorted_persons]
    ns  = [stats[p]["n"]                   for p in sorted_persons]
    cols = [color_map[p] for p in sorted_persons]

    fig.add_trace(go.Bar(
        x=sorted_persons, y=wm,
        name="Within-class mean",
        marker_color=cols,
        error_y=dict(type="data", array=ws, color="rgba(255,255,255,0.4)"),
        hovertemplate=(
            "<b>%{x}</b><br>"
            "Within mean: %{y:.3f}<br>"
            "n=%{customdata}<extra></extra>"
        ),
        customdata=ns,
    ), row=2, col=1)

    fig.add_trace(go.Scatter(
        x=sorted_persons, y=tau,
        mode="markers",
        name="Threshold tối ưu",
        marker=dict(symbol="diamond", size=10, color="#f59e0b",
                    line=dict(width=1.5, color="white")),
        hovertemplate="<b>%{x}</b><br>τ* = %{y:.3f}<extra></extra>",
    ), row=2, col=1)

    # ── Plot 4: Inter-person heatmap ──────────────────────────
    mat = np.zeros((n, n))
    for (a, b), sim in inter_dists.items():
        i, j = persons.index(a), persons.index(b)
        mat[i, j] = sim
        mat[j, i] = sim
    np.fill_diagonal(mat, 1.0)

    # Màu: cao (gần 1) = đỏ = NGUY HIỂM; thấp = xanh = an toàn
    fig.add_trace(go.Heatmap(
        z=mat,
        x=persons, y=persons,
        colorscale=[
            [0.0, "#1e3a5f"],
            [0.3, "#22c55e"],
            [0.6, "#f59e0b"],
            [1.0, "#ef4444"],
        ],
        zmin=0, zmax=1,
        colorbar=dict(title="Cosine sim", x=1.02, len=0.45, y=0.1),
        hovertemplate="<b>%{y} ↔ %{x}</b><br>Cosine: %{z:.3f}<extra></extra>",
        text=[[f"{mat[i,j]:.2f}" for j in range(n)] for i in range(n)],
        texttemplate="%{text}",
        textfont=dict(size=9),
    ), row=2, col=2)

    # ── Layout ────────────────────────────────────────────────
    fig.update_layout(
        title=dict(
            text="FaceVault — Threshold Analysis Report",
            font=dict(size=18, color="white"), x=0.5,
        ),
        paper_bgcolor="#080c14",
        plot_bgcolor="#0f1420",
        font=dict(color="#c9d1d9", size=11),
        height=900,
        barmode="overlay",
        legend=dict(bgcolor="rgba(8,12,20,0.7)", bordercolor="#333",
                    borderwidth=1, font=dict(size=10)),
    )
    for axis in ["xaxis", "yaxis", "xaxis2", "yaxis2", "xaxis3", "yaxis3"]:
        fig.update_layout(**{axis: dict(gridcolor="#1e2a3a")})

    # ── Per-person table (HTML) ───────────────────────────────
    rows_html = ""
    for p in sorted(persons, key=lambda x: stats[x]["within_mean"]):
        s = stats[p]
        # Inter: nearest other person
        nearest_sim = min(
            (sim for (a, b), sim in inter_dists.items() if a == p or b == p),
            default=1.0,
        )
        tau_recommended = s["threshold_recommended"]
        margin = tau_recommended - nearest_sim
        safe = "✅" if margin > 0.10 else \
               "⚠️" if margin > 0.02 else "🚨"
        rows_html += f"""
        <tr>
          <td style='color:{color_map[p]};font-weight:bold'>{p}</td>
          <td>{s['n']}</td>
          <td>{s['within_mean']:.3f} ± {s['within_std']:.3f}</td>
          <td>{s['within_min']:.3f}</td>
          <td>{s['kappa']:.1f}</td>
          <td>{tau_recommended:.3f}</td>
          <td>{nearest_sim:.3f}</td>
          <td style='font-size:1.2em'>{safe}</td>
        </tr>"""

    # ── User Guide (Beginner-friendly) ─────────────────────────
    guide_html = f"""
    <div style='background:#0f172a; border: 1px solid #1e293b; border-radius: 8px; padding: 20px; margin-top: 30px; line-height: 1.6;'>
      <h3 style='color:#38bdf8; margin-top:0;'>📘 Hướng Dẫn Đọc Hiểu Chỉ Số & Phân Tích Dữ Liệu</h3>
      <p style='margin-bottom:15px; font-size:0.95em; color:#94a3b8;'>
        Báo cáo này giúp bạn đo lường và tinh chỉnh mức <b>Ngưỡng nhận diện (Threshold)</b> tối ưu của hệ thống để phân loại ảnh khuôn mặt chính xác nhất. Dưới đây là ý nghĩa của từng bảng và biểu đồ:
      </p>
      
      <div style='display: grid; grid-template-columns: 1fr 1fr; gap: 20px; font-size:0.9em;'>
        <div>
          <h4 style='color:#f472b6; margin-bottom:5px;'>1. Ý nghĩa các cột trong bảng Per-Person</h4>
          <ul style='padding-left:20px; margin:0; color:#cbd5e1;'>
            <li><b>Samples:</b> Số lượng ảnh mẫu của người đó trong DB.</li>
            <li><b>Within-class sim (Độ tương đồng nội bộ):</b> Điểm trùng khớp giữa các ảnh của chính người đó (càng gần 1.00 càng tốt). Ví dụ: <code style='color:#38bdf8;'>0.85 ± 0.03</code> nghĩa là các góc mặt rất giống nhau và chụp đồng đều.</li>
            <li><b>Min sim:</b> Ảnh có góc chụp tệ nhất/khác biệt nhất của họ.</li>
            <li><b>τ* recommended (Ngưỡng khuyên dùng):</b> Mức ngưỡng tối ưu được thuật toán tính toán riêng cho người đó.</li>
            <li><b>Nearest other person:</b> Độ tương đồng cao nhất của người khác khi so với người này (càng thấp càng tốt, tránh nhận nhầm).</li>
            <li><b>Status (Trạng thái an toàn):</b>
              <br>✅ <b>An toàn:</b> Ngưỡng nhận diện cao hơn hẳn độ tương đồng của người khác (khoảng cách an toàn > 0.10).
              <br>⚠️ <b>Cảnh báo:</b> Khoảng cách an toàn nhỏ (0.02 - 0.10).
              <br>🚨 <b>Nguy hiểm:</b> Dễ bị nhận nhầm (khoảng cách < 0.02), nên chụp thêm ảnh mẫu rõ hơn hoặc tăng ngưỡng bằng tay.
            </li>
          </ul>
        </div>
        
        <div>
          <h4 style='color:#fbbf24; margin-bottom:5px;'>2. Các khái niệm cốt lõi (FAR / FRR / EER)</h4>
          <ul style='padding-left:20px; margin:0; color:#cbd5e1;'>
            <li><b>FAR (False Acceptance Rate - Tỷ lệ nhận nhầm):</b> Tỷ lệ người lạ bị hệ thống nhận nhầm thành bạn. Ngưỡng càng thấp, FAR càng cao (kém an toàn).</li>
            <li><b>FRR (False Rejection Rate - Tỷ lệ từ chối sai):</b> Tỷ lệ ảnh của chính bạn bị hệ thống từ chối. Ngưỡng càng cao, FRR càng cao (gây phiền toái vì hay bị bỏ qua).</li>
            <li><b>EER (Equal Error Rate):</b> Điểm giao thoa nơi tỷ lệ nhận nhầm (FAR) bằng tỷ lệ từ chối sai (FRR). <b>EER toàn hệ thống hiện tại là {eer*100:.2f}% tại ngưỡng τ = {eer_tau:.3f}</b>. Đây là ngưỡng cân bằng tốt nhất giữa tiện lợi và bảo mật.</li>
          </ul>
        </div>
      </div>
      
      <div style='margin-top: 15px; padding-top: 15px; border-top: 1px solid #334155; font-size: 0.9em;'>
        <h4 style='color:#34d399; margin: 0 0 5px 0;'>💡 Cách dùng báo cáo để tinh chỉnh thủ công:</h4>
        <p style='margin:0; color:#cbd5e1;'>
          Nếu bạn thấy một người có trạng thái cảnh báo <span style='color:#fbbf24;'>⚠️</span> hoặc <span style='color:#f87171;'>🚨</span>, hãy sang tab <b>Data</b> trên TUI, chọn người đó và bấm <b>✏ Edit Custom Threshold</b> để đổi ngưỡng thủ công bằng giá trị <b>τ* recommended</b> của họ trong bảng trên để tối ưu bảo mật.
        </p>
      </div>
    </div>
    """

    table_html = f"""
    <style>
      body {{ background:#080c14; color:#c9d1d9; font-family:Inter,Arial,sans-serif; margin:20px }}
      h2 {{ color:#7dd3fc }}
      table {{ border-collapse:collapse; width:100%; margin-top:20px }}
      th {{ background:#0f1f35; padding:10px; text-align:left; border-bottom:2px solid #1e3a5f }}
      td {{ padding:8px 10px; border-bottom:1px solid #1a2840 }}
      tr:hover td {{ background:rgba(30,58,95,0.3) }}
      .note {{ color:#94a3b8; font-size:0.85em; margin-top:10px }}
    </style>
    <h2>Per-Person Threshold Analysis</h2>
    <table>
      <tr>
        <th>Người</th><th>Samples</th>
        <th>Within-class sim (mean±std)</th>
        <th>Min sim</th>
        <th>κ (concentration)</th>
        <th>Sub-cluster τ* rec</th>
        <th>Nearest other person</th>
        <th>Status</th>
      </tr>
      {rows_html}
    </table>
    <p class='note'>
      ✅ An toàn: margin > 0.10 &nbsp;|&nbsp;
      ⚠️ Cẩn thận: margin 0.02–0.10 &nbsp;|&nbsp;
      🚨 Nguy hiểm: margin &lt; 0.02 — có thể bị nhầm lẫn với người khác<br>
      τ* = within_mean - 2×within_std &nbsp;|&nbsp;
      margin = τ* - Nearest (Khoảng cách an toàn trước người khác) &nbsp;|&nbsp;
      κ cao → cụm chặt, ít biến động &nbsp;|&nbsp;
      κ thấp → cụm rộng, nhiều góc mặt
    </p>
    <p class='note'>
      <b>EER toàn hệ thống: {eer*100:.2f}% tại τ = {eer_tau:.3f}</b><br>
      Threshold hiện tại: {current_threshold:.2f} &nbsp;|&nbsp;
      {'✅ Strict hơn EER → FAR thấp' if current_threshold > eer_tau else '⚠️ Lenient hơn EER → FAR cao'}
    </p>
    """

    # Write HTML
    plot_html = fig.to_html(full_html=False, include_plotlyjs="cdn")
    full_html = f"""<!DOCTYPE html>
<html><head><meta charset='utf-8'>
<title>FaceVault Threshold Analysis</title>
<link rel='preconnect' href='https://fonts.googleapis.com'>
<link href='https://fonts.googleapis.com/css2?family=Inter:wght@400;600&display=swap' rel='stylesheet'>
</head>
<body style='background:#080c14;margin:0;padding:20px;font-family:Inter,sans-serif'>
{guide_html}
{table_html}
<br>
{plot_html}
</body></html>"""

    out_path.write_text(full_html, encoding="utf-8")
    print(f"[OK] Report saved: {out_path}")


# ─────────────────────────────────────────────────────────
def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--top", type=int, default=None)
    parser.add_argument("--threshold", type=float, default=0.50,
                        help="Threshold hien tai de so sanh")
    parser.add_argument("--out", type=Path,
                        default=Path.home() / "Downloads" / "facevault_thresholds.html")
    args = parser.parse_args()

    from facevault.db.database import get_session
    session = get_session()
    try:
        data = load_data(session, args.top)
    finally:
        session.close()

    print("[INFO] Computing per-person statistics...")
    stats = compute_person_stats(data)

    print("[INFO] Computing inter-person distances...")
    inter_dists = compute_inter_distances(stats)

    print("[INFO] Simulating FAR/FRR...")
    thresholds = np.linspace(0.1, 0.99, 300)
    FAR, FRR, eer, eer_tau, genuine_sims, impostor_sims = compute_far_frr(
        data, stats, thresholds
    )

    print(f"\n{'='*60}")
    print(f"  EER = {eer*100:.2f}%  at threshold τ = {eer_tau:.3f}")
    print(f"  Current threshold = {args.threshold:.3f}")
    print(f"  {'STRICT (FAR low, FRR high)' if args.threshold > eer_tau else 'LENIENT (FAR high, FRR low)'}")
    print(f"{'='*60}\n")

    # Per-person summary
    print(f"{'Person':<20} {'N':>4} {'Within mean':>12} {'τ*':>8} {'Nearest':>10} {'Status':>8}")
    print("-" * 65)
    for p in sorted(stats.keys(), key=lambda x: stats[x]["within_mean"]):
        s = stats[p]
        nearest = min(
            (sim for (a, b), sim in inter_dists.items() if a == p or b == p),
            default=1.0,
        )
        tau = s["threshold_recommended"]
        margin = tau - nearest
        status = "OK" if margin > 0.10 else "WARN" if margin > 0.02 else "RISK"
        print(f"{p:<20} {s['n']:>4} {s['within_mean']:>11.3f}  {tau:>7.3f}  {nearest:>9.3f}  {status:>8}")

    print("\n[INFO] Building HTML report...")
    build_report(stats, inter_dists, FAR, FRR, eer, eer_tau,
                 thresholds, genuine_sims, impostor_sims,
                 args.threshold, args.out)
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