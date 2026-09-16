# Báo cáo Benchmark & Tối ưu hoá Hệ thống FaceVault

*Ngày thực hiện: 2026-09-16 15:30:01*
*Hệ điều hành: Windows | CPU: 12th Gen Intel Core i7-12700H | GPU: Intel Arc A370M*

---
## 1. Hiệu năng Suy luận AI & Phần cứng (Image Inference)
| Backend | Provider Thực tế | Thời gian Khởi tạo | Tốc độ (FPS) | Độ trễ TB | P50 | P95 | Độ tin cậy TB | Quality TB |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **DIRECTML** | `dml` | 2.55s | **8.5 FPS** | 116.4ms | 115.4ms | 123.3ms | 0.825 | 0.299 |
| **CPU** | `cpu` | 4.8s | **0.2 FPS** | 4514.3ms | 4511.2ms | 4647.4ms | 0.825 | 0.299 |

## 3. Phân bố Khoảng cách & Ngưỡng Định danh (Clustering Distance)
- **Khoảng cách cùng người (Intra-class):** Mean = `0.531` | Std = `0.236`
- **Khoảng cách khác người (Inter-class):** Mean = `0.921` | Std = `0.079`
- **Ngưỡng điểm cân bằng sai số (Equal Error Rate - EER):** `0.65`

## 4. Các Profile Cấu hình Đề xuất
### ❖ Profile: Fast
*Ưu tiên tốc độ tối đa để quét và nhập thư viện dung lượng lớn hàng chục ngàn ảnh.*
- **GPU Backend:** `directml`
- **Accept Threshold:** `0.44` (Preset: `loose`)
- **Subcluster Split Threshold:** `0.4`
- **Video Frame Sampling:** `5` frames (Cosine Thresh: `0.4`)
- **Quality Gate:** Min side = `48px`, Min Laplacian = `20.0`

### ❖ Profile: Balanced (Khuyên dùng)
*Điểm cân bằng lý tưởng nhất được tối ưu riêng cho GPU Intel Arc A370M + CPU i7-12700H.*
- **GPU Backend:** `directml`
- **Accept Threshold:** `0.55` (Preset: `normal`)
- **Subcluster Split Threshold:** `0.49`
- **Video Frame Sampling:** `8` frames (Cosine Thresh: `0.35`)
- **Quality Gate:** Min side = `48px`, Min Laplacian = `20.0`

### ❖ Profile: High-Accuracy
*Ưu tiên độ chính xác cao nhất, loại trừ tuyệt đối việc gộp nhầm người, nhận diện góc khó.*
- **GPU Backend:** `directml`
- **Accept Threshold:** `0.54` (Preset: `strict`)
- **Subcluster Split Threshold:** `0.46`
- **Video Frame Sampling:** `11` frames (Cosine Thresh: `0.32`)
- **Quality Gate:** Min side = `48px`, Min Laplacian = `25.0`
