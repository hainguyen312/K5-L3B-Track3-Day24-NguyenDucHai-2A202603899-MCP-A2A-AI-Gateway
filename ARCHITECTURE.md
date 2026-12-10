# Architecture Record · Day 24 · Track 3

Thiết kế của `src/student_agent/workflow.py` (Nguyen Duc Hai, 2A202603899). Tài liệu chỉ ghi các
quyết định kiểm chứng được qua code, output và trace; không ghi prompt hay nội dung suy luận.

## 1. System overview

```text
inputs/<case_id>.json
      │  (CLI ghi case_received)
      ▼
Coordinator ── read_intents(message) ──► giả thuyết: CANCELED / UNAVAILABLE / PAYMENT / DELIVERY
      │
      ├─► order-agent     get_order ──────────────► ORDER_NOT_FOUND ─► insufficient_evidence
      │                   get_order_items (khi cần tiền hàng, item, shipping_limit_date)
      │
      ├─ order_status ∈ {canceled, unavailable}
      │     ├─► refund-agent   get_refunds ─► failed/pending ─► policy-agent get_policy(refund_sla)
      │     └─► payment-agent  get_payments ─► policy-agent get_policy(refund)
      │
      ├─ intent PAYMENT ─► order-agent items + payment-agent ─► policy-agent get_policy(payments)
      │
      └─ intent DELIVERY ─► shipment-agent get_shipment
                              ├─ lệch nguồn ─► policy-agent get_policy(data_sources)
                              ├─ không trễ  ─► policy-agent get_policy(late_delivery) ─► unsupported_claim
                              └─ trễ ─► order-agent items ─► policy-agent get_policy(late_delivery)
      ▼
Draft (primary_issue, status, refund_lines, parties, refs, entities, data_conflicts)
      │  handoff coordinator → verifier
      ▼
Verifier (không gọi tool) ── PASS / DOWNGRADED_<lý do> ──► output dict
      │  (CLI validate schema, ghi outputs/<case_id>.json, case_finalized)
      ▼
outputs/ · traces/trace.jsonl · results/runs.csv
```

Mọi lời gọi tool đi qua `ResilientGateway` (idempotency, retry, timeout) → MCP Evidence Gateway.
Không dùng LLM: lời khách được đọc bằng regex, và lời khách chỉ chọn *nhánh điều tra*, không bao
giờ là nguồn của sự thật. Kết luận luôn dựa trên evidence.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator | `case` (case_id, referenced_order_ids, customer_message, received_at) | Đọc lời khách thành giả thuyết, chọn agent theo `order_status` và giả thuyết, ghép `Draft`; **không gọi tool** | `task_assigned` cho từng agent; `handoff` bản nháp sang verifier (`DRAFT_<ISSUE>`) |
| Order/item | `order_id` | `get_order` (tồn tại, trạng thái, mốc thời gian), `get_order_items` (item, seller, tổng giá + phí ship, freight, `shipping_limit_date` muộn nhất) | `ORDER_FOUND` / `ORDER_NOT_FOUND`; `ITEMS_FOUND` / `NO_ITEMS` |
| Payment | `order_id`, tổng tiền hàng (nếu có) | `get_payments`: các lần capture, tổng đã trừ, trùng (`authorization_id` + số tiền), thu thừa, trả nhiều phần | `DUPLICATE_CAPTURE` / `OVERCHARGE` / `VALID_SPLIT` / `AMOUNT_MATCHES` / `NO_CAPTURE` / `CAPTURED` |
| Shipment | `order_id`, bản ghi order | `get_shipment`; so từng trường giữa order và shipment (ngày giao, ngày bàn giao, ngày hẹn) | `SHIPMENT_FOUND` / `SHIPMENT_CONFLICT` / `NO_SHIPMENT` |
| Refund | `order_id` | `get_refunds`: trạng thái hoàn tiền (`pending`, `failed`), `expected_by` | `REFUND_FAILED` / `REFUND_PENDING` / `NO_REFUND` |
| Policy | `topic`, mã quyết định | `get_policy(topic)` cho đúng loại vấn đề; ghi `policy_decided` | `POLICY_<TOPIC>` |
| Verifier | output nháp + sổ evidence của case | Kiểm invariant (mục 6), hạ cấp khi không qua; **không gọi tool** | `verification_completed` (`PASS` hoặc `DOWNGRADED_<lý do>`) |

Quyền gọi tool được ép trong code bằng `TOOL_PERMISSIONS`; `CaseContext.fetch` từ chối
(`PermissionError`) nếu agent gọi tool ngoài miền:

| Agent | Tool được phép |
| --- | --- |
| order-agent | `get_order`, `get_order_items` |
| payment-agent | `get_payments` |
| shipment-agent | `get_shipment` |
| refund-agent | `get_refunds` |
| policy-agent | `get_policy` |
| coordinator, verifier | không có |

`get_seller`, `get_customer`, `get_product` không được dùng: `seller_id` đã có trong item, và không
loại vấn đề nào cần hồ sơ seller/customer/product để kết luận (giữ precision của evidence và số
lời gọi thấp: trung bình 3,61 lời gọi/case).

## 3. Giao tiếp giữa các agent

- **Envelope**: mỗi agent trả về `Finding(agent, code, facts, refs)`; `code` là decision code ghi
  vào `handoff`, `facts` là dữ liệu đã chuẩn hoá (ví dụ `goods_total`, `duplicates`,
  `conflicts`), `refs` map tên tool → `evidence_ref` mà agent đã dùng.
- **Correlation**: mọi state nằm trong `CaseContext` tạo mới cho mỗi lần `solve_case`; mọi lời
  gọi gateway và mọi trace event mang đúng `case_id` của case. CLI gọi `gateway.forget_case`
  sau mỗi case nên cache idempotency cũng không vượt case.
- **Thứ tự handoff** (tuần tự, có điều kiện):
  1. order-agent luôn chạy trước; `ORDER_NOT_FOUND` kết thúc điều tra ngay.
  2. `order_status ∈ {canceled, unavailable}` → refund-agent; chỉ khi `NO_REFUND` mới gọi
     payment-agent (và order-agent lấy item nếu `unavailable`).
  3. Đơn đang hoạt động: giả thuyết PAYMENT → order-agent (item) rồi payment-agent; giả thuyết
     DELIVERY → shipment-agent, chỉ lấy item khi đơn thật sự trễ (cần `shipping_limit_date`).
  4. Giả thuyết không rõ → thử payment rồi delivery, chỉ nhận kết quả là một vấn đề thật; không
     có vấn đề thì `unsupported_claim`.
  5. Policy-agent được gọi sau khi biết loại vấn đề, đúng một topic (thêm `data_sources` khi lệch
     nguồn).
- **Timeout / vòng lặp**: không có vòng lặp: luồng là cây quyết định hữu hạn, tối đa 8 lời gọi
  tool/case (nhánh giả thuyết không rõ; các nhánh còn lại ≤ 5). Timeout mỗi lời gọi là `RetryPolicy.call_timeout = 60s`, tối đa 3 lần thử.
- **Trace**: `task_assigned` (coordinator → agent) → `tool_result_consumed` (agent, kèm ref) →
  `policy_decided` (policy-agent) → `handoff` (agent → coordinator) → `handoff` (coordinator →
  verifier) → `verification_completed`. Chỉ ghi decision code và ref, không ghi lời khách.

## 4. Evidence lifecycle

1. `ResilientGateway` / `EvidenceGateway` kiểm envelope `day24-mcp-evidence-v1` theo JSON Schema;
   response sai contract thành `ErrorKind.INVALID_RESPONSE`, không bao giờ tới agent.
2. `CaseContext.fetch` ghi `evidence_ref → tool` vào sổ `received` của case và emit
   `tool_result_consumed` ngay khi agent dùng evidence.
3. Agent đưa ref vào `Finding.refs`; coordinator chỉ đưa vào `Draft.refs` những ref **hỗ trợ kết
   luận** (ví dụ `canceled_order_paid` trích order + payment + policy `refund`, không trích
   evidence refund rỗng đã dùng để loại `refund_pending`).
4. `found=false` vẫn là evidence: `get_order` không tìm thấy đơn được trích dẫn làm bằng chứng
   của sự vắng mặt cho `insufficient_evidence`.
5. Verifier từ chối mọi ref không có trong sổ `received` của **chính case này**; không ref nào
   được tạo, sửa hay dùng lại giữa các case.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`) | Hết lần retry thì `GatewayError(transient)`, case ra `insufficient_evidence` (`fallback.py`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found | Không: cache âm theo idempotency key | `try_call` để agent hạ cấp kết luận, hoặc fallback của CLI | `FALLBACK_TOOL_NOT_FOUND` |
| Response sai evidence contract | Không | Fallback, không dùng dữ liệu đó | `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua provider kế tiếp, circuit breaker (`llm_gateway.py`) | Rule fallback bắt buộc | Không trace prompt; ghi `provider` vào attributes nếu cần |
| Source conflict | Không (không phải lỗi tạm thời) | shipment-agent báo `SHIPMENT_CONFLICT`; policy-agent đọc `get_policy(data_sources)` (tracking của hãng vận chuyển là nguồn chuẩn); kết luận theo nguồn được chọn, ghi `data_conflicts` (`field`, `sources`, `selected_source`, `resolution_code`), confidence hạ xuống 0,85 | `handoff` `SHIPMENT_CONFLICT`, `policy_decided` `RESOLVE_SOURCE_CONFLICT` |
| Invalid specialist result | Không | Verifier hạ cấp: `case_status = needs_investigation`, confidence ≤ 0,4, bỏ ref không thuộc case, thêm `ESCALATE_TO_MANUAL_REVIEW`; không "sửa" số liệu cho đẹp | `verification_completed`, `DOWNGRADED_<lý do>` |
| Thiếu dữ liệu ngày giao (cả hai nguồn) | Không | `insufficient_evidence`, confidence 0,3 | `verification_completed` |

Workflow dùng `gateway.call`: nguồn bắt buộc không gọi được thì cả case rơi về fallback của CLI
thay vì kết luận trên dữ liệu thiếu. Thí nghiệm `fault=0.2` cho 3/100 case như vậy.

Kiểm thử offline: `day24 simulate` và `pytest` (xem `docs/resilience.md`).

## 6. Verification invariants

Verifier chạy trên output cuối trước khi trả về CLI (CLI kiểm schema lần nữa trước khi ghi):

1. **Money totals**: tổng `refund_lines[].amount_brl` = `recommended_refund_brl` (2 chữ số).
2. **Status/refund**: `no_action` thì không có tiền hoàn; `action_required` phải có ít nhất một
   `resolution_action`.
3. **Evidence ownership**: mọi `evidence_ref` trong output nằm trong sổ `received` của case;
   output phải trích ít nhất một ref.
4. **Entity scope**: `order_ids` ⊆ `referenced_order_ids` của case.
5. **Responsibility**: bên chịu trách nhiệm là `seller` thì `party_id` phải có trong
   `seller_ids`.
6. **Confidence bounds**: confidence trong [0, 1]; `insufficient_evidence` phải có confidence
   ≤ 0,5 và không hoàn tiền.
7. **Schema**: `Draft.to_output` dựng đúng khung `day24-l3a-output-v2`, loại trùng trong các tập
   id/hành động; CLI `contracts.validate_output` chặn mọi lỗi còn lại.

Lần chạy `final`: 100/100 case `PASS`.

## 7. Reproducibility

- Python 3.11.9, cài `pip install -e ".[dev]"` theo ràng buộc phiên bản trong `pyproject.toml`
  (`mcp>=2,<3`, `httpx2>=2,<3`, `jsonschema>=4.25,<5`).
- Không dùng LLM (`LLM_PROVIDER` rỗng), không có random seed trong workflow: cùng dữ liệu cho cùng
  kết luận. Chỉ `evidence_ref` và thời điểm trace thay đổi giữa các lần chạy.
- Concurrency: CLI chạy tuần tự 100 case; trong một case các agent gọi tuần tự.
- Dữ liệu: `day26-cases-v2.zip` (SHA-256 `4cc6a307…43cd`) + Olist Kaggle, `day24 build-world`
  kiểm mã băm.
- Lệnh: `day24 mock-server` (terminal riêng) → `day24 run --note "final"` → `day24 validate` →
  `day24 package` → `day24 verify --mssv 2A202603899`.
- Key nằm trong `.env` (không commit).
