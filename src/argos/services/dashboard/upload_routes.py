"""通知の画像のアップロードと配信の受け口。"""

from __future__ import annotations

import uuid
from http import HTTPStatus
from pathlib import Path

from argos.services.dashboard.request_base import NO_STORE, DashboardRequestBase

# アップロード画像のMIMEタイプと保存拡張子の対応。
UPLOAD_MIME_EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
# アップロード画像を配信するときの拡張子とMIMEタイプの対応。
UPLOAD_EXTENSION_MIMES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


class UploadRoutes(DashboardRequestBase):
    """通知の画像を受け取って保存し、配信する。"""

    def _receive_upload(self) -> None:
        """通知用画像を受け取り、保存してURLを返す。"""
        if not self._require_token():
            return
        uploads = self.context.config.uploads
        content_type = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        extension = UPLOAD_MIME_EXTENSIONS.get(content_type)
        if extension is None:
            self._send_json({"error": "対応していない画像形式です"}, HTTPStatus.BAD_REQUEST)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json({"error": "Content-Length が不正です"}, HTTPStatus.BAD_REQUEST)
            return
        if length <= 0 or length > uploads.max_bytes:
            self._send_json({"error": "画像サイズが不正です"}, HTTPStatus.BAD_REQUEST)
            return
        data = self.rfile.read(length)
        name = f"{uuid.uuid4().hex}{extension}"
        uploads.directory.mkdir(parents=True, exist_ok=True)
        (uploads.directory / name).write_bytes(data)
        prune_uploads(uploads.directory, uploads.keep)
        self._send_json({"url": f"/uploads/{name}"}, HTTPStatus.CREATED)

    def _send_upload(self) -> None:
        """アップロード済みの通知画像を配信する。"""
        name = self._request_path().replace("/uploads/", "", 1)
        if not name or "/" in name or ".." in name or name.startswith("."):
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        file_path = self.context.config.uploads.directory / name
        try:
            content = file_path.read_bytes()
        except OSError:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        mime_type = UPLOAD_EXTENSION_MIMES.get(file_path.suffix.lower(), "application/octet-stream")
        self._send_body(content, mime_type, headers=[("Cache-Control", NO_STORE)])


def prune_uploads(directory: Path, keep: int) -> None:
    """アップロード画像を新しい順に keep 件だけ残し、古いものを削除する。"""
    if keep <= 0:
        return
    try:
        entries = [entry for entry in directory.iterdir() if entry.is_file()]
    except OSError:
        return
    entries.sort(key=lambda entry: entry.stat().st_mtime, reverse=True)
    for stale in entries[keep:]:
        try:
            stale.unlink()
        except OSError:
            continue
