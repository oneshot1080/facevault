use std::collections::{HashMap, HashSet, VecDeque};

use image::RgbImage;

pub const DEFAULT_THRESHOLD: f32 = 0.36;
pub const HARD_CEILING: f32 = 0.45;
pub const DEFAULT_THRESHOLD_FLOOR: f32 = 0.20;
pub const MIN_N_FOR_DYNAMIC: usize = 3;

pub const MIN_FACE_SIDE: i32 = 48;
pub const MIN_LAPLACIAN_VARIANCE: f64 = 20.0;

/// Standard ArcFace 112x112 5-point reference landmarks.
pub const ARCFACE_DST_5PTS: [[f64; 2]; 5] = [
    [38.2946, 51.6963],
    [73.5318, 51.5014],
    [56.0252, 71.7366],
    [41.5493, 92.3655],
    [70.7299, 92.2041],
];

pub fn vec_to_bytes(v: &[f32]) -> Vec<u8> {
    let mut out = Vec::with_capacity(v.len() * 4);
    for &x in v {
        out.extend_from_slice(&x.to_le_bytes());
    }
    out
}

pub fn bytes_to_vec(bytes: &[u8]) -> Vec<f32> {
    bytes
        .chunks_exact(4)
        .map(|c| f32::from_le_bytes([c[0], c[1], c[2], c[3]]))
        .collect()
}

pub fn l2_norm(v: &[f32]) -> f32 {
    v.iter().map(|&x| x * x).sum::<f32>().sqrt()
}

pub fn l2_normalize(v: &[f32]) -> Vec<f32> {
    let n = l2_norm(v);
    if n > 0.0 && n.is_finite() {
        v.iter().map(|&x| x / n).collect()
    } else {
        v.to_vec()
    }
}

pub fn cosine_similarity(a: &[f32], b: &[f32]) -> f32 {
    if a.is_empty() || a.len() != b.len() {
        return 0.0;
    }
    let mut dot = 0.0f32;
    let mut na2 = 0.0f32;
    let mut nb2 = 0.0f32;
    for (&x, &y) in a.iter().zip(b.iter()) {
        if !x.is_finite() || !y.is_finite() {
            return 0.0;
        }
        dot += x * y;
        na2 += x * x;
        nb2 += y * y;
    }
    let denom = na2.sqrt() * nb2.sqrt();
    if denom <= 0.0 {
        0.0
    } else {
        (dot / denom).clamp(-1.0, 1.0)
    }
}

pub fn cosine_distance(a: &[f32], b: &[f32]) -> f32 {
    let na = l2_norm(a);
    let nb = l2_norm(b);
    if na == 0.0 || nb == 0.0 || a.len() != b.len() {
        return 1.0;
    }
    let dot: f32 = a.iter().zip(b.iter()).map(|(&x, &y)| x * y).sum();
    1.0 - (dot / (na * nb))
}

pub fn preset_threshold_offset(preset: &str) -> f32 {
    match preset.trim().to_ascii_lowercase().as_str() {
        "strict" => -0.04,
        "loose" => 0.04,
        _ => 0.0,
    }
}

pub fn compute_accept_threshold(member_count: usize, intra_mean: f32, intra_std: f32, k: f32) -> f32 {
    if member_count < MIN_N_FOR_DYNAMIC {
        return DEFAULT_THRESHOLD;
    }
    let dynamic = intra_mean + k * intra_std;
    dynamic.clamp(DEFAULT_THRESHOLD_FLOOR, HARD_CEILING)
}

pub fn effective_accept_threshold(
    member_count: usize,
    intra_mean: f32,
    intra_std: f32,
    k: f32,
    custom_threshold: Option<f32>,
    threshold_preset: &str,
) -> f32 {
    if let Some(custom) = custom_threshold {
        if custom.is_finite() && custom > 0.0 {
            return custom.clamp(DEFAULT_THRESHOLD_FLOOR, 0.60);
        }
    }
    let base = compute_accept_threshold(member_count, intra_mean, intra_std, k);
    let adjusted = base + preset_threshold_offset(threshold_preset);
    adjusted.clamp(DEFAULT_THRESHOLD_FLOOR, HARD_CEILING)
}

pub fn set_dispersion_score(vecs: &[Vec<f32>]) -> f32 {
    let n = vecs.len();
    if n <= 1 {
        return 0.0;
    }
    let mut sum = 0.0f32;
    let mut min_d = f32::INFINITY;
    let mut count = 0usize;
    for i in 0..n {
        for j in (i + 1)..n {
            let d = cosine_distance(&vecs[i], &vecs[j]);
            sum += d;
            if d < min_d {
                min_d = d;
            }
            count += 1;
        }
    }
    if count == 0 {
        return 0.0;
    }
    (sum / count as f32) + 0.5 * min_d
}

pub fn update_exemplar_pairs(
    pairs: &[(i64, Vec<f32>)],
    new_id: i64,
    new_vec: Vec<f32>,
    max_exemplars: usize,
    preserve_anchor: bool,
) -> Vec<(i64, Vec<f32>)> {
    if new_id > 0 && pairs.iter().any(|(id, _)| *id == new_id) {
        return pairs.to_vec();
    }
    if pairs.len() < max_exemplars {
        let mut out = pairs.to_vec();
        out.push((new_id, new_vec));
        return out;
    }

    let mut best_set = pairs.to_vec();
    let vecs: Vec<Vec<f32>> = pairs.iter().map(|(_, v)| v.clone()).collect();
    let mut best_score = set_dispersion_score(&vecs);
    let start_idx = if preserve_anchor && pairs.len() > 1 { 1 } else { 0 };

    for i in start_idx..pairs.len() {
        let mut temp_set = pairs.to_vec();
        temp_set[i] = (new_id, new_vec.clone());
        let temp_vecs: Vec<Vec<f32>> = temp_set.iter().map(|(_, v)| v.clone()).collect();
        let score = set_dispersion_score(&temp_vecs);
        if score > best_score {
            best_score = score;
            best_set = temp_set;
        }
    }
    best_set
}

pub fn pairwise_stats(vecs: &[Vec<f32>]) -> (f32, f32) {
    let mut dists = Vec::new();
    for i in 0..vecs.len() {
        for j in 0..vecs.len() {
            if i != j && vecs[i] != vecs[j] {
                dists.push(cosine_distance(&vecs[i], &vecs[j]));
            }
        }
    }
    if dists.is_empty() {
        return (0.0, 0.0);
    }
    let mean = dists.iter().sum::<f32>() / dists.len() as f32;
    let var = dists.iter().map(|&d| (d - mean) * (d - mean)).sum::<f32>() / dists.len() as f32;
    (mean, var.sqrt())
}

pub fn mean_normalized_vector(vecs: &[Vec<f32>]) -> Option<Vec<f32>> {
    if vecs.is_empty() {
        return None;
    }
    let dim = vecs[0].len();
    if dim == 0 {
        return None;
    }
    let mut acc = vec![0.0f32; dim];
    let mut count = 0usize;
    for v in vecs {
        if v.len() != dim {
            continue;
        }
        let n = l2_normalize(v);
        for (a, &b) in acc.iter_mut().zip(n.iter()) {
            *a += b;
        }
        count += 1;
    }
    if count == 0 {
        return None;
    }
    for a in &mut acc {
        *a /= count as f32;
    }
    Some(l2_normalize(&acc))
}

pub fn compute_iou(a: [f32; 4], b: [f32; 4]) -> f32 {
    let xa = a[0].max(b[0]);
    let ya = a[1].max(b[1]);
    let xb = a[2].min(b[2]);
    let yb = a[3].min(b[3]);
    let inter = (xb - xa).max(0.0) * (yb - ya).max(0.0);
    let area_a = (a[2] - a[0]).max(0.0) * (a[3] - a[1]).max(0.0);
    let area_b = (b[2] - b[0]).max(0.0) * (b[3] - b[1]).max(0.0);
    let denom = area_a + area_b - inter;
    if denom > 0.0 {
        inter / denom
    } else {
        0.0
    }
}

pub fn link_faces_to_bodies(
    faces: &[(i64, [f32; 4])],
    bodies: &[(i64, [f32; 4])],
    threshold: f32,
) -> HashMap<i64, i64> {
    let mut links = HashMap::new();
    for &(fid, fbox) in faces {
        let mut best_body: Option<i64> = None;
        let mut best_iou = 0.0f32;
        for &(bid, bbox) in bodies {
            let iou = compute_iou(fbox, bbox);
            if iou > best_iou {
                best_iou = iou;
                best_body = Some(bid);
            }
        }
        if best_iou > threshold {
            if let Some(bid) = best_body {
                links.insert(fid, bid);
            }
        }
    }
    links
}

#[derive(Clone, Debug)]
pub struct DetectedFace {
    pub bbox: [f32; 4],
    pub det_score: f32,
    pub kps: [[f32; 2]; 5],
    pub embedding: Option<Vec<f32>>,
    pub pose: Option<(f32, f32)>, // (pitch, yaw) matching InsightFace convention
}

pub fn suppress_overlapping_faces(
    faces: Vec<DetectedFace>,
    iou_threshold: f32,
    sim_threshold: f32,
) -> (Vec<DetectedFace>, Vec<DetectedFace>) {
    let mut order: Vec<usize> = (0..faces.len()).collect();
    order.sort_by(|&i, &j| {
        faces[j]
            .det_score
            .partial_cmp(&faces[i].det_score)
            .unwrap_or(std::cmp::Ordering::Equal)
    });

    let mut kept_indices: Vec<usize> = Vec::new();
    let mut discarded: Vec<DetectedFace> = Vec::new();

    for idx in order {
        let cand = &faces[idx];
        let is_dup = kept_indices.iter().any(|&kidx| {
            let exist = &faces[kidx];
            if compute_iou(cand.bbox, exist.bbox) <= iou_threshold {
                return false;
            }
            match (&cand.embedding, &exist.embedding) {
                (Some(ce), Some(ee)) => cosine_similarity(ce, ee) > sim_threshold,
                _ => false,
            }
        });
        if is_dup {
            discarded.push(cand.clone());
        } else {
            kept_indices.push(idx);
        }
    }

    let kept_set: HashSet<usize> = kept_indices.into_iter().collect();
    let kept = faces
        .into_iter()
        .enumerate()
        .filter_map(|(i, f)| if kept_set.contains(&i) { Some(f) } else { None })
        .collect();
    (kept, discarded)
}

/// Composite face quality score matching `facevault/core/quality.py` 1:1.
pub fn calculate_quality_score(img: &RgbImage, bbox: [f32; 4], pose: Option<(f32, f32)>) -> f32 {
    let w = img.width() as i32;
    let h = img.height() as i32;
    let cx1 = (bbox[0] as i32).clamp(0, w);
    let cy1 = (bbox[1] as i32).clamp(0, h);
    let cx2 = (bbox[2] as i32).clamp(0, w);
    let cy2 = (bbox[3] as i32).clamp(0, h);

    let crop_w = cx2 - cx1;
    let crop_h = cy2 - cy1;
    if crop_w < MIN_FACE_SIDE || crop_h < MIN_FACE_SIDE {
        return 0.0;
    }

    let pad_x = ((crop_w as f32) * 0.08) as i32;
    let pad_y = ((crop_h as f32) * 0.08) as i32;
    let px1 = (cx1 - pad_x).max(0);
    let py1 = (cy1 - pad_y).max(0);
    let px2 = (cx2 + pad_x).min(w);
    let py2 = (cy2 + pad_y).min(h);
    let sw = (px2 - px1).max(0) as usize;
    let sh = (py2 - py1).max(0) as usize;
    if sw < 3 || sh < 3 {
        return 0.0;
    }

    // Convert RGB crop to grayscale (standard BT.601 weights matching OpenCV BGR2GRAY)
    let mut gray = vec![0.0f64; sw * sh];
    for y in 0..sh {
        for x in 0..sw {
            let p = img.get_pixel((px1 as usize + x) as u32, (py1 as usize + y) as u32);
            gray[y * sw + x] = 0.299 * p[0] as f64 + 0.587 * p[1] as f64 + 0.114 * p[2] as f64;
        }
    }

    // 4-neighbor Laplacian kernel [0,1,0; 1,-4,1; 0,1,0] matching cv2.Laplacian(ksize=1)
    let mut sum = 0.0f64;
    let mut sum_sq = 0.0f64;
    let mut count = 0usize;
    for y in 0..sh {
        let ym1 = if y == 0 { 1.min(sh - 1) } else { y - 1 };
        let yp1 = if y + 1 >= sh { sh.saturating_sub(2) } else { y + 1 };
        for x in 0..sw {
            let xm1 = if x == 0 { 1.min(sw - 1) } else { x - 1 };
            let xp1 = if x + 1 >= sw { sw.saturating_sub(2) } else { x + 1 };
            let lap = gray[ym1 * sw + x]
                + gray[yp1 * sw + x]
                + gray[y * sw + xm1]
                + gray[y * sw + xp1]
                - 4.0 * gray[y * sw + x];
            sum += lap;
            sum_sq += lap * lap;
            count += 1;
        }
    }
    let mean = sum / count as f64;
    let laplacian_var = (sum_sq / count as f64) - mean * mean;
    if laplacian_var < MIN_LAPLACIAN_VARIANCE {
        return 0.0;
    }

    let effective_side = ((crop_w as f64) * (crop_h as f64)).sqrt();
    let scale_score = if effective_side >= 256.0 {
        1.0
    } else if effective_side >= 112.0 {
        0.6 + 0.4 * ((effective_side - 112.0) / (256.0 - 112.0))
    } else if effective_side >= MIN_FACE_SIDE as f64 {
        0.2 + 0.4 * ((effective_side - MIN_FACE_SIDE as f64) / (112.0 - MIN_FACE_SIDE as f64))
    } else {
        0.0
    }
    .clamp(0.0, 1.0);

    let blur_score = (laplacian_var / 500.0).min(1.0);
    let pose_score = match pose {
        Some((yaw, pitch)) => {
            let dev = ((yaw as f64).powi(2) + (pitch as f64).powi(2)).sqrt();
            (1.0 - dev / 45.0).max(0.0)
        }
        None => 0.0,
    };

    (0.2 * scale_score + 0.5 * blur_score + 0.3 * pose_score) as f32
}

/// Fast geometric yaw & pitch estimation (degrees) from SCRFD 5-point landmarks.
pub fn estimate_pose_from_5kps(kps: &[[f32; 2]; 5]) -> (f32, f32) {
    let le = kps[0];
    let re = kps[1];
    let nose = kps[2];
    let lm = kps[3];
    let rm = kps[4];

    let eye_mid_x = (le[0] + re[0]) * 0.5;
    let eye_mid_y = (le[1] + re[1]) * 0.5;
    let mouth_mid_y = (lm[1] + rm[1]) * 0.5;
    let eye_dist = ((re[0] - le[0]).hypot(re[1] - le[1])).max(1.0);
    let eye_mouth_dist = (mouth_mid_y - eye_mid_y).abs().max(1.0);

    // Yaw: horizontal displacement of nose from eye midpoint normalized by inter-ocular distance
    let yaw = (((nose[0] - eye_mid_x) / (eye_dist * 0.5)) * 45.0).clamp(-90.0, 90.0);
    // Pitch: vertical ratio of nose between eyes and mouth (frontal ratio ~0.48)
    let ratio = (nose[1] - eye_mid_y) / eye_mouth_dist;
    let pitch = ((ratio - 0.48) * 90.0).clamp(-90.0, 90.0);
    (pitch, yaw)
}

/// Exact 2D Umeyama similarity transform mapping `src` -> `dst` (`[a, -b, tx; b, a, ty]`).
pub fn estimate_similarity_transform(src: &[[f32; 2]; 5], dst: &[[f64; 2]; 5]) -> [f64; 6] {
    let n = 5.0;
    let mut sx = 0.0;
    let mut sy = 0.0;
    let mut dx = 0.0;
    let mut dy = 0.0;
    for i in 0..5 {
        sx += src[i][0] as f64;
        sy += src[i][1] as f64;
        dx += dst[i][0];
        dy += dst[i][1];
    }
    sx /= n;
    sy /= n;
    dx /= n;
    dy /= n;

    let mut var_src = 0.0;
    let mut a_num = 0.0;
    let mut b_num = 0.0;
    for i in 0..5 {
        let xs = src[i][0] as f64 - sx;
        let ys = src[i][1] as f64 - sy;
        let xd = dst[i][0] - dx;
        let yd = dst[i][1] - dy;
        var_src += xs * xs + ys * ys;
        a_num += xs * xd + ys * yd;
        b_num += xs * yd - ys * xd;
    }

    if var_src < 1e-12 {
        return [1.0, 0.0, 0.0, 0.0, 1.0, 0.0];
    }
    let a = a_num / var_src;
    let b = b_num / var_src;
    let tx = dx - (a * sx - b * sy);
    let ty = dy - (b * sx + a * sy);
    // Row 0: a*x - b*y + tx
    // Row 1: b*x + a*y + ty
    [a, -b, tx, b, a, ty]
}

/// Bilinear affine warp of an RGB image into a 112x112 ArcFace aligned crop.
pub fn warp_face_112x112(img: &RgbImage, kps: &[[f32; 2]; 5]) -> RgbImage {
    let m = estimate_similarity_transform(kps, &ARCFACE_DST_5PTS);
    let det = m[0] * m[4] - m[1] * m[3];
    let mut out = RgbImage::new(112, 112);
    if det.abs() < 1e-12 {
        return out;
    }
    let inv0 = m[4] / det;
    let inv1 = -m[1] / det;
    let inv3 = -m[3] / det;
    let inv4 = m[0] / det;
    let inv2 = -(inv0 * m[2] + inv1 * m[5]);
    let inv5 = -(inv3 * m[2] + inv4 * m[5]);

    let w = img.width() as i32;
    let h = img.height() as i32;

    for y in 0..112u32 {
        let yf = y as f64;
        for x in 0..112u32 {
            let xf = x as f64;
            let sx = inv0 * xf + inv1 * yf + inv2;
            let sy = inv3 * xf + inv4 * yf + inv5;
            let x0 = sx.floor() as i32;
            let y0 = sy.floor() as i32;
            let fx = sx - x0 as f64;
            let fy = sy - y0 as f64;

            if x0 < -1 || y0 < -1 || x0 >= w || y0 >= h {
                continue;
            }
            let sample = |ix: i32, iy: i32| -> [f64; 3] {
                if ix < 0 || iy < 0 || ix >= w || iy >= h {
                    [0.0, 0.0, 0.0]
                } else {
                    let p = img.get_pixel(ix as u32, iy as u32);
                    [p[0] as f64, p[1] as f64, p[2] as f64]
                }
            };
            let p00 = sample(x0, y0);
            let p10 = sample(x0 + 1, y0);
            let p01 = sample(x0, y0 + 1);
            let p11 = sample(x0 + 1, y0 + 1);

            let mut rgb = [0u8; 3];
            for c in 0..3 {
                let top = p00[c] * (1.0 - fx) + p10[c] * fx;
                let bot = p01[c] * (1.0 - fx) + p11[c] * fx;
                let val = top * (1.0 - fy) + bot * fy;
                rgb[c] = val.round().clamp(0.0, 255.0) as u8;
            }
            out.put_pixel(x, y, image::Rgb(rgb));
        }
    }
    out
}

/// Unit-sphere DBSCAN (eps = 0.3) matching `refinement_runner.py` 1:1.
pub fn run_dbscan_refinement(face_embeddings: &HashMap<i64, Vec<f32>>) -> Vec<HashSet<i64>> {
    if face_embeddings.len() < 2 {
        return Vec::new();
    }
    let mut face_ids: Vec<i64> = face_embeddings.keys().copied().collect();
    face_ids.sort_unstable();
    let n = face_ids.len();
    let normalized: Vec<Vec<f32>> = face_ids
        .iter()
        .map(|fid| l2_normalize(&face_embeddings[fid]))
        .collect();

    if n == 2 {
        let diff_sq: f32 = normalized[0]
            .iter()
            .zip(normalized[1].iter())
            .map(|(a, b)| (a - b) * (a - b))
            .sum();
        if diff_sq.sqrt() <= 0.3 {
            return vec![face_ids.into_iter().collect()];
        }
    }

    let mut adj: Vec<Vec<usize>> = vec![Vec::new(); n];
    for i in 0..n {
        for j in (i + 1)..n {
            let dot: f32 = normalized[i]
                .iter()
                .zip(normalized[j].iter())
                .map(|(a, b)| a * b)
                .sum::<f32>()
                .clamp(-1.0, 1.0);
            let dist = (2.0 - 2.0 * dot).max(0.0).sqrt();
            if dist <= 0.3 {
                adj[i].push(j);
                adj[j].push(i);
            }
        }
    }

    let mut labels = vec![-1i32; n];
    let mut visited = vec![false; n];
    let mut current_label = 0i32;
    // Complete-linkage diameter guard: no two faces merged into the same refinement
    // cluster may exceed cosine distance 0.35 (prevents single-linkage chaining across identities).
    let max_cluster_diameter = 0.35f32;

    for i in 0..n {
        if visited[i] {
            continue;
        }
        visited[i] = true;
        if adj[i].is_empty() {
            labels[i] = -1;
            continue;
        }
        let mut queue = VecDeque::new();
        let mut in_queue = vec![false; n];
        let mut comp = vec![i];
        for &nb in &adj[i] {
            if !visited[nb] && !in_queue[nb] {
                in_queue[nb] = true;
                queue.push_back(nb);
            }
        }
        while let Some(curr) = queue.pop_front() {
            if visited[curr] {
                continue;
            }
            let within_diameter = comp
                .iter()
                .all(|&m| cosine_distance(&normalized[curr], &normalized[m]) <= max_cluster_diameter);
            if !within_diameter {
                continue;
            }
            visited[curr] = true;
            comp.push(curr);
            for &nb in &adj[curr] {
                if !visited[nb] && !in_queue[nb] {
                    in_queue[nb] = true;
                    queue.push_back(nb);
                }
            }
        }
        if comp.len() == 1 {
            labels[i] = -1;
        } else {
            for idx in comp {
                labels[idx] = current_label;
            }
            current_label += 1;
        }
    }

    let mut grouped: HashMap<i32, HashSet<i64>> = HashMap::new();
    let mut result = Vec::new();
    for (idx, &fid) in face_ids.iter().enumerate() {
        let lbl = labels[idx];
        if lbl == -1 {
            let mut s = HashSet::new();
            s.insert(fid);
            result.push(s);
        } else {
            grouped.entry(lbl).or_default().insert(fid);
        }
    }
    result.extend(grouped.into_values());
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn threshold_and_exemplar_math() {
        assert!((compute_accept_threshold(2, 0.25, 0.05, 1.5) - DEFAULT_THRESHOLD).abs() < 1e-6);
        assert!((compute_accept_threshold(5, 0.25, 0.05, 1.5) - 0.325).abs() < 1e-6);
        assert!((compute_accept_threshold(5, 0.40, 0.10, 1.5) - HARD_CEILING).abs() < 1e-6);
        assert!((compute_accept_threshold(5, 0.10, 0.01, 1.5) - DEFAULT_THRESHOLD_FLOOR).abs() < 1e-6);
        assert!((effective_accept_threshold(5, 0.25, 0.05, 1.5, Some(0.41), "strict") - 0.41).abs() < 1e-6);
        assert!((effective_accept_threshold(2, 0.25, 0.05, 1.5, None, "strict") - 0.32).abs() < 1e-6);
        assert!((effective_accept_threshold(2, 0.25, 0.05, 1.5, None, "loose") - 0.40).abs() < 1e-6);

        let a = vec![1.0, 0.0, 0.0];
        let b = vec![0.0, 1.0, 0.0];
        assert!((cosine_distance(&a, &a) - 0.0).abs() < 1e-6);
        assert!((cosine_distance(&a, &b) - 1.0).abs() < 1e-6);
    }

    #[test]
    fn dbscan_resists_single_linkage_chaining() {
        // Construct a chain of 6 unit vectors spaced ~0.24 rad apart (each step <= 0.3 Euclidean)
        // Endpoints are ~1.2 rad apart (cosine distance ~0.64), so they must NOT end up in one cluster!
        let mut map = HashMap::new();
        for i in 0..6i64 {
            let theta = (i as f32) * 0.24;
            map.insert(i + 1, vec![theta.cos(), theta.sin(), 0.0]);
        }
        let clusters = run_dbscan_refinement(&map);
        assert!(
            !clusters.iter().any(|c| c.contains(&1) && c.contains(&6)),
            "Chaining merged distant endpoints into one cluster: {:?}",
            clusters
        );
    }

    #[test]
    fn dbscan_clusters_close_vectors_and_separates_orthogonal() {
        let mut map = HashMap::new();
        map.insert(1, vec![1.0, 0.0, 0.0]);
        map.insert(2, vec![0.99, 0.05, 0.0]);
        map.insert(3, vec![0.0, 1.0, 0.0]);
        let clusters = run_dbscan_refinement(&map);
        assert!(clusters.iter().any(|c| c.contains(&1) && c.contains(&2) && !c.contains(&3)));
        assert!(clusters.iter().any(|c| c.len() == 1 && c.contains(&3)));
    }
}
