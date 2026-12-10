# Báo cáo Day 24 · Track 3 · Nguyen Duc Hai · 2A202603899

Fork: https://github.com/hainguyen312/K5-L3B-Track3-Day24-NguyenDucHai-2A202603899-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: (mã commit ghi sau khi commit, xem `git log -- report/individual/2A202603899_NguyenDucHai.md`)

Cơ sở tính: lần chạy `dev` (server không lỗi) có `requests = 361` lời gọi logic cho 100 case
(khoảng 3,6 lời gọi/case). Server tiêm lỗi `503` độc lập cho mỗi lời gọi với xác suất `f`.
`RetryPolicy` thử tối đa 3 lần, nên một lời gọi logic:

- sinh thêm 1 retry với xác suất `f` và thêm 1 retry nữa với xác suất `f²` → kỳ vọng
  `retries ≈ 361 × (f + f²)`;
- chỉ thất bại hẳn (raise `GatewayError`, CLI ghi fallback cho cả case) khi cả 3 lần đều lỗi:
  xác suất `f³` → kỳ vọng `failures ≈ 361 × f³`;
- `server_calls = requests + retries` (cache idempotency không có hit vì mỗi agent gọi mỗi
  `(case_id, tool, args)` một lần).

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi tiêm; giống lần `dev`: 361 requests = 361 server_calls |
| `fault=0.05` | khoảng 19 (361 × 0,0525; dao động 10–30) | 0 | `f³ = 0,000125` → kỳ vọng 0,05 lời gọi thất bại hẳn trên 361: retry che hết |
| `fault=0.2` | khoảng 87 (361 × 0,24; dao động 65–110) | khoảng 3 (0–6) | `f³ = 0,008` → kỳ vọng 2,9 lời gọi hết 3 lần thử; mỗi lời gọi đó làm cả case rơi về fallback, và case bị bỏ dở nên `requests` giảm nhẹ (vài lời gọi) |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

<điền>

## 6. Bonus (nếu làm)

<điền>
