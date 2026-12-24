"""Single source of truth for 9router Patch Manager application version."""
APP_VERSION = "2.2.28.6"  # Cập nhật phiên bản ứng dụng tại đây. Bản sửa nhỏ tăng số thứ tư; tính năng mới thì tăng số thứ ba (2.2.28)

# Một dòng, hiển thị trong <span> cạnh nút self-update (không pre-wrap) — ngắn gọn, không xuống dòng.
APP_CHANGELOG = "Sửa sse-close-passthrough cắt nhầm khi content chứa [DONE], thêm sse-flush-passthrough-frame chống dính [DONE], không commit stream thinking cụt trước 16 KB"
