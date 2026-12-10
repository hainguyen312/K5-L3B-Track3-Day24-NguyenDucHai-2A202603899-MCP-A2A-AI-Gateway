# Báo cáo Day 24 · Track 3 · Nguyen Duc Hai · 2A202603899

Fork: https://github.com/hainguyen312/K5-L3B-Track3-Day24-NguyenDucHai-2A202603899-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `0484c91` ("Du doan thi nghiem", 2026-12-10 16:01:26 +07:00 = 09:01:26Z). Lần chạy
thí nghiệm đầu tiên (`fault=0`) được ghi trong `results/runs.csv` lúc 09:01:35Z, tức sau commit.
Nội dung mục 0 phía trên giữ nguyên như lúc commit; phần đối chiếu dưới đây viết sau khi chạy.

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

| Điều kiện | `retries` dự đoán → đo | `fallback_cases` dự đoán → đo | `requests` dự đoán → đo |
|---|---|---|---|
| `fault=0` | 0 → 0 | 0 → 0 | 361 → 361 |
| `fault=0.05` | ≈19 → 15 | 0 → 0 | 361 → 361 |
| `fault=0.2` | ≈87 → 95 | ≈3 → 3 | giảm vài lời gọi → 357 (giảm 4) |

Cả ba dự đoán nằm trong khoảng đã nêu; không có dự đoán sai về cơ chế. Chênh lệch về độ lớn:

- `fault=0.05`: đo 15 retry, thấp hơn kỳ vọng 19 (thấp hơn 21 %). Số lỗi tiêm là biến ngẫu nhiên
  nhị thức: với 361 lời gọi và p ≈ 0,05 thì độ lệch chuẩn ≈ √(361 × 0,05 × 0,95) ≈ 4,1, nên 15 chỉ
  lệch khoảng 1 độ lệch chuẩn. Đây là nhiễu lấy mẫu, không phải cơ chế khác.
- `fault=0.2`: đo 95 retry, cao hơn kỳ vọng 87 (cao hơn 9 %). Độ lệch chuẩn của số lỗi tiêm ở
  mức này ≈ √(361 × 0,2 × 0,8) ≈ 7,6, nên chênh 8 retry cũng chỉ khoảng 1 độ lệch chuẩn: nhiễu lấy
  mẫu. Số fallback đo được (3) trùng kỳ vọng 361 × 0,008 = 2,9.
- `requests` ở `fault=0.2` giảm đúng như dự đoán: 361 → 357 vì 3 case dừng ở lời gọi lỗi và bỏ các
  lời gọi phía sau (L3A_MOCK_043 mất `get_policy`; L3A_MOCK_053 mất `get_order_items` và
  `get_policy`; L3A_MOCK_081 mất `get_policy`: tổng 4).

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`). Cả ba lần chạy cùng code (`workflow_sha = 723ef9b74b41`), cùng 100 case.

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | 723ef9b74b41 | 361 | 361 | 0 | 0 | 0 |
| `fault=0.05` | 723ef9b74b41 | 361 | 376 | 15 | 0 | 0 |
| `fault=0.2` | 723ef9b74b41 | 357 | 452 | 95 | 3 | 3 |

Lần chạy chấm điểm là `final` (server khởi động lại không `--fault-rate`): 361 requests, 361
server_calls, 0 retry, 0 fallback.

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Ở `fault=0.05`, 15 lỗi 503 tiêm vào đều được retry
  che hết: `failures = 0`, `fallback_cases = 0`, kết quả 100 case giống `fault=0`. Ở `fault=0.2`,
  server tiêm 98 lỗi 503 (95 lần được retry + 3 lần thử cuối cùng vẫn lỗi); retry cứu được
  354/357 lời gọi logic (99,2 %), nhưng 3/100 case (3 %) rơi về fallback. Với 3 lần
  thử, xác suất một lời gọi thất bại hẳn là f³: 0,000125 ở `fault=0.05` (kỳ vọng 0,05 lời gọi trên
  361) và 0,008 ở `fault=0.2` (kỳ vọng 2,9). Fallback bắt đầu xuất hiện khi 361 × f³ tiến gần 1,
  tức khoảng f ≈ 0,14.
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?** `requests` đếm lời
  gọi logic của agent, `server_calls` đếm từng lần thử thật sự tới server; mỗi retry là một lần thử
  thêm cho cùng một lời gọi logic. Không có cache hit (`cache_hits = 0`), nên
  `server_calls = requests + retries`: `fault=0.05`: 376 = 361 + 15 (nhiều hơn 4,2 %);
  `fault=0.2`: 452 = 357 + 95 (nhiều hơn 26,6 %). Ở `fault=0` hai số bằng nhau (361 = 361).
- **Case nào bị fallback ở `fault=0.2`, và ảnh hưởng gì?** L3A_MOCK_043 (`get_payments` hết 3 lần
  thử), L3A_MOCK_053 (`get_shipment`), L3A_MOCK_081 (`get_refunds`). CLI ghi cho cả ba
  `insufficient_evidence` / `needs_investigation`, confidence 0,2, hoàn 0 BRL và không trích
  evidence nào. Ở lần `final` (`fault=0`) ba case này lần lượt là `unavailable_order_paid` (hoàn
  61,19 BRL), `late_delivery_logistics` (hoàn 16,11 BRL freight) và `refund_failed` (hoàn lại
  99,34 BRL). Vậy fallback an toàn (không đoán, không hoàn sai) nhưng làm khách đáng được hoàn
  176,64 BRL không nhận gì trong lần chạy đó, và mất điểm nghiệp vụ/evidence của 3 case. Vì thế
  bài nộp được chấm theo lần `final` chạy với server không lỗi.

## 2. Naive so với resilient (`day24 simulate`)

```text
scenario           naive   calls | resilient calls retry dedup llm           detail
-----------------------------------------------------------------------------------
happy_path         OK          4 | OK            4     0     0 -
transient_timeout  CRASH       2 | OK            3     1     0 -             naive: TimeoutError: MCP tool get_payments timed out
server_503_twice   CRASH       1 | OK            4     2     0 -             naive: RuntimeError: MCP tool get_order failed: 503 service unavailable
hung_call          OK          2 | OK            3     1     0 -
full_outage        CRASH       2 | FALLBACK      4     2     0 -             transient -> insufficient_evidence
not_found          CRASH       1 | FALLBACK      1     0     0 -             not_found -> insufficient_evidence
bad_response       CRASH       2 | FALLBACK      2     0     0 -             invalid_response -> insufficient_evidence
duplicate_calls    OK          5 | OK            2     0     3 -
llm_primary_down   CRASH       1 | OK            1     0     0 secondary     naive: LLMError: overloaded
llm_bad_json       CRASH       1 | OK            1     0     0 secondary     naive: ValueError: no JSON object in response
llm_all_down       CRASH       1 | FALLBACK      1     0     0 rule_fallback LLM down -> rule
```

Trên 11 kịch bản: hệ naive crash 8/11, hệ resilient không crash kịch bản nào (7 OK, 4 FALLBACK có
kiểm soát).

Hai kịch bản cụ thể và cơ chế sửa trong `resilience.py`:

- **`server_503_twice` (naive crash sau 1 lời gọi)**: `get_order` trả 503 hai lần liên tiếp. Naive
  ném `RuntimeError` và bỏ cả case. Resilient: `classify()` thấy chuỗi `503`/`unavailable` thuộc
  `TRANSIENT_MARKERS` → `ErrorKind.TRANSIENT`; `_call_with_retry` chờ theo
  `RetryPolicy.delay()` (exponential backoff 0,5 s → 1 s, jitter ±25 %) rồi thử lại; lần thứ 3 thành
  công: 4 lời gọi server, 2 retry, case OK. Đây cũng là cơ chế đã che 15 lỗi ở `fault=0.05`.
- **`duplicate_calls` (naive gọi trùng)**: agent hỏi cùng `(case_id, tool, args)` 5 lần. Naive gửi
  5 lời gọi tới server, mỗi lời gọi sinh một `evidence_ref` mới trong audit. Resilient tính
  `idempotency_key()` (SHA-256 của case_id + tool + args), lời gọi đầu tới server, các lời gọi sau
  lấy từ `_results` (cache) hoặc nhập vào future đang bay (`_inflight`): chỉ 2 lời gọi server,
  3 lần dedup, mọi agent thấy cùng một ref. Kết hợp `forget_case()` nên cache không vượt case.
- Khi lỗi kéo dài (`full_outage`), retry có giới hạn (`max_attempts = 3`) dừng lại, ném
  `GatewayError`, và CLI ghi `insufficient_evidence` thay vì đoán: đúng hành vi đã thấy ở 3 case
  fallback của `fault=0.2`.

## 3. Phân tích 3 case

Ref dưới đây lấy từ lần chạy `final`.

### 3.1 Một case `insufficient_evidence`: L3A_MOCK_007

- **Lời khách**: "I paid for order 17730abfa8d9d28e57620c6e99043790 and never heard back. What
  happened?" Khách nói đã trả tiền nhưng không nêu số tiền hay vấn đề cụ thể.
- **Agent và tool**: coordinator giao `LOOKUP_ORDER` cho order-agent; `get_order` trả
  `{"order_id": ..., "found": false}` kèm warning "entity not found in source system"
  (`ev_MOCK_M4p1GRdX_rGUZdMVgbbdslgTFHTg38Th`). Order-agent handoff `ORDER_NOT_FOUND`, coordinator
  dừng điều tra: không gọi `get_payments` hay `get_shipment` vì đơn không tồn tại thì không có
  payment/shipment nào để kiểm.
- **Kết luận**: `insufficient_evidence`, `needs_investigation`, confidence 0,3, hoàn 0 BRL, hành
  động `REQUEST_ORDER_DETAILS_FROM_CUSTOMER` + `ESCALATE_TO_MANUAL_REVIEW`. Evidence trích dẫn duy
  nhất là ref `found=false`: bằng chứng của sự vắng mặt.
- **Vì sao không phải `unsupported_claim`**: `unsupported_claim` cần evidence *nói ngược* lời khách
  (ví dụ đơn có thật và giao đúng hạn). Ở đây không có evidence nào về giao dịch: có thể khách gõ
  sai mã đơn, nên kết luận đúng là "chưa đủ evidence", không phải "khách sai". Cả 9 case
  `ORDER_NOT_FOUND` (007, 019, 027, 028, 031, 036, 042, 061, 079) đi cùng nhánh này.

### 3.2 Một case có `data_conflicts`: L3A_MOCK_022

- **Lời khách**: "Order e6b23db7... arrived 11 days late. I want compensation."
- **Agent và tool**:
  - order-agent `get_order` (`ev_MOCK__E_BP7yGbYcTKphOb5vmsDtRVIE30ppe`):
    `order_delivered_customer_date = 2017-05-17 09:30:02`, hẹn `2017-05-12`.
  - shipment-agent `get_shipment` (`ev_MOCK_RfVou94SW1cWUn2yS3ydIe1pfnUYcvtg`):
    `delivered_at = 2017-05-18 18:30:02` → lệch với order, handoff `SHIPMENT_CONFLICT`.
  - policy-agent `get_policy(data_sources)` (`ev_MOCK_bgbM11181daiUlB8yaLi8T6xYUDZmEPH`): "Carrier
    tracking (shipment) is authoritative over the order record" → chọn `shipment`.
  - order-agent `get_order_items` (`ev_MOCK_QbUVEbeDNVQz20spRWD9gMXxcYfisUVv`): 2 seller,
    `shipping_limit_date` muộn nhất `2017-04-26 21:01:54`, tổng freight 32,65 BRL.
  - policy-agent `get_policy(late_delivery)` (`ev_MOCK_WH3lYdgxMcKcDMEJHa6zojXOO8v-fzi7`).
- **Suy luận**: theo ngày lịch, 2017-05-18 > 2017-05-12 → trễ 6 ngày (theo order record là 5 ngày);
  khách nói 11 ngày là phóng đại, nhưng đơn vẫn trễ thật. Bàn giao cho hãng
  `2017-05-04 11:36:47` sau hạn `2017-04-26 21:01:54` → lỗi seller.
- **Kết luận**: `late_delivery_seller`, `action_required`, confidence 0,85 (hạ từ 0,92 vì có xung đột
  nguồn), hoàn 32,65 BRL freight (entity = order_id), bên chịu trách nhiệm là 2 seller của đơn.
  `data_conflicts = [{field: delivery_date, sources: [order, shipment], selected_source: shipment,
  resolution_code: CARRIER_TRACKING_AUTHORITATIVE}]`. Ở case này cả hai nguồn đều cho kết luận
  "trễ", nên xung đột không đổi `primary_issue` nhưng đổi số ngày trễ (5 hay 6).

### 3.3 Một case tôi không chắc: L3A_MOCK_033

- **Lời khách**: "Order cdd1432a... arrived more than a week late, I want a refund of the shipping."
- **Evidence**: `get_order` (`ev_MOCK_kCGpLFVn8kxotEw2wvSX9u98C9LnQhf_`), `get_shipment`
  (`ev_MOCK_scDqN-n04v2WkWPPBwzyye9hVPVCVy0p`): giao `2018-05-18`, hẹn `2018-05-23` → giao **sớm**
  5 ngày; `get_policy(late_delivery)` (`ev_MOCK_-n2DHZsOupKejgLSGMBVmXGcrKrIG5B8`).
- **Kết luận của tôi**: `unsupported_claim`, `no_action`, confidence 0,92, hoàn 0 BRL.
- **Vì sao không chắc**:
  1. Seller bàn giao `2018-05-17 14:56:00`, *sau* `shipping_limit_date` `2018-05-17 03:15:15`
     (cùng ngày, muộn giờ). Policy chỉ gán lỗi seller "khi đơn trễ", nên tôi không xét lỗi seller
     cho đơn giao đúng hạn và không lấy `get_order_items`. Nếu đáp án muốn ghi nhận vi phạm SLA bàn
     giao của seller (ví dụ cause phụ hay hành động cảnh báo seller) thì output của tôi thiếu.
  2. `responsible_parties` của các case `no_action` (`unsupported_claim`, `valid_split_payment`)
     tôi chọn `customer` (lời khai sai); đáp án có thể để trống hoặc dùng `unknown`. Tương tự, với
     `payment_mismatch` tôi chọn `platform` và `entity_id` là `payment_reference` của lần capture
     thu thừa, còn `duplicate_charge` chọn `payment_provider`: policy không nói rõ bên chịu trách
     nhiệm cho hai loại này.
- **Sẽ sửa thế nào**: thêm `claim_assessments` để tách "khách nói trễ" (unsupported) khỏi "seller bàn
  giao muộn" (supported, nhưng không gây trễ); và khi scorer công bố breakdown public, đối chiếu
  thành phần `consistency`/`semantic` để chọn lại bên chịu trách nhiệm cho các case `no_action`.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, một hệ quả cụ thể cho kết luận:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Mỗi case chỉ có đúng một vấn đề "sạch" (phân bố kết quả của tôi: 10 `canceled_order_paid` + 9 cho mỗi loại còn lại), mọi payment đều `captured`, mọi refund `pending` đều còn trong SLA. Cây quyết định của tôi chưa bị thử với case có hai vấn đề cùng lúc (ví dụ vừa trễ vừa thu thừa) hay refund `pending` quá hạn, nên độ chính xác đo trên bộ này không chứng minh được độ chính xác trên dữ liệu vận hành thật. |
| Lời khiếu nại sinh từ mẫu câu | Khoảng 18 mẫu câu tiếng Anh cố định, nên 4 regex trong `read_intents` đủ để chọn nhánh cho 100/100 case. Với tin nhắn thật (tiếng Bồ Đào Nha, nhiều ý, sai chính tả) regex sẽ chọn sai nhánh thường xuyên hơn; khi đó cần LLM qua `llm_gateway.py` có rule fallback, và nhánh "giả thuyết không rõ" sẽ tốn tới 8 lời gọi/case thay vì 3,61. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi 503 độc lập, đều theo từng lời gọi và không có độ trễ mạng, nên công thức f³ dự đoán đúng 3 fallback ở `fault=0.2`. Lỗi thật thường theo đợt (outage vài phút, rate-limit theo thời gian): 3 lần thử trong khoảng 1,5 s (2 lần chờ 0,5 s và 1 s) sẽ không che được, và số fallback thật có thể lớn hơn nhiều so với 3/100 đo được ở đây. |
| Chấm bằng scorer so với đáp án có sẵn | Tôi không thấy đáp án hay điểm từng case, nên các lựa chọn không có trong policy (bên chịu trách nhiệm của `payment_mismatch`/`duplicate_charge`, `entity_id` của dòng hoàn tiền, mã cause/action) là phỏng đoán có lý do; scorer cũng chỉ đo khớp với đáp án, không đo khách hàng thật có hài lòng hay không. |

## 5. Ghi nhận hỗ trợ

- **AI**: Claude Code (Claude Opus 5.5) hỗ trợ đọc tài liệu đề, dựng môi trường, khảo sát dữ liệu qua
  MCP (dùng một server riêng ở cổng khác, audit ghi ra thư mục tạm, không lẫn vào
  `mock-data/audit.jsonl` của bài), viết `workflow.py`, `ARCHITECTURE.md` và bản nháp báo cáo này.
  Bài bonus MCP Apps (`advanced/`) cũng do Claude Code viết: server, UI, host demo, test và
  script chụp ảnh. Tôi đã đọc lại và giải thích được từng nhánh quyết định trong `workflow.py`.
- **Tài liệu**: README, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`, `RUBRIC.md`,
  `RULES.md`, JSON Schema trong `contracts/`, nội dung 5 topic của `get_policy`.
- **Người đã trao đổi**: không trao đổi với bạn học về bài này.

## 6. Bonus (nếu làm)

**Bài 1 · MCP Apps** (`advanced/`, hướng dẫn chạy trong [advanced/README.md](../../advanced/README.md)).
Không làm bài 2 (AG-UI).

- **Server `case-review`** (`advanced/case_review/server.py`): `MCPServer` + extension `Apps` của
  `mcp` 2.3.0. Chỉ đọc `outputs/` và `traces/`; chỉ ghi `review/flags.jsonl`.
  - `review_case(case_id)` gắn `ui://case-review/review.html`, trả `structuredContent` gồm
    assessment, refund lines, bên chịu trách nhiệm, `data_conflicts`, timeline trace, và mỗi
    `evidence_ref` kèm agent đã `tool_result_consumed` nó (hoặc "không liên kết"). Phần `content`
    là bản tóm tắt text cho host không hỗ trợ Apps.
  - `flag_case(case_id, reason_code)` với `visibility = ["app"]`, idempotent.
  - `list_cases()`, `list_flagged()` cho model.
- **UI** (`review.html`): HTML thuần tự chứa, handshake `ui/initialize` →
  `ui/notifications/initialized`, nhận `tool-input`/`tool-result`, gọi `flag_case` qua
  `tools/call`, báo `size-changed`; chỉ nhận message từ `window.parent`, render bằng `textContent`.
- **Test** (`advanced/tests/test_case_review.py`, client in-process `Client(server)`): 12 test PASS,
  gồm đủ 5 tiêu chí:
  - `_meta.ui` có `resourceUri` và `visibility=["app"]`;
  - resource trả MIME `text/html;profile=mcp-app`;
  - phát hiện được ref không liên kết;
  - 6 dạng `case_id` xấu (ví dụ `../secrets`) bị từ chối;
  - `flag_case` hai lần chỉ ra 1 dòng, kể cả 5 lời gọi đồng thời chỉ ra 1 dòng.
- **Demo**: host tối giản (`demo_host.py`, iframe `sandbox="allow-scripts"`) chạy trong Chrome qua
  `demo_capture.py`. Đã duyệt 3 case (L3A_MOCK_007, L3A_MOCK_022, L3A_MOCK_033) và đánh dấu
  L3A_MOCK_033 là `WRONG_RESPONSIBLE_PARTY` (xem mục 3.3).
  - Bấm lần thứ hai: UI báo "Đã đánh dấu từ trước", `review/flags.jsonl` vẫn 1 dòng.
  - Phía model gọi `flag_case`: host trả 403.

![Host demo: danh sách case, khung app và log JSON-RPC](../../advanced/case_review/demo/0_host_overview.png)

![L3A_MOCK_022: xung đột delivery_date, 5 evidence ref đều có agent](../../advanced/case_review/demo/2_L3A_MOCK_022.png)

![L3A_MOCK_033: đã đánh dấu, lần bấm thứ hai không ghi trùng](../../advanced/case_review/demo/3_L3A_MOCK_033.png)
