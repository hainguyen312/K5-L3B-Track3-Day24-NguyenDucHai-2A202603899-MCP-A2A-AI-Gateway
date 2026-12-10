# Bonus 1 · MCP Apps: `case-review`

MCP server cho người vận hành duyệt output của agent trước khi nộp
([đề](../docs/advanced/01-mcp-apps.md)). Server chỉ **đọc** `outputs/` và `traces/`, không gọi
Evidence Gateway, không tạo hay sửa `ev_...`. Thứ duy nhất nó ghi là `review/flags.jsonl`.

| File | Nội dung |
| --- | --- |
| `case_review/server.py` | Server `case-review` (`MCPServer` + extension `Apps` của `mcp` 2.x) |
| `case_review/review.html` | UI `ui://case-review/review.html` (`text/html;profile=mcp-app`), HTML thuần tự chứa |
| `case_review/demo_host.py`, `demo_host.html` | Host MCP Apps tối giản để demo (thay cho `examples/basic-host`) |
| `case_review/demo_capture.py` | Lái host bằng trình duyệt thật: duyệt 3 case, đánh dấu 1 case, chụp ảnh |
| `case_review/demo/*.png` | Ảnh chụp demo |
| `tests/test_case_review.py` | Test in-process: `async with Client(server) as c: ...` |

## Tool

| Tool | `_meta.ui` | Việc |
| --- | --- | --- |
| `review_case(case_id)` | `resourceUri = ui://case-review/review.html`, `visibility = ["model", "app"]` | `structuredContent`: assessment, refund + `refund_lines`, `responsible_parties`, `data_conflicts`, timeline trace, mỗi `evidence_ref` kèm agent đã `tool_result_consumed` nó (hoặc `"không liên kết"`), lý do nên có người duyệt. `content` là bản tóm tắt dạng text cho host không hỗ trợ Apps |
| `flag_case(case_id, reason_code)` | `visibility = ["app"]` (chỉ UI gọi) | Ghi `review/flags.jsonl`, idempotent theo `(case_id, reason_code)` (có lock, gọi đồng thời 5 lần vẫn ra 1 dòng); không sửa `outputs/` |
| `list_cases()` | không có UI | Danh sách case: issue, status, refund, confidence, số xung đột |
| `list_flagged()` | không có UI | Các case đã bị đánh dấu |

Kiểm tra đầu vào: `case_id` theo `^[A-Z0-9][A-Z0-9_-]{2,63}$` (giống `CASE_ID_PATTERN`) và đường dẫn
sau `resolve()` phải nằm trong `outputs/`, nên `../secrets` bị từ chối. `reason_code` theo
`^[A-Z][A-Z0-9_]{2,79}$`. Lỗi trả về là tool error (`isError`), không phải traceback.

UI: handshake `ui/initialize` → `ui/notifications/initialized`; nhận `tool-input` / `tool-result`;
gọi `flag_case` bằng `tools/call`; báo `ui/notifications/size-changed` qua `ResizeObserver`. Chỉ
nhận message có `event.source === window.parent`, render bằng `textContent` (không `innerHTML`),
không tải script ngoài.

## Chạy

Từ thư mục gốc repo, sau khi đã có `outputs/` và `traces/` (`day24 run`):

```sh
cd advanced
../.venv/Scripts/pytest -q tests                  # macOS/Linux: ../.venv/bin/pytest
../.venv/Scripts/python -m case_review.server --root ..            # stdio, cho host MCP bất kỳ
../.venv/Scripts/python -m case_review.server --root .. --http     # Streamable HTTP :8020/mcp
```

Demo trong trình duyệt:

```sh
../.venv/Scripts/python -m case_review.demo_host --root ..         # mở http://127.0.0.1:8030/
# tuỳ chọn, chụp ảnh tự động (dùng Chrome đã cài, không tải trình duyệt):
../.venv/Scripts/python -m pip install playwright
../.venv/Scripts/python -m case_review.demo_capture
```

Muốn dùng host chính thức thì chạy server với `--http` rồi trỏ `examples/basic-host` của repo
[ext-apps](https://github.com/modelcontextprotocol/ext-apps) tới `http://127.0.0.1:8020/mcp`.

Host demo làm phía host của giao thức: render resource trong `<iframe sandbox="allow-scripts">`
(không `allow-same-origin`), trả lời `ui/initialize`, đẩy `tool-input` / `tool-result`, chuyển
`tools/call` của view sang server và đổi chiều cao iframe theo `size-changed`. Host cũng tôn trọng
`visibility`: phía model gọi `flag_case` bị từ chối (HTTP 403), chỉ view gọi được.

## Demo (đã chạy 2026-12-10)

`demo_capture.py` mở 3 case L3A_MOCK_007 (`insufficient_evidence`), L3A_MOCK_022 (có
`data_conflicts`), L3A_MOCK_033 (`unsupported_claim`, case tôi không chắc), rồi đánh dấu
L3A_MOCK_033 là `WRONG_RESPONSIBLE_PARTY` bằng nút trong UI. Bấm lần hai UI báo "Đã đánh dấu từ
trước", `review/flags.jsonl` vẫn 1 dòng. Phía model gọi `flag_case` → 403.

| Ảnh | Nội dung |
| --- | --- |
| ![host](case_review/demo/0_host_overview.png) | Host: danh sách case, khung app, log JSON-RPC |
| ![007](case_review/demo/1_L3A_MOCK_007.png) | `insufficient_evidence`, 1 ref `found=false` do order-agent dùng |
| ![022](case_review/demo/2_L3A_MOCK_022.png) | Xung đột `delivery_date`, chọn `shipment`; 5 ref đều liên kết |
| ![033](case_review/demo/3_L3A_MOCK_033.png) | Đã đánh dấu `WRONG_RESPONSIBLE_PARTY`, lần bấm thứ hai không ghi trùng |

## Câu hỏi thảo luận

1. **Vì sao tách server duyệt khỏi Evidence Gateway?** Hai server có quyền và đối tượng khác nhau.
   Gateway là nguồn sự thật, mọi lời gọi được audit và cấp `evidence_ref` theo key. Server duyệt
   chỉ đọc kết quả đã có và ghi cờ của người duyệt. Gộp lại thì một lỗi ở UI hay một lần người
   duyệt bấm nút có thể sinh lời gọi gateway và ref mới, làm bẩn audit mà scorer dùng để kiểm
   provenance. Tách ra cũng giới hạn thiệt hại: server duyệt không có key gateway, không chạm được
   dữ liệu gốc, chỉ ghi được `review/flags.jsonl`.
2. **Khi nào nên để con người duyệt trước khi hoàn tiền?** `review_case` trả `review_reasons`
   theo đúng các tín hiệu đó: `LOW_CONFIDENCE` khi confidence < 0,6; `HIGH_REFUND_AMOUNT` khi tiền
   hoàn ≥ 200 BRL (trong bộ case có 7 case như vậy, lớn nhất 1 528,99 BRL ở L3A_MOCK_010);
   `SOURCE_CONFLICT` khi có `data_conflicts`; `UNLINKED_EVIDENCE` khi output trích ref mà không
   agent nào ghi `tool_result_consumed`. Case `no_action` không hoàn tiền thì rủi ro tiền bằng 0,
   nên không cần chặn.
3. **Dữ liệu nào không được đi qua `postMessage`?** `MCP_API_KEY`, `.env`, token hay khoá API bất
   kỳ; prompt, chain-of-thought hay nội dung suy luận của agent; dữ liệu cá nhân không cần cho việc
   duyệt (lời khách nguyên văn, thông tin khách); nội dung thô của `mock-data/` hay audit. UI chỉ
   nhận đúng `structuredContent` của `review_case`, gồm id, mã quyết định và số tiền đã có sẵn
   trong `outputs/` và `traces/`. `postMessage` dùng `targetOrigin "*"` vì iframe sandbox không có
   origin, nên mọi thứ gửi đi phải coi như công khai với trang chứa nó.
