"""Single source of truth for 9router Patch Manager application version."""
APP_VERSION = "2.3.6"

# Một dòng, hiển thị trong <span> cạnh nút self-update (không pre-wrap) — ngắn gọn, không xuống dòng.
APP_CHANGELOG = "Gộp vòng công cụ thành một bản ghi thay vì cắt lịch sử (gập cả thông báo developer, tự học theo origin|model). Từ chối câu trả lời giả mạo bản ghi fold trước khi commit. Retry một lần với 409 session_binding_invalidated và 413 context_length_exceeded. Giữ cache usage OpenAI trên đường JSON. Hết unhandledRejection ResponseAborted khi client ngắt combo stream. Giữ tunnel Cloudflare qua lần restart router; giữ task Codex subagent khi retry encrypted_content; buffer tool arguments đến khi đủ schema."
