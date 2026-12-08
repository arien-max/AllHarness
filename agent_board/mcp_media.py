"""Smart image compression, signed media/gallery HTTP delivery, and human review tools for AllHarness MCP."""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import io
import json
import os
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any
from urllib.parse import urlencode, urlsplit

from . import mcp_fs, mcp_settings, security

_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,48}$")
_FEEDBACK_STATUSES = ("approved", "changes_requested", "comment")

_DEFAULT_TTL_SEC = 7200
_MAX_TTL_SEC = 86400
_MAX_SOURCE_BYTES = 12 * 1024 * 1024
_MAX_STORE_ITEMS = 300
_MAX_STORE_BYTES = 256 * 1024 * 1024
_MAX_FEEDBACK_BODY = 8192

MEDIA_PRESETS: dict[str, dict[str, Any]] = {
    "review": {"max_width": 1440, "max_bytes": 420 * 1024, "qualities": (86, 80, 74, 68, 60, 50)},
    "agent": {"max_width": 1440, "max_bytes": 180 * 1024, "qualities": (88, 82, 76, 68, 58)},
    "chat": {"max_width": 1200, "max_bytes": 260 * 1024, "qualities": (82, 76, 68, 60, 48)},
    "hd": {"max_width": 2048, "max_bytes": 950 * 1024, "qualities": (90, 84, 78, 72, 64, 52)},
    "thumb": {"max_width": 640, "max_bytes": 120 * 1024, "qualities": (80, 72, 64, 50)},
    "original": {"max_width": 0, "max_bytes": _MAX_SOURCE_BYTES, "qualities": (92, 86, 78)},
}

_CLI_INLINE_FAMILIES = frozenset({"claude-code", "claude", "codex", "allharness-cli", "rmcp"})

_EXT_BY_MIME = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
}
_MIME_BY_EXT = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}

_STORES_LOCK = threading.Lock()
_STORES: dict[str, "MediaStore"] = {}


def detect_image_mime(raw: bytes) -> str:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return "image/webp"
    return ""


def _to_rgb(img):
    from PIL import Image

    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        bg = Image.new("RGB", img.size, (255, 255, 255))
        rgba = img.convert("RGBA")
        bg.paste(rgba, mask=rgba.split()[3])
        return bg
    if img.mode != "RGB":
        return img.convert("RGB")
    return img


def _classify_image_content(img) -> str:
    """Fast (<5ms) heuristic classifying image as 'ui_text' or 'photo_3d'."""
    try:
        from PIL import Image, ImageFilter

        thumb = img.convert("RGB").resize((128, 128), Image.Resampling.NEAREST)
        edges = thumb.convert("L").filter(ImageFilter.FIND_EDGES)
        edge_vals = list(getattr(edges, "get_flattened_data", edges.getdata)())
        sharp_ratio = sum(1 for v in edge_vals if v > 32) / max(1, len(edge_vals))
        colors = thumb.quantize(colors=64, method=Image.Quantize.FASTOCTREE).getcolors(maxcolors=65) or []
        top3_share = sum(c[0] for c in sorted(colors, reverse=True)[:3]) / (128.0 * 128.0)
        if top3_share >= 0.42 or sharp_ratio >= 0.09:
            return "ui_text"
    except Exception:
        pass
    return "photo_3d"


def smart_compress_image(
    raw: bytes,
    mime: str = "",
    *,
    preset: str = "review",
    fmt: str = "jpeg",
    max_bytes: int | None = None,
    max_width: int = 0,
    quality: int | None = None,
    sharpen: bool = True,
    allow_passthrough: bool = False,
    prefer_webp: bool = False,
) -> tuple[bytes, str, dict[str, Any]]:
    """Compress & resize an image for sharp remote review within strict byte budgets."""
    orig_len = len(raw)
    if orig_len == 0:
        return b"", "", {"originalBytes": 0, "error": "图片内容为空"}
    det_mime = mime or detect_image_mime(raw) or "image/png"
    norm_preset = str(preset or "review").strip().lower()
    if norm_preset not in MEDIA_PRESETS:
        norm_preset = "review"
    spec = MEDIA_PRESETS[norm_preset]

    raw_fmt = str(fmt or "jpeg").strip().lower()
    if raw_fmt == "jpg":
        raw_fmt = "jpeg"
    if raw_fmt == "auto":
        try:
            from PIL import features as _pil_features
            webp_ok = bool(_pil_features.check("webp"))
        except Exception:
            webp_ok = False
        norm_fmt = "webp" if (prefer_webp and webp_ok) else "jpeg"
    elif raw_fmt in ("jpeg", "webp", "png"):
        norm_fmt = raw_fmt
    else:
        norm_fmt = "jpeg"

    target_max_bytes = int(max_bytes) if (max_bytes is not None and max_bytes > 0) else int(spec["max_bytes"])
    target_max_w = int(max_width) if max_width > 0 else (0 if allow_passthrough else int(spec["max_width"]))

    if norm_preset == "original" and orig_len <= _MAX_SOURCE_BYTES and max_width <= 0 and max_bytes is None:
        allow_passthrough = True

    if allow_passthrough and orig_len <= target_max_bytes and target_max_w <= 0:
        return raw, det_mime, {
            "originalBytes": orig_len,
            "bytes": orig_len,
            "compressed": False,
            "compressionRatio": 1.0,
            "format": _EXT_BY_MIME.get(det_mime, "png"),
            "mimeType": det_mime,
            "preset": norm_preset,
            "sha256": hashlib.sha256(raw).hexdigest(),
        }

    try:
        from PIL import Image, ImageFile, ImageFilter
        ImageFile.MAXBLOCK = max(int(getattr(ImageFile, "MAXBLOCK", 65536) or 65536), 4 * 1024 * 1024)
    except ImportError:
        if orig_len <= target_max_bytes:
            return raw, det_mime, {
                "originalBytes": orig_len,
                "bytes": orig_len,
                "compressed": False,
                "compressionRatio": 1.0,
                "format": _EXT_BY_MIME.get(det_mime, "png"),
                "mimeType": det_mime,
                "preset": norm_preset,
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
        return b"", "", {"originalBytes": orig_len, "error": "截图超过上限且本机未安装 Pillow 无法自动压缩；请缩小视口或手动压缩"}

    try:
        with Image.open(io.BytesIO(raw)) as img:
            orig_w, orig_h = img.size
            if allow_passthrough and orig_len <= target_max_bytes and (target_max_w <= 0 or orig_w <= target_max_w):
                return raw, det_mime, {
                    "originalBytes": orig_len,
                    "bytes": orig_len,
                    "originalWidth": orig_w,
                    "originalHeight": orig_h,
                    "width": orig_w,
                    "height": orig_h,
                    "compressed": False,
                    "compressionRatio": 1.0,
                    "format": _EXT_BY_MIME.get(det_mime, "png"),
                    "mimeType": det_mime,
                    "preset": norm_preset,
                    "sha256": hashlib.sha256(raw).hexdigest(),
                }

            content_kind = _classify_image_content(img)
            work = img.copy()
            downscaled = False
            if target_max_w > 0 and orig_w > target_max_w:
                ratio = target_max_w / float(orig_w)
                work = work.resize((target_max_w, max(1, int(round(orig_h * ratio)))), Image.Resampling.LANCZOS)
                downscaled = True

            if downscaled and sharpen:
                work = work.filter(ImageFilter.UnsharpMask(radius=0.8, percent=55, threshold=3))

            q_ladder = list(spec["qualities"])
            if quality is not None:
                q_val = max(30, min(95, int(quality)))
                q_ladder = sorted({q_val, max(30, q_val - 12), 55, 42}, reverse=True)

            if norm_fmt == "png":
                buf = io.BytesIO()
                work.save(buf, format="PNG", optimize=True)
                out = buf.getvalue()
                if len(out) <= target_max_bytes:
                    return out, "image/png", {
                        "originalBytes": orig_len,
                        "bytes": len(out),
                        "originalWidth": orig_w,
                        "originalHeight": orig_h,
                        "width": work.width,
                        "height": work.height,
                        "compressed": True,
                        "compressionRatio": round(len(out) / max(1, orig_len), 3),
                        "qualityUsed": 100,
                        "contentKind": content_kind,
                        "format": "png",
                        "mimeType": "image/png",
                        "preset": norm_preset,
                        "sha256": hashlib.sha256(out).hexdigest(),
                    }
                norm_fmt = "jpeg"

            rgb = _to_rgb(work)
            out_mime = "image/webp" if norm_fmt == "webp" else "image/jpeg"
            scales = (1.0, 0.82, 0.65, 0.50)

            for scale in scales:
                cur = rgb if scale == 1.0 else rgb.resize(
                    (max(1, int(rgb.width * scale)), max(1, int(rgb.height * scale))),
                    Image.Resampling.LANCZOS,
                )
                if scale < 1.0 and sharpen:
                    cur = cur.filter(ImageFilter.UnsharpMask(radius=0.7, percent=45, threshold=3))

                if norm_fmt == "webp":
                    if scale == 1.0 and content_kind == "ui_text":
                        buf_ll = io.BytesIO()
                        try:
                            cur.save(buf_ll, format="WEBP", lossless=True, quality=75, method=4)
                            out_ll = buf_ll.getvalue()
                            if len(out_ll) <= target_max_bytes:
                                return out_ll, out_mime, {
                                    "originalBytes": orig_len,
                                    "bytes": len(out_ll),
                                    "originalWidth": orig_w,
                                    "originalHeight": orig_h,
                                    "width": cur.width,
                                    "height": cur.height,
                                    "compressed": True,
                                    "compressionRatio": round(len(out_ll) / max(1, orig_len), 3),
                                    "qualityUsed": 100,
                                    "lossless": True,
                                    "contentKind": content_kind,
                                    "format": "webp",
                                    "mimeType": out_mime,
                                    "preset": norm_preset,
                                    "sha256": hashlib.sha256(out_ll).hexdigest(),
                                }
                        except Exception:
                            pass
                    for q in q_ladder:
                        buf = io.BytesIO()
                        cur.save(buf, format="WEBP", quality=q, method=4)
                        out = buf.getvalue()
                        if len(out) <= target_max_bytes:
                            return out, out_mime, {
                                "originalBytes": orig_len,
                                "bytes": len(out),
                                "originalWidth": orig_w,
                                "originalHeight": orig_h,
                                "width": cur.width,
                                "height": cur.height,
                                "compressed": True,
                                "compressionRatio": round(len(out) / max(1, orig_len), 3),
                                "qualityUsed": q,
                                "contentKind": content_kind,
                                "format": "webp",
                                "mimeType": out_mime,
                                "preset": norm_preset,
                                "sha256": hashlib.sha256(out).hexdigest(),
                            }
                else:
                    subsamplings = (0, 2) if (scale == 1.0 or content_kind == "ui_text") else (2,)
                    for subsamp in subsamplings:
                        for q in q_ladder:
                            buf = io.BytesIO()
                            try:
                                cur.save(buf, format="JPEG", quality=q, optimize=True, subsampling=subsamp)
                            except OSError:
                                buf = io.BytesIO()
                                cur.save(buf, format="JPEG", quality=q, subsampling=subsamp)
                            out = buf.getvalue()
                            if len(out) <= target_max_bytes:
                                return out, out_mime, {
                                    "originalBytes": orig_len,
                                    "bytes": len(out),
                                    "originalWidth": orig_w,
                                    "originalHeight": orig_h,
                                    "width": cur.width,
                                    "height": cur.height,
                                    "compressed": True,
                                    "compressionRatio": round(len(out) / max(1, orig_len), 3),
                                    "qualityUsed": q,
                                    "contentKind": content_kind,
                                    "subsampling": "4:4:4" if subsamp == 0 else "4:2:0",
                                    "format": "jpeg",
                                    "mimeType": out_mime,
                                    "preset": norm_preset,
                                    "sha256": hashlib.sha256(out).hexdigest(),
                                }
    except Exception as exc:
        return b"", "", {"originalBytes": orig_len, "error": f"图片压缩失败: {type(exc).__name__}"}
    return b"", "", {"originalBytes": orig_len, "error": "图片经自适应压缩仍超过字节上限，请缩小区域或降低 preset"}


def crop_image_bytes(raw: bytes, crop: dict[str, Any]) -> tuple[bytes, dict[str, int]]:
    """Crop an image using either normalized (0..1) or pixel coordinates."""
    from PIL import Image

    if not isinstance(crop, dict):
        raise ValueError("crop 参数必须为对象 {x, y, width, height}")
    with Image.open(io.BytesIO(raw)) as img:
        orig_w, orig_h = img.size
        rx = float(crop.get("x", 0))
        ry = float(crop.get("y", 0))
        rw = float(crop.get("width", 0))
        rh = float(crop.get("height", 0))
        if rw <= 0 or rh <= 0:
            raise ValueError("crop width 和 height 必须大于 0")
        is_norm = (
            0.0 <= rx <= 1.0
            and 0.0 <= ry <= 1.0
            and 0.0 < rw <= 1.0
            and 0.0 < rh <= 1.0
            and (
                any(isinstance(crop.get(k), float) and not float(crop.get(k)).is_integer() for k in ("x", "y", "width", "height"))
                or (rw <= 1.0 and rh <= 1.0 and rx < 1.0 and ry < 1.0 and orig_w > 16 and orig_h > 16)
            )
        )
        if is_norm:
            px = int(round(rx * orig_w))
            py = int(round(ry * orig_h))
            pw = int(round(rw * orig_w))
            ph = int(round(rh * orig_h))
        else:
            px, py, pw, ph = int(round(rx)), int(round(ry)), int(round(rw)), int(round(rh))
        px = max(0, min(px, max(0, orig_w - 16)))
        py = max(0, min(py, max(0, orig_h - 16)))
        pw = max(16, min(pw, orig_w - px))
        ph = max(16, min(ph, orig_h - py))
        cropped = img.crop((px, py, px + pw, py + ph))
        buf = io.BytesIO()
        cropped.save(buf, format="PNG", optimize=True)
        return buf.getvalue(), {"x": px, "y": py, "width": pw, "height": ph, "sourceWidth": orig_w, "sourceHeight": orig_h}


def _load_font(size: int = 16):
    from PIL import ImageFont

    candidates = (
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    )
    for fp in candidates:
        if os.path.isfile(fp):
            try:
                return ImageFont.truetype(fp, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def compose_contact_sheet(
    items: list[tuple[bytes, str]],
    *,
    title: str = "",
    preset: str = "review",
    fmt: str = "jpeg",
) -> tuple[bytes, str, dict[str, Any]]:
    """Compose 2..12 labeled thumbnails into a crisp dark-themed contact sheet."""
    from PIL import Image, ImageDraw

    count = len(items)
    if count < 2 or count > 12:
        raise ValueError("拼图数量必须在 2 到 12 张之间")
    cols = 2 if count <= 4 else (3 if count <= 9 else 4)
    rows = (count + cols - 1) // cols
    tile_w = 560 if cols == 2 else (440 if cols == 3 else 360)
    tile_h = int(round(tile_w * 0.68))
    label_h = 34
    pad = 16
    hdr_h = 44 if title else 12
    canvas_w = pad + cols * (tile_w + pad)
    canvas_h = hdr_h + rows * (tile_h + label_h + pad) + pad

    canvas = Image.new("RGB", (canvas_w, canvas_h), (15, 23, 42))
    draw = ImageDraw.Draw(canvas)
    title_font = _load_font(20)
    label_font = _load_font(15)

    if title:
        draw.text((pad, 10), str(title)[:90], fill=(241, 245, 249), font=title_font)

    for idx, (raw_bytes, label) in enumerate(items):
        r = idx // cols
        c = idx % cols
        x0 = pad + c * (tile_w + pad)
        y0 = hdr_h + r * (tile_h + label_h + pad)
        draw.rectangle([x0, y0, x0 + tile_w, y0 + tile_h + label_h], fill=(30, 41, 59), outline=(51, 65, 85), width=2)
        try:
            with Image.open(io.BytesIO(raw_bytes)) as src:
                rgb = _to_rgb(src)
                sw, sh = rgb.size
                scale = min((tile_w - 8) / max(1, sw), (tile_h - 8) / max(1, sh))
                nw = max(1, int(round(sw * scale)))
                nh = max(1, int(round(sh * scale)))
                resized = rgb.resize((nw, nh), Image.Resampling.LANCZOS)
                px = x0 + (tile_w - nw) // 2
                py = y0 + (tile_h - nh) // 2
                canvas.paste(resized, (px, py))
        except Exception:
            draw.text((x0 + 14, y0 + tile_h // 2), "Invalid Image", fill=(248, 113, 113), font=label_font)
        badge = f"#{idx + 1} {str(label or '').strip()}"[:44]
        draw.rectangle([x0 + 1, y0 + tile_h, x0 + tile_w - 1, y0 + tile_h + label_h - 1], fill=(15, 23, 42))
        draw.text((x0 + 10, y0 + tile_h + 7), badge, fill=(226, 232, 240), font=label_font)

    raw_buf = io.BytesIO()
    canvas.save(raw_buf, format="PNG")
    return smart_compress_image(raw_buf.getvalue(), "image/png", preset=preset, fmt=fmt)


def resolve_public_base_url(board: Any, ctx: Any = None) -> str:
    """Resolve externally reachable HTTPS base URL for signed media links."""
    if board is not None and getattr(board, "dir", None):
        try:
            pub = str(mcp_settings.get_store(board).get().get("publicBaseUrl") or "").strip().rstrip("/")
            if pub:
                return pub
        except Exception:
            pass
    host = str(getattr(ctx, "client_host", "") or "").strip()
    if host:
        low = host.split(":")[0].lower()
        scheme = "http" if low in ("127.0.0.1", "localhost", "::1", "[::1]") else "https"
        return f"{scheme}://{host}"
    port = int(getattr(board, "port", 8790) or 8790) if board is not None else 8790
    return f"http://127.0.0.1:{port}"


class MediaStore:
    """Thread-safe signed media & interactive review gallery store."""

    def __init__(self, board_dir: Path | str):
        self.base_dir = Path(board_dir)
        self.dir = self.base_dir / "mcp-media"
        self.secret_path = self.base_dir / "mcp-media-secret"
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._secret_cache = ""

    def _ensure_dirs_locked(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)

    def _signing_secret(self) -> bytes:
        if self._secret_cache:
            return self._secret_cache.encode("utf-8")
        try:
            if self.secret_path.is_file():
                val = self.secret_path.read_text(encoding="utf-8").strip()
                if len(val) >= 32:
                    self._secret_cache = val
                    return val.encode("utf-8")
        except OSError:
            pass
        val = secrets.token_hex(32)
        try:
            security.write_private_text(self.secret_path, val + "\n", encoding="utf-8")
        except OSError:
            pass
        self._secret_cache = val
        return val.encode("utf-8")

    def sign(self, kind: str, item_id: str, variant: str, exp: int) -> str:
        msg = f"{kind}:{item_id}:{variant}:{int(exp)}".encode("utf-8")
        return hmac.new(self._signing_secret(), msg, hashlib.sha256).hexdigest()[:32]

    def verify(self, kind: str, item_id: str, variant: str, exp: int, sig: str) -> tuple[bool, str]:
        if not _ID_RE.match(item_id or "") or not sig:
            return False, "invalid"
        if int(exp) < int(time.time()):
            return False, "expired"
        expected = self.sign(kind, item_id, variant, exp)
        if not hmac.compare_digest(expected, str(sig).strip()):
            return False, "invalid"
        return True, ""

    def _prune_locked(self) -> None:
        if not self.dir.exists():
            return
        now = time.time()
        media_records: list[tuple[float, Path, dict[str, Any]]] = []
        total_bytes = 0
        for meta_p in self.dir.glob("m_*.json"):
            try:
                rec = json.loads(meta_p.read_text(encoding="utf-8"))
                exp = float(rec.get("expiresEpoch") or 0)
                if rec.get("revoked") or (exp > 0 and exp < now):
                    self._delete_media_files_locked(rec.get("mediaId", ""), rec)
                    meta_p.unlink(missing_ok=True)
                    continue
                size_sum = int(rec.get("bytes") or 0) + int(rec.get("hdBytes") or 0)
                total_bytes += size_sum
                media_records.append((float(rec.get("createdEpoch") or 0), meta_p, rec))
            except Exception:
                continue

        for g_p in self.dir.glob("g_*.json"):
            try:
                grec = json.loads(g_p.read_text(encoding="utf-8"))
                exp = float(grec.get("expiresEpoch") or 0)
                if grec.get("revoked") or (exp > 0 and exp < now):
                    g_p.unlink(missing_ok=True)
            except Exception:
                continue

        if len(media_records) > _MAX_STORE_ITEMS or total_bytes > _MAX_STORE_BYTES:
            media_records.sort(key=lambda x: x[0])
            while media_records and (len(media_records) > _MAX_STORE_ITEMS or total_bytes > _MAX_STORE_BYTES):
                _, meta_p, rec = media_records.pop(0)
                total_bytes -= int(rec.get("bytes") or 0) + int(rec.get("hdBytes") or 0)
                self._delete_media_files_locked(rec.get("mediaId", ""), rec)
                meta_p.unlink(missing_ok=True)

    def _delete_media_files_locked(self, media_id: str, rec: dict[str, Any] | None = None) -> None:
        if not media_id:
            return
        for ext in ("jpg", "jpeg", "png", "webp"):
            (self.dir / f"{media_id}.preview.{ext}").unlink(missing_ok=True)
            (self.dir / f"{media_id}.hd.{ext}").unlink(missing_ok=True)

    def _signed_media_url(self, base: str, media_id: str, ext: str, variant: str, exp: int) -> str:
        sig = self.sign("media", media_id, variant, exp)
        qs = urlencode({"variant": variant, "exp": str(exp), "sig": sig})
        return f"{base.rstrip('/')}/_board/mcp/media/{media_id}.{ext}?{qs}"

    def _signed_gallery_url(self, base: str, gid: str, exp: int) -> str:
        sig = self.sign("gallery", gid, "view", exp)
        qs = urlencode({"exp": str(exp), "sig": sig})
        return f"{base.rstrip('/')}/_board/mcp/gallery/{gid}?{qs}"

    def publish_image(
        self,
        preview_bytes: bytes,
        preview_mime: str,
        *,
        hd_bytes: bytes | None = None,
        hd_mime: str = "",
        title: str = "",
        caption: str = "",
        source: str = "",
        project: str = "",
        rel_path: str = "",
        meta: dict[str, Any] | None = None,
        ttl_sec: int = _DEFAULT_TTL_SEC,
        actor: str = "",
        base_url: str = "http://127.0.0.1:8790",
    ) -> dict[str, Any]:
        ttl = max(60, min(_MAX_TTL_SEC, int(ttl_sec or _DEFAULT_TTL_SEC)))
        now = int(time.time())
        exp = now + ttl
        media_id = secrets.token_urlsafe(12).replace("-", "_")[:16]
        if not _ID_RE.match(media_id):
            media_id = "m_" + secrets.token_hex(6)
        p_ext = _EXT_BY_MIME.get(preview_mime, "jpg")
        h_ext = _EXT_BY_MIME.get(hd_mime or preview_mime, p_ext)
        has_hd = bool(hd_bytes)
        clean_title = str(title or rel_path or source or "Screenshot").strip()[:140]
        clean_caption = str(caption or "").strip()[:400]
        info = dict(meta or {})
        etag = f'"{hashlib.sha256(preview_bytes).hexdigest()[:20]}"'

        with self._lock:
            self._ensure_dirs_locked()
            self._prune_locked()
            (self.dir / f"{media_id}.preview.{p_ext}").write_bytes(preview_bytes)
            if has_hd and hd_bytes is not None:
                (self.dir / f"{media_id}.hd.{h_ext}").write_bytes(hd_bytes)
            rec = {
                "mediaId": media_id,
                "title": clean_title,
                "caption": clean_caption,
                "source": str(source or "")[:80],
                "project": str(project or "")[:80],
                "relPath": str(rel_path or "")[:300],
                "actor": str(actor or "")[:64],
                "previewExt": p_ext,
                "previewMime": preview_mime,
                "hdExt": h_ext if has_hd else p_ext,
                "hdMime": (hd_mime or preview_mime) if has_hd else preview_mime,
                "hasHd": has_hd,
                "bytes": len(preview_bytes),
                "hdBytes": len(hd_bytes) if hd_bytes else len(preview_bytes),
                "originalBytes": int(info.get("originalBytes") or len(hd_bytes or preview_bytes)),
                "width": int(info.get("width") or 0),
                "height": int(info.get("height") or 0),
                "originalWidth": int(info.get("originalWidth") or info.get("width") or 0),
                "originalHeight": int(info.get("originalHeight") or info.get("height") or 0),
                "compressed": bool(info.get("compressed", False)),
                "compressionRatio": float(info.get("compressionRatio") or 1.0),
                "preset": str(info.get("preset") or ""),
                "etag": etag,
                "createdEpoch": now,
                "createdAt": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now)),
                "expiresEpoch": exp,
                "expiresAt": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(exp)),
                "revoked": False,
            }
            (self.dir / f"m_{media_id}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")

        url = self._signed_media_url(base_url, media_id, p_ext, "preview", exp)
        hd_url = self._signed_media_url(base_url, media_id, h_ext if has_hd else p_ext, "hd" if has_hd else "preview", exp)
        local_origin = base_url if base_url.startswith("http://127.0.0.1:") or base_url.startswith("http://localhost:") else "http://127.0.0.1:8790"
        local_url = self._signed_media_url(local_origin, media_id, p_ext, "preview", exp)
        safe_alt = clean_title.replace("[", "(").replace("]", ")")
        return {
            "mediaId": media_id,
            "title": clean_title,
            "caption": clean_caption,
            "url": url,
            "hdUrl": hd_url,
            "localUrl": local_url,
            "markdown": f"![{safe_alt}]({url})",
            "mimeType": preview_mime,
            "width": rec["width"],
            "height": rec["height"],
            "bytes": rec["bytes"],
            "originalBytes": rec["originalBytes"],
            "compressed": rec["compressed"],
            "compressionRatio": rec["compressionRatio"],
            "expiresAt": rec["expiresAt"],
            "expiresEpoch": exp,
        }

    def create_gallery(
        self,
        media_ids: list[str],
        *,
        title: str = "",
        description: str = "",
        contact_sheet_id: str = "",
        project: str = "",
        actor: str = "",
        ttl_sec: int = _DEFAULT_TTL_SEC,
        base_url: str = "http://127.0.0.1:8790",
    ) -> dict[str, Any]:
        ttl = max(60, min(_MAX_TTL_SEC, int(ttl_sec or _DEFAULT_TTL_SEC)))
        now = int(time.time())
        exp = now + ttl
        gid = "g_" + secrets.token_hex(6)
        clean_ids = [mid for mid in media_ids if _ID_RE.match(mid)]
        grec = {
            "galleryId": gid,
            "title": str(title or "Visual Review Gallery").strip()[:140],
            "description": str(description or "").strip()[:500],
            "mediaIds": clean_ids,
            "contactSheetId": contact_sheet_id if _ID_RE.match(contact_sheet_id or "") else "",
            "project": str(project or "")[:80],
            "actor": str(actor or "")[:64],
            "createdEpoch": now,
            "createdAt": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now)),
            "expiresEpoch": exp,
            "expiresAt": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(exp)),
            "revoked": False,
            "feedback": {
                "status": "pending",
                "comment": "",
                "selectedMediaIds": [],
                "reviewer": "",
                "updatedAt": "",
                "updatedEpoch": 0.0,
                "history": [],
            },
        }
        with self._lock:
            self._ensure_dirs_locked()
            (self.dir / f"g_{gid}.json").write_text(json.dumps(grec, ensure_ascii=False, indent=2), encoding="utf-8")

        g_url = self._signed_gallery_url(base_url, gid, exp)
        local_origin = base_url if base_url.startswith("http://127.0.0.1:") or base_url.startswith("http://localhost:") else "http://127.0.0.1:8790"
        local_g_url = self._signed_gallery_url(local_origin, gid, exp)
        fb_sig = self.sign("feedback", gid, "post", exp)
        fb_url = f"{base_url.rstrip('/')}/_board/mcp/gallery/{gid}/feedback?{urlencode({'exp': str(exp), 'sig': fb_sig})}"
        return {
            "galleryId": gid,
            "galleryUrl": g_url,
            "localGalleryUrl": local_g_url,
            "feedbackUrl": fb_url,
            "expiresAt": grec["expiresAt"],
            "expiresEpoch": exp,
        }

    def get_media_meta(self, media_id: str) -> dict[str, Any] | None:
        if not _ID_RE.match(media_id or ""):
            return None
        meta_p = self.dir / f"m_{media_id}.json"
        if not meta_p.is_file():
            return None
        try:
            rec = json.loads(meta_p.read_text(encoding="utf-8"))
        except Exception:
            return None
        if rec.get("revoked") or float(rec.get("expiresEpoch") or 0) < time.time():
            return None
        return rec

    def get_media_file(self, media_id: str, variant: str = "preview") -> tuple[bytes | None, str, dict[str, Any] | None]:
        rec = self.get_media_meta(media_id)
        if rec is None:
            return None, "", None
        v = "hd" if variant == "hd" and rec.get("hasHd") else "preview"
        ext = rec.get("hdExt" if v == "hd" else "previewExt") or "jpg"
        mime = rec.get("hdMime" if v == "hd" else "previewMime") or "image/jpeg"
        fp = self.dir / f"{media_id}.{v}.{ext}"
        if not fp.is_file():
            return None, "", rec
        return fp.read_bytes(), mime, rec

    def get_gallery(self, gallery_id: str) -> dict[str, Any] | None:
        if not _ID_RE.match(gallery_id or ""):
            return None
        gp = self.dir / f"g_{gallery_id}.json"
        if not gp.is_file():
            return None
        try:
            grec = json.loads(gp.read_text(encoding="utf-8"))
        except Exception:
            return None
        if grec.get("revoked") or float(grec.get("expiresEpoch") or 0) < time.time():
            return None
        return grec

    def submit_feedback(
        self,
        gallery_id: str,
        *,
        status: str,
        comment: str = "",
        selected_media_ids: list[str] | None = None,
        reviewer: str = "",
    ) -> dict[str, Any] | None:
        if not _ID_RE.match(gallery_id or ""):
            return None
        norm_status = str(status or "comment").strip().lower()
        if norm_status not in _FEEDBACK_STATUSES:
            norm_status = "comment"
        clean_comment = str(comment or "").strip()[:2000]
        clean_reviewer = str(reviewer or "human").strip()[:64] or "human"
        clean_sel = [str(x).strip() for x in (selected_media_ids or []) if _ID_RE.match(str(x).strip())][:20]
        now = time.time()
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now))

        with self._cond:
            gp = self.dir / f"g_{gallery_id}.json"
            if not gp.is_file():
                return None
            grec = json.loads(gp.read_text(encoding="utf-8"))
            if grec.get("revoked") or float(grec.get("expiresEpoch") or 0) < now:
                return None
            fb = dict(grec.get("feedback") or {})
            history = list(fb.get("history") or [])
            entry = {
                "status": norm_status,
                "comment": clean_comment,
                "selectedMediaIds": clean_sel,
                "reviewer": clean_reviewer,
                "ts": now_iso,
                "tsEpoch": now,
            }
            history.append(entry)
            grec["feedback"] = {
                "status": norm_status,
                "comment": clean_comment,
                "selectedMediaIds": clean_sel,
                "reviewer": clean_reviewer,
                "updatedAt": now_iso,
                "updatedEpoch": now,
                "history": history[-30:],
            }
            gp.write_text(json.dumps(grec, ensure_ascii=False, indent=2), encoding="utf-8")
            self._cond.notify_all()
            return grec["feedback"]

    def wait_feedback(self, gallery_id: str, *, since_epoch: float = 0.0, timeout_sec: float = 30.0) -> dict[str, Any] | None:
        deadline = time.time() + max(1.0, min(60.0, float(timeout_sec or 30.0)))
        with self._cond:
            while True:
                grec = self.get_gallery(gallery_id)
                if grec is None:
                    return None
                fb = grec.get("feedback") or {}
                if float(fb.get("updatedEpoch") or 0.0) > since_epoch and fb.get("status") != "pending":
                    return {"timedOut": False, "galleryId": gallery_id, "feedback": fb}
                rem = deadline - time.time()
                if rem <= 0:
                    return {"timedOut": True, "galleryId": gallery_id, "feedback": fb}
                self._cond.wait(timeout=min(rem, 1.0))

    def list_recent(self, limit: int = 20) -> dict[str, Any]:
        lim = max(1, min(100, int(limit or 20)))
        now = time.time()
        galleries: list[dict[str, Any]] = []
        media_items: list[dict[str, Any]] = []
        with self._lock:
            if self.dir.exists():
                for gp in self.dir.glob("g_*.json"):
                    try:
                        g = json.loads(gp.read_text(encoding="utf-8"))
                        if not g.get("revoked") and float(g.get("expiresEpoch") or 0) >= now:
                            galleries.append({
                                "galleryId": g["galleryId"],
                                "title": g.get("title", ""),
                                "count": len(g.get("mediaIds") or []),
                                "feedbackStatus": (g.get("feedback") or {}).get("status", "pending"),
                                "createdAt": g.get("createdAt", ""),
                                "expiresAt": g.get("expiresAt", ""),
                            })
                    except Exception:
                        pass
                for mp in self.dir.glob("m_*.json"):
                    try:
                        m = json.loads(mp.read_text(encoding="utf-8"))
                        if not m.get("revoked") and float(m.get("expiresEpoch") or 0) >= now:
                            media_items.append({
                                "mediaId": m["mediaId"],
                                "title": m.get("title", ""),
                                "source": m.get("source", ""),
                                "bytes": m.get("bytes", 0),
                                "width": m.get("width", 0),
                                "height": m.get("height", 0),
                                "createdAt": m.get("createdAt", ""),
                                "expiresAt": m.get("expiresAt", ""),
                            })
                    except Exception:
                        pass
        galleries.sort(key=lambda x: x.get("createdAt", ""), reverse=True)
        media_items.sort(key=lambda x: x.get("createdAt", ""), reverse=True)
        return {"galleries": galleries[:lim], "media": media_items[:lim]}

    def revoke(self, *, media_id: str = "", gallery_id: str = "") -> dict[str, Any]:
        revoked_media: list[str] = []
        revoked_galleries: list[str] = []
        with self._cond:
            if gallery_id and _ID_RE.match(gallery_id):
                gp = self.dir / f"g_{gallery_id}.json"
                if gp.is_file():
                    try:
                        g = json.loads(gp.read_text(encoding="utf-8"))
                        g["revoked"] = True
                        gp.write_text(json.dumps(g, ensure_ascii=False), encoding="utf-8")
                        revoked_galleries.append(gallery_id)
                        for mid in g.get("mediaIds") or []:
                            self._revoke_one_media_locked(mid, revoked_media)
                        if g.get("contactSheetId"):
                            self._revoke_one_media_locked(g["contactSheetId"], revoked_media)
                    except Exception:
                        pass
            if media_id and _ID_RE.match(media_id):
                self._revoke_one_media_locked(media_id, revoked_media)
            self._cond.notify_all()
        return {"revokedMedia": revoked_media, "revokedGalleries": revoked_galleries}

    def _revoke_one_media_locked(self, media_id: str, out: list[str]) -> None:
        if not _ID_RE.match(media_id or ""):
            return
        mp = self.dir / f"m_{media_id}.json"
        if mp.is_file():
            try:
                m = json.loads(mp.read_text(encoding="utf-8"))
                m["revoked"] = True
                mp.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
                self._delete_media_files_locked(media_id, m)
                out.append(media_id)
            except Exception:
                pass


def get_store(board: Any) -> MediaStore:
    if board is None or not getattr(board, "dir", None):
        raise ValueError("任务板存储未初始化")
    key = str(Path(board.dir).resolve())
    with _STORES_LOCK:
        st = _STORES.get(key)
        if st is None:
            st = MediaStore(board.dir)
            _STORES[key] = st
        return st


# ── Interactive HTML5 Review Gallery ─────────────────────────────────────────

def _render_gallery_html(store: MediaStore, grec: dict[str, Any], exp: int) -> bytes:
    gid = str(grec["galleryId"])
    title = html.escape(str(grec.get("title") or "Visual Review Gallery"))
    desc = html.escape(str(grec.get("description") or ""))
    expires_at = html.escape(str(grec.get("expiresAt") or ""))
    fb = grec.get("feedback") or {}
    fb_sig = store.sign("feedback", gid, "post", exp)
    fb_action = f"/_board/mcp/gallery/{gid}/feedback?{urlencode({'exp': str(exp), 'sig': fb_sig})}"

    items_js: list[dict[str, Any]] = []
    cards_html: list[str] = []
    sheet_id = str(grec.get("contactSheetId") or "")
    if sheet_id:
        srec = store.get_media_meta(sheet_id)
        if srec:
            s_ext = srec.get("previewExt") or "jpg"
            s_url = f"/_board/mcp/media/{sheet_id}.{s_ext}?{urlencode({'variant': 'preview', 'exp': str(exp), 'sig': store.sign('media', sheet_id, 'preview', exp)})}"
            cards_html.append(
                f'<div class="sheet-banner"><div class="sheet-head">拼图总览 · {html.escape(srec.get("title", ""))}</div>'
                f'<img src="{html.escape(s_url)}" alt="Contact Sheet" loading="lazy"></div>'
            )

    for idx, mid in enumerate(grec.get("mediaIds") or []):
        mrec = store.get_media_meta(mid)
        if not mrec:
            continue
        p_ext = mrec.get("previewExt") or "jpg"
        h_ext = mrec.get("hdExt") or p_ext
        p_url = f"/_board/mcp/media/{mid}.{p_ext}?{urlencode({'variant': 'preview', 'exp': str(exp), 'sig': store.sign('media', mid, 'preview', exp)})}"
        h_var = "hd" if mrec.get("hasHd") else "preview"
        h_url = f"/_board/mcp/media/{mid}.{h_ext}?{urlencode({'variant': h_var, 'exp': str(exp), 'sig': store.sign('media', mid, h_var, exp)})}"
        m_title = html.escape(str(mrec.get("title") or f"Image {idx + 1}"))
        m_cap = html.escape(str(mrec.get("caption") or ""))
        dims = f"{mrec.get('width', 0)}×{mrec.get('height', 0)}"
        kb = max(1, int(round(int(mrec.get("bytes") or 0) / 1024)))
        items_js.append({
            "id": mid,
            "title": str(mrec.get("title") or f"Image {idx + 1}"),
            "caption": str(mrec.get("caption") or ""),
            "previewUrl": p_url,
            "hdUrl": h_url,
            "dims": dims,
            "kb": kb,
        })
        cards_html.append(
            f'<article class="card" data-idx="{len(items_js) - 1}" data-id="{html.escape(mid)}">'
            f'<div class="thumb-wrap"><img src="{html.escape(p_url)}" alt="{m_title}" loading="lazy">'
            f'<span class="badge">#{idx + 1} · {dims} · {kb}KB</span></div>'
            f'<div class="card-body"><div class="card-title">{m_title}</div>'
            f'{f"<div class=card-cap>{m_cap}</div>" if m_cap else ""}'
            f'<div class="card-actions">'
            f'<label class="pick"><input type="checkbox" class="sel-chk" value="{html.escape(mid)}"> 选中</label>'
            f'<a class="hd-link" href="{html.escape(h_url)}" target="_blank" rel="noopener">原图</a>'
            f'</div></div></article>'
        )

    safe_json = json.dumps(items_js, ensure_ascii=False).replace("</", "<\\/")
    fb_status = html.escape(str(fb.get("status") or "pending"))
    fb_comment = html.escape(str(fb.get("comment") or ""))

    doc = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · AllHarness Review</title>
<style>
:root{{--bg:#0b1120;--card:#111827;--line:#1f2937;--txt:#e5e7eb;--muted:#94a3b8;--acc:#38bdf8;--ok:#22c55e;--warn:#f59e0b;}}
*{{box-sizing:border-box}} body{{margin:0;background:var(--bg);color:var(--txt);font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;line-height:1.5}}
.wrap{{max-width:1360px;margin:0 auto;padding:18px}}
header{{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:12px;padding-bottom:14px;border-bottom:1px solid var(--line)}}
h1{{margin:0;font-size:20px}} .meta{{color:var(--muted);font-size:13px}}
.toolbar{{display:flex;gap:8px;flex-wrap:wrap;margin:14px 0}}
button,.hd-link{{background:#1e293b;color:var(--txt);border:1px solid #334155;border-radius:8px;padding:7px 12px;cursor:pointer;font-size:13px;text-decoration:none}}
button:hover,.hd-link:hover{{border-color:var(--acc)}} button.primary{{background:#0284c7;border-color:#0284c7;color:#fff}}
.sheet-banner{{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px;margin-bottom:16px}}
.sheet-head{{font-size:13px;color:var(--muted);margin-bottom:8px}} .sheet-banner img{{width:100%;border-radius:8px;display:block}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(290px,1fr));gap:14px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:12px;overflow:hidden;display:flex;flex-direction:column}}
.thumb-wrap{{position:relative;background:#020617;aspect-ratio:16/10;overflow:hidden;cursor:zoom-in}}
.thumb-wrap img{{width:100%;height:100%;object-fit:contain;display:block}}
.badge{{position:absolute;left:8px;bottom:8px;background:rgba(2,6,23,.78);padding:2px 8px;border-radius:999px;font-size:11px;color:#cbd5e1}}
.card-body{{padding:10px 12px;display:flex;flex-direction:column;gap:6px}} .card-title{{font-weight:600;font-size:14px}} .card-cap{{font-size:12px;color:var(--muted)}}
.card-actions{{display:flex;justify-content:space-between;align-items:center;margin-top:4px;font-size:12px}}
.feedback-box{{margin-top:20px;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px}}
.feedback-box textarea{{width:100%;min-height:74px;background:#020617;color:var(--txt);border:1px solid #334155;border-radius:8px;padding:8px;margin:8px 0;font-family:inherit}}
.lb{{position:fixed;inset:0;background:rgba(2,6,23,.94);display:none;flex-direction:column;z-index:50}}
.lb.open{{display:flex}} .lb-bar{{display:flex;justify-content:space-between;align-items:center;padding:10px 16px;border-bottom:1px solid #1e293b}}
.lb-stage{{flex:1;display:flex;align-items:center;justify-content:center;gap:12px;padding:12px;overflow:auto}}
.lb-stage img{{max-width:95%;max-height:85vh;object-fit:contain;border-radius:8px}}
.cmp .lb-stage img{{max-width:48%;max-height:82vh}}
</style></head><body><div class="wrap">
<header><div><h1>{title}</h1><div class="meta">{desc or "交互式高清审阅画廊"} · 有效期至 {expires_at} · 当前状态: <strong id="fbState">{fb_status}</strong></div></div>
<div class="toolbar"><button id="btnCompare">对比前两张选中图</button><button id="btnSelectAll">全选/取消</button></div></header>
<div class="grid" id="grid">{"".join(cards_html)}</div>
<section class="feedback-box"><h3>提交审阅意见（直连远端 Agent）</h3>
<div class="meta">已选图片将自动附带给开发 Agent；提交后 Agent 可立即收到结果。</div>
<textarea id="fbComment" placeholder="输入修改意见或验收说明（可选）...">{fb_comment}</textarea>
<div class="toolbar">
<button class="primary" data-status="approved">通过 (Approve)</button>
<button data-status="changes_requested">需修改 (Request Changes)</button>
<button data-status="comment">仅批注 (Comment)</button>
<span id="fbMsg" class="meta"></span>
</div></section></div>
<div class="lb" id="lb"><div class="lb-bar"><span id="lbTitle"></span>
<div class="toolbar"><button id="lbPrev">上一张</button><button id="lbNext">下一张</button><button id="lbToggleHd">切换 HD 原图</button><button id="lbClose">关闭 (Esc)</button></div>
</div><div class="lb-stage" id="lbStage"></div></div>
<script>
const ITEMS={safe_json}; const FB_URL={json.dumps(fb_action)};
let cur=0, useHd=false;
const lb=document.getElementById('lb'), lbStage=document.getElementById('lbStage'), lbTitle=document.getElementById('lbTitle');
function renderLb(comparePair){{
  lb.classList.toggle('cmp', !!comparePair);
  if(comparePair){{
    lbTitle.textContent='对比: '+comparePair[0].title+' vs '+comparePair[1].title;
    lbStage.innerHTML='<img src="'+comparePair[0].hdUrl+'" alt=""><img src="'+comparePair[1].hdUrl+'" alt="">';
  }}else{{
    const it=ITEMS[cur]; if(!it) return;
    lbTitle.textContent='#'+(cur+1)+' '+it.title+' ('+it.dims+') ['+(useHd?'HD':'Preview')+']';
    lbStage.innerHTML='<img src="'+(useHd?it.hdUrl:it.previewUrl)+'" alt="">';
  }}
  lb.classList.add('open');
}}
document.getElementById('grid').addEventListener('click', e=>{{
  const wrap=e.target.closest('.thumb-wrap'); if(!wrap) return;
  const card=wrap.closest('.card'); cur=Number(card.dataset.idx||0); useHd=false; renderLb(null);
}});
document.getElementById('lbClose').onclick=()=>lb.classList.remove('open');
document.getElementById('lbPrev').onclick=()=>{{if(ITEMS.length){{cur=(cur-1+ITEMS.length)%ITEMS.length;renderLb(null);}}}};
document.getElementById('lbNext').onclick=()=>{{if(ITEMS.length){{cur=(cur+1)%ITEMS.length;renderLb(null);}}}};
document.getElementById('lbToggleHd').onclick=()=>{{useHd=!useHd;renderLb(null);}};
document.addEventListener('keydown', e=>{{
  if(!lb.classList.contains('open')) return;
  if(e.key==='Escape') lb.classList.remove('open');
  if(e.key==='ArrowLeft') document.getElementById('lbPrev').click();
  if(e.key==='ArrowRight') document.getElementById('lbNext').click();
}});
document.getElementById('btnSelectAll').onclick=()=>{{
  const chks=[...document.querySelectorAll('.sel-chk')];
  const allChecked=chks.every(c=>c.checked);
  chks.forEach(c=>c.checked=!allChecked);
}};
document.getElementById('btnCompare').onclick=()=>{{
  const sel=[...document.querySelectorAll('.sel-chk:checked')].map(c=>ITEMS.find(i=>i.id===c.value)).filter(Boolean);
  const pair=sel.length>=2?sel.slice(0,2):ITEMS.slice(0,2);
  if(pair.length>=2) renderLb(pair);
}};
document.querySelectorAll('.feedback-box button[data-status]').forEach(btn=>btn.onclick=async()=>{{
  const msg=document.getElementById('fbMsg'); msg.textContent='提交中...';
  const selectedMediaIds=[...document.querySelectorAll('.sel-chk:checked')].map(c=>c.value);
  const comment=document.getElementById('fbComment').value||'';
  try{{
    const r=await fetch(FB_URL,{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{status:btn.dataset.status,comment,selectedMediaIds}})}});
    const d=await r.json();
    if(d.ok){{document.getElementById('fbState').textContent=d.feedback.status;msg.textContent='已提交 ('+d.feedback.updatedAt+')';}}
    else msg.textContent='失败: '+(d.error||r.status);
  }}catch(err){{msg.textContent='网络错误';}}
}});
</script></body></html>"""
    return doc.encode("utf-8")


# ── Public Signed HTTP Handler ───────────────────────────────────────────────

def _qval(query: dict, key: str) -> str:
    raw = query.get(key)
    if isinstance(raw, (list, tuple)):
        return str(raw[0] if raw else "").strip()
    return str(raw or "").strip()


def _send_bytes(handler, status: int, headers: dict[str, str], body: bytes, *, head_only: bool = False) -> None:
    handler.send_response(status)
    for k, v in headers.items():
        handler.send_header(k, v)
    handler.end_headers()
    if not head_only and body:
        handler.wfile.write(body)


def handle_http_route(
    handler,
    *,
    method: str,
    route: str,
    query: dict,
    body: bytes,
    is_local: bool,
    board: Any,
    cors_headers: dict[str, str] | None = None,
    peer_ip: str = "",
) -> bool:
    """Serve signed media blobs, interactive review galleries, and gallery feedback."""
    del is_local, peer_ip
    if not (route.startswith("/_board/mcp/media/") or route.startswith("/_board/mcp/gallery/")):
        return False

    if board is None or not getattr(board, "dir", None):
        payload = json.dumps({"ok": False, "error": "Media store unavailable"}, ensure_ascii=False).encode("utf-8")
        _send_bytes(handler, 503, {"Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(payload))}, payload, head_only=(method == "HEAD"))
        return True

    store = get_store(board)

    if route.startswith("/_board/mcp/media/") and method in ("GET", "HEAD"):
        stem = route[len("/_board/mcp/media/"):].strip("/")
        if "/" in stem:
            payload = json.dumps({"ok": False, "error": "Invalid media path"}).encode("utf-8")
            _send_bytes(handler, 404, {"Content-Type": "application/json", "Content-Length": str(len(payload))}, payload, head_only=(method == "HEAD"))
            return True
        media_id = stem.split(".", 1)[0]
        variant = _qval(query, "variant") or "preview"
        if variant not in ("preview", "hd"):
            variant = "preview"
        try:
            exp = int(_qval(query, "exp") or 0)
        except ValueError:
            exp = 0
        sig = _qval(query, "sig")
        ok, reason = store.verify("media", media_id, variant, exp, sig)
        if not ok:
            st = 410 if reason == "expired" else 403
            payload = json.dumps({"ok": False, "error": f"Media link {reason}"}).encode("utf-8")
            _send_bytes(handler, st, {"Content-Type": "application/json", "Content-Length": str(len(payload))}, payload, head_only=(method == "HEAD"))
            return True
        raw_bytes, mime, rec = store.get_media_file(media_id, variant=variant)
        if raw_bytes is None or rec is None:
            payload = json.dumps({"ok": False, "error": "Media not found or expired"}).encode("utf-8")
            _send_bytes(handler, 404, {"Content-Type": "application/json", "Content-Length": str(len(payload))}, payload, head_only=(method == "HEAD"))
            return True
        etag = str(rec.get("etag") or "")
        inm = str(handler.headers.get("If-None-Match") or "").strip() if getattr(handler, "headers", None) else ""
        base_hdrs = {
            "Content-Type": mime,
            "Cache-Control": "private, max-age=3600",
            "Access-Control-Allow-Origin": "*",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f'inline; filename="{media_id}.{_EXT_BY_MIME.get(mime, "jpg")}"',
        }
        if etag:
            base_hdrs["ETag"] = etag
        if etag and inm == etag:
            base_hdrs["Content-Length"] = "0"
            _send_bytes(handler, 304, base_hdrs, b"", head_only=True)
            return True
        base_hdrs["Content-Length"] = str(len(raw_bytes))
        _send_bytes(handler, 200, base_hdrs, raw_bytes, head_only=(method == "HEAD"))
        return True

    if route.startswith("/_board/mcp/gallery/"):
        tail = route[len("/_board/mcp/gallery/"):].strip("/")
        parts = tail.split("/")
        gid = parts[0] if parts else ""
        if len(parts) == 1 and method in ("GET", "HEAD"):
            try:
                exp = int(_qval(query, "exp") or 0)
            except ValueError:
                exp = 0
            ok, reason = store.verify("gallery", gid, "view", exp, _qval(query, "sig"))
            if not ok:
                st = 410 if reason == "expired" else 403
                payload = json.dumps({"ok": False, "error": f"Gallery link {reason}"}).encode("utf-8")
                _send_bytes(handler, st, {"Content-Type": "application/json", "Content-Length": str(len(payload))}, payload, head_only=(method == "HEAD"))
                return True
            grec = store.get_gallery(gid)
            if grec is None:
                payload = json.dumps({"ok": False, "error": "Gallery not found or expired"}).encode("utf-8")
                _send_bytes(handler, 404, {"Content-Type": "application/json", "Content-Length": str(len(payload))}, payload, head_only=(method == "HEAD"))
                return True
            page_bytes = _render_gallery_html(store, grec, exp)
            hdrs = {
                "Content-Type": "text/html; charset=utf-8",
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'",
                "Content-Length": str(len(page_bytes)),
            }
            _send_bytes(handler, 200, hdrs, page_bytes, head_only=(method == "HEAD"))
            return True

        if len(parts) == 2 and parts[1] == "feedback" and method == "POST":
            try:
                exp = int(_qval(query, "exp") or 0)
            except ValueError:
                exp = 0
            ok, reason = store.verify("feedback", gid, "post", exp, _qval(query, "sig"))
            if not ok:
                st = 410 if reason == "expired" else 403
                payload = json.dumps({"ok": False, "error": f"Feedback link {reason}"}).encode("utf-8")
                _send_bytes(handler, st, {"Content-Type": "application/json", "Content-Length": str(len(payload))}, payload)
                return True
            if len(body) > _MAX_FEEDBACK_BODY:
                payload = json.dumps({"ok": False, "error": "Feedback payload too large"}).encode("utf-8")
                _send_bytes(handler, 413, {"Content-Type": "application/json", "Content-Length": str(len(payload))}, payload)
                return True
            try:
                req = json.loads(body or b"{}")
            except Exception:
                payload = json.dumps({"ok": False, "error": "Invalid JSON"}).encode("utf-8")
                _send_bytes(handler, 400, {"Content-Type": "application/json", "Content-Length": str(len(payload))}, payload)
                return True
            fb = store.submit_feedback(
                gid,
                status=str(req.get("status") or "comment"),
                comment=str(req.get("comment") or ""),
                selected_media_ids=req.get("selectedMediaIds") if isinstance(req.get("selectedMediaIds"), list) else [],
                reviewer=str(req.get("reviewer") or "human"),
            )
            if fb is None:
                payload = json.dumps({"ok": False, "error": "Gallery not found or expired"}).encode("utf-8")
                _send_bytes(handler, 404, {"Content-Type": "application/json", "Content-Length": str(len(payload))}, payload)
                return True
            payload = json.dumps({"ok": True, "feedback": fb}, ensure_ascii=False).encode("utf-8")
            _send_bytes(handler, 200, {"Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(payload))}, payload)
            return True

    return False


# ── MCP Tool Executors & Auto-Publishers ─────────────────────────────────────

def _read_project_image(ctx, project_arg: str, rel_path: str, *, ws_mode: str = "auto") -> tuple[dict | None, bytes | None, str, str, str]:
    proj, err = mcp_fs._resolve_project(ctx, project_arg, write=False, tool="media_publish", rel_path=rel_path, workspace_mode=ws_mode)
    if err or proj is None:
        return None, None, "", "", err
    target, clean_rel, err = mcp_fs._resolve_safe_path(proj["root"], rel_path, allow_root=False)
    if err or target is None:
        return proj, None, "", clean_rel, err
    if not target.is_file() or target.is_symlink():
        return proj, None, "", clean_rel, f"图片文件不存在或为符号链接: {clean_rel}"
    if target.stat().st_size > _MAX_SOURCE_BYTES:
        return proj, None, "", clean_rel, f"源图片超过 {_MAX_SOURCE_BYTES // (1024 * 1024)}MB 上限: {clean_rel}"
    raw = target.read_bytes()
    mime = detect_image_mime(raw)
    if not mime or Path(clean_rel).suffix.lower() not in _IMAGE_EXTS:
        return proj, None, "", clean_rel, f"仅支持 PNG/JPEG/WebP 图片: {clean_rel}"
    return proj, raw, mime, clean_rel, ""


def _collect_dir_images(ctx, project_arg: str, rel_dir: str, glob_pat: str, *, ws_mode: str = "auto") -> tuple[dict | None, list[tuple[str, bytes, str]], str]:
    proj, err = mcp_fs._resolve_project(ctx, project_arg, write=False, tool="media_publish", rel_path=rel_dir, workspace_mode=ws_mode)
    if err or proj is None:
        return None, [], err
    target, clean_rel, err = mcp_fs._resolve_safe_path(proj["root"], rel_dir, allow_root=True)
    if err or target is None or not target.is_dir() or target.is_symlink():
        return proj, [], err or f"目录不存在或为符号链接: {clean_rel}"
    pat = str(glob_pat or "*").strip() or "*"
    files = sorted(
        [p for p in target.glob(pat) if p.is_file() and not p.is_symlink() and p.suffix.lower() in _IMAGE_EXTS],
        key=lambda p: p.name.lower(),
    )[:12]
    if not files:
        return proj, [], f"目录 {clean_rel} 中未找到匹配的图片文件"
    out: list[tuple[str, bytes, str]] = []
    for p in files:
        if p.stat().st_size > _MAX_SOURCE_BYTES:
            continue
        raw = p.read_bytes()
        mime = detect_image_mime(raw)
        if mime:
            rel_item = f"{clean_rel}/{p.name}".strip("/")
            out.append((rel_item, raw, mime))
    if not out:
        return proj, [], "未找到有效的图片文件"
    return proj, out, ""


def _inline_decision(
    args: dict[str, Any] | None,
    ctx: Any,
    *,
    has_signed_media: bool = True,
    image_bytes: int = 0,
) -> tuple[bool, str]:
    if isinstance(args, dict) and args.get("includeImage") is not None:
        val = bool(args.get("includeImage"))
        return val, ("" if val else "explicitly_disabled")
    is_local = True if ctx is None else bool(getattr(ctx, "is_local", True))
    if is_local or not has_signed_media:
        return True, ""

    board = getattr(ctx, "board", None)
    max_inline = 220 * 1024
    if board is not None and getattr(board, "dir", None):
        try:
            max_inline = int(mcp_settings.get_store(board).get().get("inlineImageMaxBytes", 220 * 1024))
        except Exception:
            pass
    if max_inline <= 0:
        return False, "inline_disabled_by_config"

    explicit_hdr = bool(getattr(ctx, "inline_images", False))
    from . import mcp_telemetry
    cname = str(getattr(ctx, "client_name", "") or "")
    tlabel = str((getattr(ctx, "token_meta", None) or {}).get("label") or "")
    fam = mcp_telemetry.normalize_client_family(cname, tlabel)
    if explicit_hdr or fam in _CLI_INLINE_FAMILIES:
        if image_bytes > 0 and image_bytes > max_inline:
            return False, "exceeds_inline_budget"
        return True, ""
    return False, "remote_default_signed_url_only"


def should_inline_image(
    args: dict[str, Any] | None,
    ctx: Any,
    *,
    has_signed_media: bool = True,
    image_bytes: int = 0,
) -> bool:
    """Return True if tool output should inline Base64 image blocks."""
    ok, _ = _inline_decision(args, ctx, has_signed_media=has_signed_media, image_bytes=image_bytes)
    return ok


def inline_image_omitted_reason(
    args: dict[str, Any] | None,
    ctx: Any,
    *,
    has_signed_media: bool = True,
    image_bytes: int = 0,
) -> str:
    _, reason = _inline_decision(args, ctx, has_signed_media=has_signed_media, image_bytes=image_bytes)
    return reason


def exec_media_publish(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """Publish 1..12 project images, directories, or existing mediaIds to signed HTTPS URLs & review gallery."""
    board = getattr(ctx, "board", None)
    if board is None or not getattr(board, "dir", None):
        return {"ok": False, "error": "任务板存储未初始化"}

    preset = str(args.get("preset") or "review").strip().lower()
    fmt = str(args.get("format") or "jpeg").strip().lower()
    ttl_sec = int(args.get("ttlSec") or _DEFAULT_TTL_SEC)
    raw_sheet = args.get("contactSheet")
    make_gallery = bool(args.get("gallery", True))
    ws_mode = str(args.get("workspace") or "auto").strip().lower()
    if ws_mode not in ("auto", "main", "worktree"):
        ws_mode = "auto"

    sources: list[tuple[str, bytes, str, str]] = []
    proj_key = str(args.get("project") or getattr(ctx, "project", "") or "")
    store = get_store(board)
    base_url = resolve_public_base_url(board, ctx)
    actor = str(getattr(ctx, "agent", "") or "")

    raw_b64 = str(args.get("base64Data") or "").strip()
    if raw_b64:
        try:
            raw = base64.b64decode(raw_b64, validate=True)
        except Exception:
            return {"ok": False, "error": "base64Data 解码失败"}
        mime = detect_image_mime(raw) or str(args.get("mimeType") or "image/png")
        sources.append((str(args.get("title") or "Uploaded Image"), raw, mime, ""))

    paths_list = args.get("paths") if isinstance(args.get("paths"), list) else []
    single_path = str(args.get("path") or "").strip()
    if single_path:
        proj, err = mcp_fs._resolve_project(ctx, proj_key, write=False, tool="media_publish", rel_path=single_path, workspace_mode=ws_mode)
        if err or proj is None:
            return {"ok": False, "error": err}
        proj_key = proj["key"]
        target, clean_rel, err = mcp_fs._resolve_safe_path(proj["root"], single_path, allow_root=True)
        if err or target is None:
            return {"ok": False, "error": err}
        if target.is_dir():
            _, dir_items, d_err = _collect_dir_images(ctx, proj_key, single_path, str(args.get("glob") or "*"), ws_mode=ws_mode)
            if d_err:
                return {"ok": False, "error": d_err}
            for r_path, r_bytes, r_mime in dir_items:
                sources.append((Path(r_path).name, r_bytes, r_mime, r_path))
        else:
            _, r_bytes, r_mime, r_clean, r_err = _read_project_image(ctx, proj_key, single_path, ws_mode=ws_mode)
            if r_err or r_bytes is None:
                return {"ok": False, "error": r_err}
            sources.append((str(args.get("title") or Path(r_clean).name), r_bytes, r_mime, r_clean))

    for p_item in paths_list[:12]:
        _, r_bytes, r_mime, r_clean, r_err = _read_project_image(ctx, proj_key, str(p_item), ws_mode=ws_mode)
        if r_err or r_bytes is None:
            return {"ok": False, "error": r_err}
        sources.append((Path(r_clean).name, r_bytes, r_mime, r_clean))

    existing_ids = [str(x).strip() for x in (args.get("mediaIds") or []) if _ID_RE.match(str(x).strip())]
    if not sources and not existing_ids:
        return {"ok": False, "error": "请提供 path、paths、mediaIds 或 base64Data"}

    published_items: list[dict[str, Any]] = []
    hd_pairs: list[tuple[bytes, str]] = []
    first_preview: tuple[bytes, str] | None = None

    for label, raw, mime, r_path in sources[:12]:
        comp_b, comp_mime, meta = smart_compress_image(raw, mime, preset=preset, fmt=fmt, allow_passthrough=(preset == "original"))
        if not comp_b:
            return {"ok": False, "error": meta.get("error") or "图片压缩失败"}
        item = store.publish_image(
            comp_b,
            comp_mime,
            hd_bytes=raw,
            hd_mime=mime,
            title=label,
            caption=str(args.get("caption") or ""),
            source="media_publish",
            project=proj_key,
            rel_path=r_path,
            meta=meta,
            ttl_sec=ttl_sec,
            actor=actor,
            base_url=base_url,
        )
        published_items.append(item)
        hd_pairs.append((raw, label))
        if first_preview is None:
            first_preview = (comp_b, comp_mime)

    for mid in existing_ids:
        raw_h, mime_h, mrec = store.get_media_file(mid, variant="hd")
        if raw_h and mrec:
            hd_pairs.append((raw_h, str(mrec.get("title") or mid)))

    sheet_item: dict[str, Any] | None = None
    should_sheet = (len(hd_pairs) >= 2) if raw_sheet is None else (bool(raw_sheet) and len(hd_pairs) >= 2)
    if should_sheet:
        try:
            s_bytes, s_mime, s_meta = compose_contact_sheet(hd_pairs[:12], title=str(args.get("title") or proj_key or "Visual Contact Sheet"), preset=preset, fmt=fmt)
            sheet_item = store.publish_image(
                s_bytes, s_mime, title=str(args.get("title") or "Contact Sheet"),
                source="contact_sheet", project=proj_key, meta=s_meta, ttl_sec=ttl_sec, actor=actor, base_url=base_url,
            )
            first_preview = (s_bytes, s_mime)
        except Exception:
            pass

    gallery_info: dict[str, Any] = {}
    all_ids = [it["mediaId"] for it in published_items] + existing_ids
    if make_gallery and all_ids:
        gallery_info = store.create_gallery(
            all_ids,
            title=str(args.get("title") or (published_items[0]["title"] if published_items else "Review Gallery")),
            description=str(args.get("caption") or ""),
            contact_sheet_id=sheet_item["mediaId"] if sheet_item else "",
            project=proj_key,
            actor=actor,
            ttl_sec=ttl_sec,
            base_url=base_url,
        )

    md_lines = [sheet_item["markdown"]] if sheet_item else []
    md_lines.extend(it["markdown"] for it in published_items[:6])
    if gallery_info.get("galleryUrl"):
        md_lines.append(f"[打开交互式高清审阅画廊 ({len(all_ids)} 张)]({gallery_info['galleryUrl']})")

    has_signed = bool(published_items or sheet_item or gallery_info)
    first_bytes = len(first_preview[0]) if first_preview is not None else 0
    include_img = should_inline_image(args, ctx, has_signed_media=has_signed, image_bytes=first_bytes)
    inline_ready = bool(include_img and first_preview is not None)
    res: dict[str, Any] = {
        "ok": True,
        "count": len(published_items),
        "items": published_items,
        "contactSheet": sheet_item,
        "gallery": gallery_info or None,
        "markdownBundle": "\n\n".join(md_lines),
        "inlineImage": inline_ready,
        "inlineImageBytes": first_bytes if inline_ready else 0,
        "userDeliveryHint": "可直接将 markdownBundle 中的 Markdown 图片和画廊链接嵌入回复，用户在手机或远程聊天框即可直接查看与批注。",
    }
    if inline_ready and first_preview is not None:
        res["_image"] = base64.b64encode(first_preview[0]).decode("ascii")
        res["_imageMime"] = first_preview[1]
    elif not include_img:
        reason = inline_image_omitted_reason(args, ctx, has_signed_media=has_signed, image_bytes=first_bytes)
        if reason:
            res["inlineImageOmittedReason"] = reason
    return res


def exec_media_inspect_crop(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """Crop a 1:1 HD detail region from a published mediaId or project image."""
    board = getattr(ctx, "board", None)
    if board is None or not getattr(board, "dir", None):
        return {"ok": False, "error": "任务板存储未初始化"}
    crop_arg = args.get("crop")
    if not isinstance(crop_arg, dict):
        return {"ok": False, "error": "缺少 crop 参数 {x, y, width, height}"}

    store = get_store(board)
    src_bytes: bytes | None = None
    src_title = str(args.get("title") or "Detail Crop")
    proj_key = str(args.get("project") or getattr(ctx, "project", "") or "")
    rel_path = ""

    mid = str(args.get("mediaId") or "").strip()
    if mid:
        raw_hd, _, mrec = store.get_media_file(mid, variant="hd")
        if raw_hd is None:
            return {"ok": False, "error": f"未找到或已过期的 mediaId: {mid}"}
        src_bytes = raw_hd
        proj_key = str(mrec.get("project") or proj_key)
        rel_path = str(mrec.get("relPath") or "")
        if not args.get("title"):
            src_title = f"{mrec.get('title', mid)} (局部放大)"
    elif args.get("path"):
        _, r_bytes, _, clean_rel, err = _read_project_image(ctx, proj_key, str(args["path"]))
        if err or r_bytes is None:
            return {"ok": False, "error": err}
        src_bytes = r_bytes
        rel_path = clean_rel
        if not args.get("title"):
            src_title = f"{Path(clean_rel).name} (局部放大)"
    else:
        return {"ok": False, "error": "请提供 mediaId 或 project+path"}

    try:
        cropped_png, rect_info = crop_image_bytes(src_bytes, crop_arg)
    except Exception as exc:
        return {"ok": False, "error": f"局部裁剪失败: {exc}"}

    preset = str(args.get("preset") or "hd").strip().lower()
    fmt = str(args.get("format") or "jpeg").strip().lower()
    comp_b, comp_mime, meta = smart_compress_image(cropped_png, "image/png", preset=preset, fmt=fmt)
    if not comp_b:
        return {"ok": False, "error": meta.get("error") or "裁剪压缩失败"}

    base_url = resolve_public_base_url(board, ctx)
    pub = store.publish_image(
        comp_b, comp_mime, hd_bytes=cropped_png, hd_mime="image/png",
        title=src_title, source="media_inspect_crop", project=proj_key, rel_path=rel_path,
        meta=meta, ttl_sec=int(args.get("ttlSec") or _DEFAULT_TTL_SEC),
        actor=str(getattr(ctx, "agent", "") or ""), base_url=base_url,
    )
    inline_img = should_inline_image(args, ctx, has_signed_media=bool(pub), image_bytes=len(comp_b))
    out: dict[str, Any] = {
        "ok": True,
        "cropRect": rect_info,
        "media": pub,
        "inlineImage": inline_img,
        "inlineImageBytes": len(comp_b) if inline_img else 0,
    }
    if inline_img:
        out["_image"] = base64.b64encode(comp_b).decode("ascii")
        out["_imageMime"] = comp_mime
    else:
        reason = inline_image_omitted_reason(args, ctx, has_signed_media=bool(pub), image_bytes=len(comp_b))
        if reason:
            out["inlineImageOmittedReason"] = reason
    return out


def exec_media_gallery_feedback(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """Query, wait for, list, or revoke interactive review galleries & media links."""
    board = getattr(ctx, "board", None)
    if board is None or not getattr(board, "dir", None):
        return {"ok": False, "error": "任务板存储未初始化"}
    store = get_store(board)
    action = str(args.get("action") or "get").strip().lower()
    gid = str(args.get("galleryId") or "").strip()
    mid = str(args.get("mediaId") or "").strip()

    if action == "list":
        return {"ok": True, **store.list_recent(limit=int(args.get("limit") or 20))}

    if action == "revoke":
        role = str(getattr(ctx, "role", "viewer") or "viewer")
        actor = str(getattr(ctx, "agent", "") or "")
        if role != "operator":
            grec = store.get_gallery(gid) if gid else None
            mrec = store.get_media_meta(mid) if mid else None
            owner = (grec or mrec or {}).get("actor", "")
            if not owner or owner != actor:
                return {"ok": False, "error": "撤销非本人发布的媒体链接需要 operator 权限"}
        return {"ok": True, **store.revoke(media_id=mid, gallery_id=gid)}

    if not gid:
        return {"ok": False, "error": "请提供 galleryId"}
    if action == "get":
        grec = store.get_gallery(gid)
        if grec is None:
            return {"ok": False, "error": f"未找到或已过期的 galleryId: {gid}"}
        return {"ok": True, "galleryId": gid, "title": grec.get("title", ""), "feedback": grec.get("feedback", {}), "expiresAt": grec.get("expiresAt", "")}
    if action == "wait":
        since_ts = float(args.get("sinceEpoch") or 0.0)
        timeout = float(args.get("timeoutSec") or 25.0)
        res = store.wait_feedback(gid, since_epoch=since_ts, timeout_sec=timeout)
        if res is None:
            return {"ok": False, "error": f"未找到或已过期的 galleryId: {gid}"}
        return {"ok": True, **res}
    return {"ok": False, "error": f"未知 action: {action}"}


def auto_publish_tool_images(board: Any, ctx: Any, tool_name: str, obj: dict[str, Any]) -> dict[str, Any]:
    """Automatically publish native _image/_images tool outputs to signed HTTPS URLs."""
    if board is None or not getattr(board, "dir", None) or not isinstance(obj, dict):
        return obj
    try:
        store = get_store(board)
        base_url = resolve_public_base_url(board, ctx)
        actor = str(getattr(ctx, "agent", "") or "")
        proj = str(obj.get("project") or getattr(ctx, "project", "") or "")
        published: list[dict[str, Any]] = []

        if isinstance(obj.get("_image"), str) and obj["_image"]:
            raw = base64.b64decode(obj["_image"])
            mime = str(obj.get("_imageMime") or detect_image_mime(raw) or "image/jpeg")
            published.append(store.publish_image(
                raw, mime, title=str(obj.get("path") or tool_name), source=tool_name,
                project=proj, rel_path=str(obj.get("path") or ""), actor=actor, base_url=base_url,
            ))
        if isinstance(obj.get("_images"), list):
            for idx, item in enumerate(obj["_images"][:8]):
                if isinstance(item, dict) and isinstance(item.get("data"), str) and item["data"]:
                    raw = base64.b64decode(item["data"])
                    mime = str(item.get("mimeType") or detect_image_mime(raw) or "image/jpeg")
                    published.append(store.publish_image(
                        raw, mime, title=f"{tool_name} #{idx + 1}", source=tool_name,
                        project=proj, actor=actor, base_url=base_url,
                    ))
        if not published:
            return obj
        out = dict(obj)
        gallery = store.create_gallery([it["mediaId"] for it in published], title=f"{tool_name} Review", project=proj, actor=actor, base_url=base_url)
        out["media"] = {
            "count": len(published),
            "url": published[0]["url"],
            "markdown": published[0]["markdown"],
            "galleryUrl": gallery["galleryUrl"],
            "items": published,
            "markdownBundle": "\n\n".join([it["markdown"] for it in published] + [f"[打开审阅画廊]({gallery['galleryUrl']})"]),
            "userDeliveryHint": "可直接将 markdown 或 galleryUrl 发给用户查看。",
        }
        if not should_inline_image(None, ctx, has_signed_media=True) and out.get("inlineImage") is not True:
            out.pop("_image", None)
            out.pop("_imageMime", None)
            out.pop("_images", None)
            out["inlineImage"] = False
            out["inlineImageOmittedReason"] = "remote_default_signed_url_only"
        return out
    except Exception:
        return obj


def enhance_federated_mcp_result(board: Any, ctx: Any, *, tool_name: str, result_payload: dict[str, Any]) -> dict[str, Any]:
    """Compress oversized federated MCP images (e.g. Blender look) and attach signed HTTPS URLs."""
    if board is None or not getattr(board, "dir", None) or not isinstance(result_payload, dict):
        return result_payload
    content = result_payload.get("content")
    if not isinstance(content, list):
        return result_payload
    try:
        store = get_store(board)
        base_url = resolve_public_base_url(board, ctx)
        actor = str(getattr(ctx, "agent", "") or "")
        proj = str(getattr(ctx, "project", "") or "")
        published: list[dict[str, Any]] = []
        new_content: list[Any] = []
        img_idx = 0

        keep_inline = should_inline_image(None, ctx, has_signed_media=True)
        for blk in content:
            if isinstance(blk, dict) and blk.get("type") == "image" and isinstance(blk.get("data"), str) and blk["data"]:
                img_idx += 1
                raw = base64.b64decode(blk["data"])
                orig_mime = str(blk.get("mimeType") or detect_image_mime(raw) or "image/png")
                if len(raw) > 420 * 1024:
                    comp_b, comp_mime, meta = smart_compress_image(raw, orig_mime, preset="review", fmt="jpeg")
                    if comp_b:
                        if keep_inline:
                            new_content.append({"type": "image", "mimeType": comp_mime, "data": base64.b64encode(comp_b).decode("ascii")})
                        pub = store.publish_image(
                            comp_b, comp_mime, hd_bytes=raw, hd_mime=orig_mime,
                            title=f"{tool_name} #{img_idx}", source=tool_name, project=proj,
                            meta=meta, actor=actor, base_url=base_url,
                        )
                        published.append(pub)
                        continue
                if keep_inline:
                    new_content.append(blk)
                pub = store.publish_image(
                    raw, orig_mime, title=f"{tool_name} #{img_idx}", source=tool_name,
                    project=proj, actor=actor, base_url=base_url,
                )
                published.append(pub)
            else:
                new_content.append(blk)

        if not published:
            return result_payload

        gallery = store.create_gallery([it["mediaId"] for it in published], title=f"{tool_name} Review", project=proj, actor=actor, base_url=base_url)
        media_meta: dict[str, Any] = {
            "count": len(published),
            "url": published[0]["url"],
            "markdown": published[0]["markdown"],
            "galleryUrl": gallery["galleryUrl"],
            "items": published,
            "markdownBundle": "\n\n".join([it["markdown"] for it in published] + [f"[打开审阅画廊]({gallery['galleryUrl']})"]),
            "userDeliveryHint": "可直接将 markdown 或 galleryUrl 发给用户查看。",
        }
        if not keep_inline:
            media_meta["inlineImage"] = False
            media_meta["inlineImageOmittedReason"] = "remote_default_signed_url_only"
        new_content.append({"type": "text", "text": json.dumps({"media": media_meta}, ensure_ascii=False, separators=(",", ":"))})
        out = dict(result_payload)
        out["content"] = new_content
        if isinstance(out.get("structuredContent"), dict):
            sc = dict(out["structuredContent"])
            sc["media"] = media_meta
            out["structuredContent"] = sc
        return out
    except Exception:
        return result_payload
