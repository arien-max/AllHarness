#!/usr/bin/env python3
"""Build the AllHarness Windows embeddable-Python bundle and installer inputs.

The script is intentionally stdlib-only: it can run offline once the pinned
Python embeddable ZIP is present in the cache, and it does not require pip,
Pillow, pyinstaller, or a preconfigured Visual Studio shell.
"""
from __future__ import annotations

import argparse
import binascii
import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

THIS_DIR = Path(__file__).resolve().parent
REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_OUT_DIR = REPO_ROOT / "var" / "dist" / "allharness-windows"
PYTHON_VERSION = "3.11.9"
PYTHON_EMBED_NAME = f"python-{PYTHON_VERSION}-embed-amd64.zip"
PYTHON_EMBED_URL = f"https://www.python.org/ftp/python/{PYTHON_VERSION}/{PYTHON_EMBED_NAME}"
PYTHON_EMBED_SHA256 = "009d6bf7e3b2ddca3d784fa09f90fe54336d5b60f0e0f305c37f400bf83cfd3b"
WEBVIEW2_SDK_VERSION = "1.0.4314.35"
WEBVIEW2_NUPKG_NAME = f"microsoft.web.webview2.{WEBVIEW2_SDK_VERSION}.nupkg"
WEBVIEW2_NUPKG_URL = f"https://www.nuget.org/api/v2/package/Microsoft.Web.WebView2/{WEBVIEW2_SDK_VERSION}"
WEBVIEW2_NUPKG_SHA256 = "90778deb1b77e36292828b4b5833c9255c27533f40e0ddd55891ae718944edc4"

APP_SOURCE = REPO_ROOT / "tools" / "agent_board"
LAUNCHER_DIR = THIS_DIR / "launcher"
CLIENT_DIR = THIS_DIR / "client"
EXCLUDED_APP_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "packaging", "dist"}
EXCLUDED_APP_FILES = {
    "agentboard-brand-sheet.png",
    "agentboard-logo.png",
    "agentboard-icon.png",
    "agentboard-mark.png",
    "allharness-icon.png",
}
ICON_TARGETS = (16, 32, 48, 64, 128, 256)


class BuildError(RuntimeError):
    """A user-actionable build failure."""


def log(message: str) -> None:
    print(f"[build] {message}", flush=True)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def rel_display(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def run_checked(argv: list[str], *, cwd: Path | None = None) -> None:
    shown = subprocess.list2cmdline([str(x) for x in argv])
    log(f"+ {shown}" + (f"  (cwd={cwd})" if cwd else ""))
    proc = subprocess.run([str(x) for x in argv], cwd=str(cwd) if cwd else None)
    if proc.returncode != 0:
        raise BuildError(f"command failed with exit code {proc.returncode}: {shown}")


def run_shell_checked(command: str, *, cwd: Path | None = None) -> None:
    log(f"+ {command}" + (f"  (cwd={cwd})" if cwd else ""))
    proc = subprocess.run(command, cwd=str(cwd) if cwd else None, shell=True)
    if proc.returncode != 0:
        raise BuildError(f"command failed with exit code {proc.returncode}: {command}")


def load_project_version() -> str:
    text = (APP_SOURCE / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r"(?m)^version\s*=\s*[\"']([^\"']+)[\"']", text)
    if not match:
        raise BuildError("could not read project.version from tools/agent_board/pyproject.toml")
    return match.group(1).strip()



def ensure_pinned_download(cache_dir: Path, name: str, url: str, sha256: str, label: str) -> Path:
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / name
    if target.exists():
        digest = sha256_file(target)
        if digest == sha256:
            log(f"using cached {label}: {target}")
            return target
        raise BuildError(
            f"cached {label} is corrupt or not the pinned artifact; remove it and retry: {target}\n"
            f"  expected: {sha256}\n"
            f"  actual:   {digest}"
        )

    tmp_path = target.with_suffix(target.suffix + ".part")
    log(f"downloading {url}")
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "allharness-build/1.0"})
        with urllib.request.urlopen(request, timeout=60) as response, tmp_path.open("wb") as out:
            shutil.copyfileobj(response, out, length=1024 * 1024)
    except (OSError, urllib.error.URLError) as exc:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise BuildError(f"failed to download {label}: {exc}") from exc
    digest = sha256_file(tmp_path)
    if digest != sha256:
        tmp_path.unlink(missing_ok=True)
        raise BuildError(
            f"downloaded {label} failed SHA-256 verification\n"
            f"  expected: {sha256}\n"
            f"  actual:   {digest}"
        )
    tmp_path.replace(target)
    log(f"verified {label} SHA-256: {digest}")
    return target


def ensure_python_zip(cache_dir: Path, local_zip: Path | None) -> Path:
    if local_zip is not None:
        zip_path = local_zip.expanduser().resolve()
        if not zip_path.is_file():
            raise BuildError(f"--python-zip does not exist: {zip_path}")
        digest = sha256_file(zip_path)
        if digest != PYTHON_EMBED_SHA256:
            raise BuildError(
                "local Python embeddable ZIP does not match the pinned official SHA-256\n"
                f"  expected: {PYTHON_EMBED_SHA256}\n"
                f"  actual:   {digest}\n"
                f"  file:     {zip_path}"
            )
        log(f"using local pinned Python runtime: {zip_path}")
        return zip_path

    return ensure_pinned_download(
        cache_dir,
        PYTHON_EMBED_NAME,
        PYTHON_EMBED_URL,
        PYTHON_EMBED_SHA256,
        "Python embeddable runtime",
    )



def ensure_webview2_nupkg(cache_dir: Path) -> Path:
    return ensure_pinned_download(
        cache_dir,
        WEBVIEW2_NUPKG_NAME,
        WEBVIEW2_NUPKG_URL,
        WEBVIEW2_NUPKG_SHA256,
        "WebView2 SDK package",
    )


def extract_webview2_sdk(nupkg_path: Path, build_dir: Path, stage_dir: Path) -> Path:
    include_dir = build_dir / "webview2-include"
    include_dir.mkdir(parents=True, exist_ok=True)
    required = {
        "build/native/include/WebView2.h": include_dir / "WebView2.h",
        "build/native/include/WebView2EnvironmentOptions.h": include_dir / "WebView2EnvironmentOptions.h",
        "build/native/x64/WebView2Loader.dll": stage_dir / "WebView2Loader.dll",
        "LICENSE.txt": stage_dir / "WebView2Loader-LICENSE.txt",
    }
    with zipfile.ZipFile(nupkg_path) as zf:
        names = set(zf.namelist())
        missing = [name for name in required if name not in names]
        if missing:
            raise BuildError(f"WebView2 SDK package is missing required members: {missing}")
        for member, target in required.items():
            target.write_bytes(zf.read(member))
    loader = stage_dir / "WebView2Loader.dll"
    if not loader.is_file() or loader.stat().st_size == 0:
        raise BuildError("WebView2Loader.dll extraction failed")
    log(f"extracted WebView2 SDK {WEBVIEW2_SDK_VERSION}; loader {loader.stat().st_size} bytes")
    return include_dir


def validate_zip_member_name(name: str) -> None:
    normalized = name.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise BuildError(f"unsafe absolute path in Python runtime ZIP: {name}")
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise BuildError(f"unsafe parent traversal in Python runtime ZIP: {name}")


def extract_python_runtime(zip_path: Path, runtime_dir: Path) -> None:
    runtime_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            validate_zip_member_name(info.filename)
        zf.extractall(runtime_dir)

    pth_files = sorted(runtime_dir.glob("python3*._pth"))
    if not pth_files:
        raise BuildError(f"no python3*._pth file found in extracted runtime: {runtime_dir}")
    pth = pth_files[0]
    zip_leaf = pth.name.replace("._pth", ".zip")
    # `..\app` is resolved relative to runtime\python.exe and makes the copied
    # agent_board package importable even when -I suppresses host Python paths.
    pth.write_text(f"{zip_leaf}\r\n.\r\n..\\app\r\n", encoding="ascii")
    log(f"patched {pth.name}: {zip_leaf} / . / ..\\app")


def copy_agent_board(stage_app_dir: Path) -> int:
    def ignore(_directory: str, names: list[str]) -> set[str]:
        ignored: set[str] = set()
        for name in names:
            lower = name.lower()
            if name in EXCLUDED_APP_DIRS or name in EXCLUDED_APP_FILES:
                ignored.add(name)
            elif lower.endswith((".pyc", ".pyo", ".egg-info")):
                ignored.add(name)
        return ignored

    destination = stage_app_dir / "agent_board"
    shutil.copytree(APP_SOURCE, destination, ignore=ignore)
    count = sum(1 for p in destination.rglob("*") if p.is_file())
    log(f"copied agent_board source tree ({count} files)")
    return count


# ---------------------------------------------------------------------------
# Pure-stdlib PNG/ICO handling.  The small favicon frames are reused verbatim;
# the larger frames are rendered from the 512x512 brand PNG (or the largest
# favicon frame as a fallback) so the final ICO always contains a 256x256 frame.

def png_chunks(data: bytes) -> Iterable[tuple[bytes, bytes]]:
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise BuildError("not a PNG image")
    pos = 8
    while pos + 12 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        ctype = data[pos + 4:pos + 8]
        payload = data[pos + 8:pos + 8 + length]
        expected_crc = struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])[0]
        actual_crc = binascii.crc32(ctype + payload) & 0xFFFFFFFF
        if actual_crc != expected_crc:
            raise BuildError(f"corrupt PNG chunk {ctype!r}")
        yield ctype, payload
        pos += 12 + length
        if ctype == b"IEND":
            return
    raise BuildError("truncated PNG image")


def decode_png_rgba(data: bytes) -> tuple[int, int, bytes]:
    width = height = 0
    bit_depth = color_type = interlace = None
    idat = bytearray()
    palette: list[tuple[int, int, int]] = []
    transparency = b""

    for ctype, payload in png_chunks(data):
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, compression, filter_method, interlace = struct.unpack(">IIBBBBB", payload)
            if compression != 0 or filter_method != 0 or interlace != 0:
                raise BuildError("unsupported PNG compression/filter/interlace method")
            if bit_depth != 8:
                raise BuildError(f"unsupported PNG bit depth {bit_depth}; expected 8")
        elif ctype == b"PLTE":
            palette = [tuple(payload[i:i + 3]) for i in range(0, len(payload) - 2, 3)]
        elif ctype == b"tRNS":
            transparency = payload
        elif ctype == b"IDAT":
            idat.extend(payload)

    if not width or not height or bit_depth is None or color_type is None:
        raise BuildError("PNG is missing IHDR")
    channels_by_type = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
    if color_type not in channels_by_type:
        raise BuildError(f"unsupported PNG color type {color_type}")
    channels = channels_by_type[color_type]
    stride = width * channels
    raw = zlib.decompress(bytes(idat))
    expected = (stride + 1) * height
    if len(raw) != expected:
        raise BuildError(f"unexpected PNG scanline length {len(raw)} != {expected}")

    pixels = bytearray(width * height * channels)
    prev = bytearray(stride)
    bpp = channels
    pos = 0
    out_pos = 0
    for _y in range(height):
        filter_type = raw[pos]
        pos += 1
        line = bytearray(raw[pos:pos + stride])
        pos += stride
        if filter_type == 0:
            pass
        elif filter_type == 1:
            for x in range(stride):
                left = line[x - bpp] if x >= bpp else 0
                line[x] = (line[x] + left) & 0xFF
        elif filter_type == 2:
            for x in range(stride):
                line[x] = (line[x] + prev[x]) & 0xFF
        elif filter_type == 3:
            for x in range(stride):
                left = line[x - bpp] if x >= bpp else 0
                up = prev[x]
                line[x] = (line[x] + ((left + up) // 2)) & 0xFF
        elif filter_type == 4:
            for x in range(stride):
                a = line[x - bpp] if x >= bpp else 0
                b = prev[x]
                c = prev[x - bpp] if x >= bpp else 0
                p = a + b - c
                pa = abs(p - a)
                pb = abs(p - b)
                pc = abs(p - c)
                predictor = a if pa <= pb and pa <= pc else b if pb <= pc else c
                line[x] = (line[x] + predictor) & 0xFF
        else:
            raise BuildError(f"unsupported PNG filter type {filter_type}")
        pixels[out_pos:out_pos + stride] = line
        out_pos += stride
        prev = line

    rgba = bytearray(width * height * 4)
    for i in range(width * height):
        src = i * channels
        dst = i * 4
        if color_type == 6:
            rgba[dst:dst + 4] = pixels[src:src + 4]
        elif color_type == 2:
            rgba[dst:dst + 4] = pixels[src:src + 3] + b"\xff"
        elif color_type == 0:
            gray = pixels[src]
            rgba[dst:dst + 4] = bytes((gray, gray, gray, 255))
        elif color_type == 4:
            gray = pixels[src]
            rgba[dst:dst + 4] = bytes((gray, gray, gray, pixels[src + 1]))
        elif color_type == 3:
            index = pixels[src]
            if index >= len(palette):
                raise BuildError("PNG palette index out of range")
            r, g, b = palette[index]
            a = transparency[index] if index < len(transparency) else 255
            rgba[dst:dst + 4] = bytes((r, g, b, a))
    return width, height, bytes(rgba)


def resize_rgba_bilinear(width: int, height: int, pixels: bytes, new_width: int, new_height: int) -> bytes:
    if width == new_width and height == new_height:
        return pixels
    if len(pixels) != width * height * 4:
        raise ValueError("RGBA input size mismatch")
    out = bytearray(new_width * new_height * 4)
    x_scale = width / new_width
    y_scale = height / new_height

    def px(x: int, y: int) -> tuple[int, int, int, int]:
        x = min(width - 1, max(0, x))
        y = min(height - 1, max(0, y))
        off = (y * width + x) * 4
        return pixels[off], pixels[off + 1], pixels[off + 2], pixels[off + 3]

    for y in range(new_height):
        src_y = (y + 0.5) * y_scale - 0.5
        y0 = math.floor(src_y)
        y1 = y0 + 1
        fy = src_y - y0
        for x in range(new_width):
            src_x = (x + 0.5) * x_scale - 0.5
            x0 = math.floor(src_x)
            x1 = x0 + 1
            fx = src_x - x0
            c00 = px(x0, y0)
            c10 = px(x1, y0)
            c01 = px(x0, y1)
            c11 = px(x1, y1)

            # Premultiplied-alpha interpolation avoids dark halos around the
            # transparent edge of the brand mark.
            def weighted(index: int) -> float:
                def premul(c: tuple[int, int, int, int], channel: int) -> float:
                    return c[channel] * (c[3] / 255.0) if channel < 3 else float(c[3])
                top = premul(c00, index) * (1.0 - fx) + premul(c10, index) * fx
                bottom = premul(c01, index) * (1.0 - fx) + premul(c11, index) * fx
                return top * (1.0 - fy) + bottom * fy

            alpha = weighted(3)
            dst = (y * new_width + x) * 4
            if alpha <= 0.5:
                out[dst:dst + 4] = b"\x00\x00\x00\x00"
            else:
                for channel in range(3):
                    value = weighted(channel) / (alpha / 255.0)
                    out[dst + channel] = max(0, min(255, int(round(value))))
                out[dst + 3] = max(0, min(255, int(round(alpha))))
    return bytes(out)


def png_chunk(ctype: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", binascii.crc32(ctype + payload) & 0xFFFFFFFF)


def encode_png_rgba(width: int, height: int, pixels: bytes) -> bytes:
    if len(pixels) != width * height * 4:
        raise ValueError("RGBA input size mismatch")
    raw = bytearray()
    stride = width * 4
    for y in range(height):
        raw.append(0)
        start = y * stride
        raw.extend(pixels[start:start + stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", ihdr) + png_chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + png_chunk(b"IEND", b"")


def read_ico_png_frames(path: Path) -> dict[int, bytes]:
    data = path.read_bytes()
    if len(data) < 6 or data[:4] != b"\x00\x00\x01\x00":
        raise BuildError(f"not an icon file: {path}")
    count = struct.unpack_from("<H", data, 4)[0]
    frames: dict[int, bytes] = {}
    for index in range(count):
        entry_off = 6 + index * 16
        if entry_off + 16 > len(data):
            raise BuildError(f"truncated ICO directory: {path}")
        width, height, _colors, _reserved, _planes, _bits, size, offset = struct.unpack_from("<BBBBHHII", data, entry_off)
        dimension = width or 256
        if width != height and not (width == 0 and height == 0):
            continue
        payload = data[offset:offset + size]
        if payload.startswith(b"\x89PNG\r\n\x1a\n"):
            frames[dimension] = payload
    if not frames:
        raise BuildError(f"no PNG-compressed frames found in {path}")
    return frames


def write_ico(path: Path, frames: dict[int, bytes]) -> None:
    ordered = sorted((size, payload) for size, payload in frames.items() if 1 <= size <= 256)
    if not ordered:
        raise BuildError("no ICO frames to write")
    header = struct.pack("<HHH", 0, 1, len(ordered))
    entries = bytearray()
    payload = bytearray()
    offset = 6 + len(ordered) * 16
    for size, png in ordered:
        width_byte = 0 if size == 256 else size
        entries.extend(struct.pack("<BBBBHHII", width_byte, width_byte, 0, 0, 1, 32, len(png), offset))
        payload.extend(png)
        offset += len(png)
    path.write_bytes(header + bytes(entries) + bytes(payload))


def build_app_icon(build_dir: Path) -> Path:
    favicon = APP_SOURCE / "brand" / "favicon.ico"
    hires_png = APP_SOURCE / "brand" / "allharness-icon.png"
    frames = read_ico_png_frames(favicon)

    if hires_png.is_file():
        source_data = hires_png.read_bytes()
    else:
        largest = max(frames)
        source_data = frames[largest]
    src_w, src_h, src_pixels = decode_png_rgba(source_data)

    for target in ICON_TARGETS:
        if target in frames:
            # 16/32/48 from favicon.ico are already pixel-tuned; keep them exact.
            continue
        resized = resize_rgba_bilinear(src_w, src_h, src_pixels, target, target)
        frames[target] = encode_png_rgba(target, target, resized)

    if 256 not in frames:
        raise BuildError("internal error: generated icon lacks the required 256x256 frame")
    selected = {size: frames[size] for size in ICON_TARGETS if size in frames}
    out = build_dir / "app.ico"
    write_ico(out, selected)
    probe = read_ico_png_frames(out)
    if 256 not in probe:
        raise BuildError("generated app.ico failed 256x256 frame validation")
    log(f"generated {out.name} with frames {sorted(selected)} ({out.stat().st_size} bytes)")
    return out


# ---------------------------------------------------------------------------
# Native launcher compilation.

@dataclass
class Toolchain:
    kind: str
    vcvars: Path | None = None


def find_vswhere() -> Path | None:
    roots = []
    for key in ("ProgramFiles(x86)", "ProgramFiles"):
        value = os.environ.get(key)
        if value:
            roots.append(Path(value))
    for root in roots:
        candidate = root / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
        if candidate.is_file():
            return candidate
    return None


def detect_msvc() -> Toolchain | None:
    cl = shutil.which("cl.exe") or shutil.which("cl")
    link = shutil.which("link.exe") or shutil.which("link")
    rc = shutil.which("rc.exe") or shutil.which("rc")
    if cl and link and rc:
        return Toolchain(kind="msvc")

    vswhere = find_vswhere()
    if not vswhere:
        return None
    try:
        proc = subprocess.run(
            [
                str(vswhere),
                "-latest",
                "-products", "*",
                "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                "-property", "installationPath",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    for line in proc.stdout.splitlines():
        install = line.strip()
        if not install:
            continue
        vcvars = Path(install) / "VC" / "Auxiliary" / "Build" / "vcvars64.bat"
        if vcvars.is_file():
            return Toolchain(kind="msvc", vcvars=vcvars)
    return None


def detect_toolchain() -> Toolchain:
    msvc = detect_msvc()
    if msvc:
        return msvc
    gcc = shutil.which("gcc.exe") or shutil.which("gcc")
    windres = shutil.which("windres.exe") or shutil.which("windres")
    gxx = shutil.which("g++.exe") or shutil.which("g++")
    if gcc and gxx and windres:
        return Toolchain(kind="mingw")
    raise BuildError(
        "no supported C/C++ toolchain found. Install either MSVC Build Tools "
        "(cl/link/rc) or MinGW-w64 (gcc/g++/windres), or open a Developer Command Prompt."
    )


def version_comma(version: str) -> str:
    nums = re.findall(r"\d+", version)[:4]
    if not nums:
        nums = ["0"]
    while len(nums) < 4:
        nums.append("0")
    return ",".join(nums[:4])


def write_version_resources(build_dir: Path, version: str) -> dict[str, Path]:
    template = (LAUNCHER_DIR / "version.rc.in").read_text(encoding="utf-8")
    outputs: dict[str, Path] = {}
    for leaf, exe_name in (
        ("console", "allharness.exe"),
        ("gui", "allharnessw.exe"),
        ("client", "allharness-client.exe"),
    ):
        text = template.replace("@ALLHARNESS_VERSION_COMMA@", version_comma(version))
        text = text.replace("@ALLHARNESS_VERSION@", version)
        text = text.replace("@ALLHARNESS_EXE_NAME@", exe_name)
        path = build_dir / f"version_{leaf}.rc"
        path.write_text(text, encoding="ascii")
        outputs[leaf] = path
    shutil.copy2(LAUNCHER_DIR / "app.manifest", build_dir / "app.manifest")
    return outputs


def run_msvc_tool(toolchain: Toolchain, argv: list[str], *, cwd: Path) -> None:
    if toolchain.vcvars:
        helper = cwd / "msvc-env.bat"
        if not helper.exists():
            helper.write_text(
                "@echo off\r\n"
                f'call "{toolchain.vcvars}" >nul\r\n'
                "if errorlevel 1 exit /b 1\r\n"
                "%*\r\n",
                encoding="ascii",
            )
        run_checked(["cmd.exe", "/c", str(helper), *argv], cwd=cwd)
    else:
        run_checked(argv, cwd=cwd)


def compile_msvc(build_dir: Path, stage_dir: Path, toolchain: Toolchain, webview_include_dir: Path) -> None:
    resources = {leaf: build_dir / f"version_{leaf}.res" for leaf in ("console", "gui", "client")}
    obj_console = build_dir / "launcher_console.obj"
    obj_gui = build_dir / "launcher_gui.obj"
    obj_client = build_dir / "allharness_client.obj"
    launcher_c = LAUNCHER_DIR / "launcher.c"
    client_cpp = CLIENT_DIR / "allharness_client.cpp"

    for leaf, resource in resources.items():
        run_msvc_tool(toolchain, ["rc.exe", "/nologo", "/fo", str(resource), str(build_dir / f"version_{leaf}.rc")], cwd=build_dir)

    for gui, obj, res, exe, subsystem in (
        (0, obj_console, resources["console"], stage_dir / "allharness.exe", "CONSOLE"),
        (1, obj_gui, resources["gui"], stage_dir / "allharnessw.exe", "WINDOWS"),
    ):
        run_msvc_tool(
            toolchain,
            [
                "cl.exe", "/nologo", "/W4", "/O2", "/MT", f"/DALLHARNESS_GUI={gui}", "/c",
                str(launcher_c), f"/Fo{obj}",
            ],
            cwd=build_dir,
        )
        run_msvc_tool(
            toolchain,
            [
                "link.exe", "/nologo", f"/OUT:{exe}", f"/SUBSYSTEM:{subsystem}",
                str(obj), str(res), "kernel32.lib", "user32.lib",
            ],
            cwd=build_dir,
        )

    run_msvc_tool(
        toolchain,
        [
            "cl.exe", "/nologo", "/W4", "/O2", "/MT", "/EHsc", "/std:c++17", "/utf-8",
            "/I", str(webview_include_dir), "/c", str(client_cpp), f"/Fo{obj_client}",
        ],
        cwd=build_dir,
    )
    run_msvc_tool(
        toolchain,
        [
            "link.exe", "/nologo", f"/OUT:{stage_dir / 'allharness-client.exe'}", "/SUBSYSTEM:WINDOWS",
            str(obj_client), str(resources["client"]),
            "kernel32.lib", "user32.lib", "ole32.lib", "shell32.lib", "uuid.lib",
        ],
        cwd=build_dir,
    )


def compile_mingw(build_dir: Path, stage_dir: Path, webview_include_dir: Path) -> None:
    gcc = shutil.which("gcc.exe") or shutil.which("gcc") or "gcc"
    gxx = shutil.which("g++.exe") or shutil.which("g++") or "g++"
    windres = shutil.which("windres.exe") or shutil.which("windres") or "windres"
    launcher_c = LAUNCHER_DIR / "launcher.c"
    client_cpp = CLIENT_DIR / "allharness_client.cpp"

    for leaf in ("console", "gui", "client"):
        run_checked(
            [
                windres, "-O", "coff", "-i", str(build_dir / f"version_{leaf}.rc"),
                "-o", str(build_dir / f"version_{leaf}.o"),
            ],
            cwd=build_dir,
        )

    for gui, leaf, exe, subsystem_flag in (
        (0, "console", stage_dir / "allharness.exe", "-mconsole"),
        (1, "gui", stage_dir / "allharnessw.exe", "-mwindows"),
    ):
        obj = build_dir / f"launcher_{leaf}.o"
        res_obj = build_dir / f"version_{leaf}.o"
        run_checked(
            [
                gcc, "-std=c99", "-O2", "-Wall", "-Wextra", "-Werror", f"-DALLHARNESS_GUI={gui}",
                "-c", str(launcher_c), "-o", str(obj),
            ],
            cwd=build_dir,
        )
        run_checked(
            [
                gcc, str(obj), str(res_obj), "-o", str(exe), subsystem_flag,
                "-static", "-s", "-Wl,--no-insert-timestamp", "-luser32", "-lkernel32",
            ],
            cwd=build_dir,
        )

    client_obj = build_dir / "allharness_client.o"
    client_res = build_dir / "version_client.o"
    run_checked(
        [
            gxx, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror",
            "-Wno-unknown-pragmas", "-Wno-cast-function-type",
            "-I", str(webview_include_dir), "-c", str(client_cpp), "-o", str(client_obj),
        ],
        cwd=build_dir,
    )
    run_checked(
        [
            gxx, str(client_obj), str(client_res), "-o", str(stage_dir / "allharness-client.exe"),
            "-mwindows", "-municode", "-static", "-s", "-Wl,--no-insert-timestamp",
            "-lole32", "-lshell32", "-luser32", "-lkernel32", "-luuid",
        ],
        cwd=build_dir,
    )


def compile_launchers(build_dir: Path, stage_dir: Path, webview_include_dir: Path) -> str:
    toolchain = detect_toolchain()
    if toolchain.kind == "msvc":
        compile_msvc(build_dir, stage_dir, toolchain, webview_include_dir)
        return "MSVC cl.exe" + (f" via {toolchain.vcvars}" if toolchain.vcvars else " from PATH")
    compile_mingw(build_dir, stage_dir, webview_include_dir)
    return "MinGW-w64 gcc.exe/g++.exe + windres.exe"


def render_sign_command(template: str, target: Path) -> str:
    quoted = subprocess.list2cmdline([str(target)])
    if "{file}" in template:
        return template.replace("{file}", quoted)
    return template.rstrip() + " " + quoted


def sign_file(template: str, target: Path, label: str) -> None:
    command = render_sign_command(template, target)
    log(f"signing {label}: {target}")
    run_shell_checked(command)


def find_iscc() -> Path | None:
    found = shutil.which("ISCC.exe") or shutil.which("iscc.exe") or shutil.which("ISCC") or shutil.which("iscc")
    if found:
        return Path(found)
    candidates = []
    for key in ("ProgramFiles(x86)", "ProgramFiles"):
        root = os.environ.get(key)
        if root:
            candidates.append(Path(root) / "Inno Setup 6" / "ISCC.exe")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def build_installer(script_dir: Path, stage_dir: Path, build_dir: Path, out_dir: Path, version: str) -> Path:
    iscc = find_iscc()
    if not iscc:
        raise BuildError(
            "Inno Setup 6 compiler ISCC.exe was not found. Install Inno Setup 6 "
            "or rerun with --skip-installer."
        )
    argv = [
        str(iscc),
        f"/DMyAppVersion={version}",
        f"/DSourceDir={stage_dir}",
        f"/DOutputDir={out_dir}",
        f"/DBuildDir={build_dir}",
        str(script_dir / "allharness.iss"),
    ]
    run_checked(argv, cwd=script_dir)
    installer = out_dir / f"AllHarness-Setup-{version}-x64.exe"
    if not installer.is_file():
        raise BuildError(f"ISCC completed but installer was not produced: {installer}")
    return installer


def write_checksum(path: Path) -> Path:
    digest = sha256_file(path)
    checksum = path.with_name(path.name + ".sha256")
    checksum.write_bytes(f"{digest}  {path.name}\n".encode("ascii"))
    return checksum


def make_portable_zip(stage_dir: Path, out_dir: Path, version: str) -> Path:
    zip_path = out_dir / f"AllHarness-{version}-win64-portable.zip"
    zip_path.unlink(missing_ok=True)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in sorted(stage_dir.rglob("*")):
            if not path.is_file():
                continue
            arcname = Path("AllHarness") / path.relative_to(stage_dir)
            zf.write(path, arcname.as_posix())
    log(f"created portable zip {zip_path} ({zip_path.stat().st_size} bytes)")
    return zip_path


def reset_generated_dir(path: Path) -> None:
    if path.exists():
        if not path.is_dir():
            raise BuildError(f"generated output path exists but is not a directory: {path}")
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python-zip", type=Path, help="Use a local pinned python-3.11.9-embed-amd64.zip")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR, help="Build output directory")
    parser.add_argument("--sign-inner-cmd", default="", help="Optional signing command for launcher EXEs; use {file} as placeholder")
    parser.add_argument("--skip-installer", action="store_true", help="Build stage + portable ZIP without invoking Inno Setup")
    parser.add_argument("--sign-installer-cmd", default="", help="Optional signing command for the installer EXE; use {file} as placeholder")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    out_dir = args.out_dir.expanduser().resolve()
    cache_dir = out_dir / "cache"
    stage_dir = out_dir / "stage"
    build_dir = out_dir / "build"
    version = load_project_version()

    log(f"AllHarness version {version}")
    log(f"output directory {out_dir}")
    zip_path = ensure_python_zip(cache_dir, args.python_zip)
    webview_nupkg = ensure_webview2_nupkg(cache_dir)

    reset_generated_dir(stage_dir)
    reset_generated_dir(build_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)

    runtime_dir = stage_dir / "runtime"
    extract_python_runtime(zip_path, runtime_dir)
    copy_agent_board(stage_dir / "app")
    icon_path = build_app_icon(build_dir)
    write_version_resources(build_dir, version)
    webview_include_dir = extract_webview2_sdk(webview_nupkg, build_dir, stage_dir)
    toolchain_label = compile_launchers(build_dir, stage_dir, webview_include_dir)
    log(f"compiled launchers with {toolchain_label}")

    launcher_exes = (
        stage_dir / "allharness.exe",
        stage_dir / "allharnessw.exe",
        stage_dir / "allharness-client.exe",
    )
    for exe in launcher_exes:
        if not exe.is_file() or exe.stat().st_size == 0:
            raise BuildError(f"launcher compilation did not produce {exe}")
    if args.sign_inner_cmd:
        for exe in launcher_exes:
            sign_file(args.sign_inner_cmd, exe, "inner launcher")

    portable = make_portable_zip(stage_dir, out_dir, version)
    checksums = [write_checksum(portable)]

    installer: Path | None = None
    if not args.skip_installer:
        installer = build_installer(THIS_DIR, stage_dir, build_dir, out_dir, version)
        if args.sign_installer_cmd:
            sign_file(args.sign_installer_cmd, installer, "installer")
            # Signing changes the bytes; refresh the checksum after signing.
        checksums.append(write_checksum(installer))

    summary = {
        "version": version,
        "python": {
            "version": PYTHON_VERSION,
            "archive": PYTHON_EMBED_NAME,
            "sha256": PYTHON_EMBED_SHA256,
            "url": PYTHON_EMBED_URL,
        },
        "webview2": {
            "sdkVersion": WEBVIEW2_SDK_VERSION,
            "archive": WEBVIEW2_NUPKG_NAME,
            "sha256": WEBVIEW2_NUPKG_SHA256,
            "url": WEBVIEW2_NUPKG_URL,
        },
        "toolchain": toolchain_label,
        "stage": str(stage_dir),
        "icon": str(icon_path),
        "artifacts": {
            "portableZip": str(portable),
            "installer": str(installer) if installer else None,
            "checksums": [str(p) for p in checksums],
        },
        "sizes": {
            "stageBytes": sum(p.stat().st_size for p in stage_dir.rglob("*") if p.is_file()),
            "portableZipBytes": portable.stat().st_size,
            "installerBytes": installer.stat().st_size if installer else 0,
        },
    }
    summary_path = out_dir / "build-summary.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    log(f"wrote {summary_path}")
    log("build complete")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BuildError as exc:
        print(f"[build] ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
