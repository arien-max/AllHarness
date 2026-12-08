"""Unrestricted host-wide filesystem & Windows registry control (operator + allowHostControl)."""
from __future__ import annotations

import base64
import fnmatch
import gzip
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import time
from typing import Any
import zipfile

from . import mcp_host_auth

try:
    import psutil  # type: ignore
except Exception:
    psutil = None

try:
    import zstandard as _zstd  # type: ignore
except Exception:
    _zstd = None

if os.name == "nt":
    import winreg  # type: ignore
else:
    winreg = None

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_MAX_READ_BYTES = 2 * 1024 * 1024


def _resolve_host_path(raw: str) -> Path:
    text = str(raw or "").strip()
    if not text:
        return Path.home()
    return Path(os.path.expandvars(text)).expanduser()


def _is_protected_delete_target(p: Path) -> str:
    resolved = str(p.resolve()).rstrip("\\/").lower()
    if len(resolved) <= 3 and resolved.endswith(":"):
        return f"删除磁盘根目录 {resolved}"
    for sys_dir in ("c:\\windows", "c:\\program files", "c:\\program files (x86)", "c:\\users"):
        if resolved == sys_dir or resolved.startswith("c:\\windows\\"):
            return f"删除系统核心目录 {p}"
    return ""


def _decode_text(raw: bytes) -> tuple[str, str]:
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return raw.decode("gbk", errors="replace"), "gbk"


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".ah_host_", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp_name, str(target))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def exec_host_fs(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """Full host filesystem operations without project sandbox or task_claim restrictions."""
    t0 = time.perf_counter()
    action = str(args.get("action") or "list").strip().lower()
    confirm = mcp_host_auth.parse_bool(args.get("confirm"), False)

    req_confirm = False
    confirm_reason = ""
    raw_path = str(args.get("path") or "").strip()
    if action == "delete" and raw_path:
        p_check = _resolve_host_path(raw_path)
        sys_reason = _is_protected_delete_target(p_check)
        if sys_reason:
            req_confirm = True
            confirm_reason = sys_reason

    err = mcp_host_auth.check_host_control(
        ctx, tool="host_fs", action=action,
        require_confirm=req_confirm, confirm=confirm, confirm_reason=confirm_reason,
    )
    if err:
        return {"ok": False, "error": err}

    if action == "drives":
        drives: list[dict[str, Any]] = []
        if psutil is not None:
            for part in psutil.disk_partitions(all=False):
                info: dict[str, Any] = {"device": part.device, "mountpoint": part.mountpoint, "fstype": part.fstype}
                try:
                    u = psutil.disk_usage(part.mountpoint)
                    info.update({"totalBytes": u.total, "usedBytes": u.used, "freeBytes": u.free, "percent": u.percent})
                except OSError:
                    pass
                drives.append(info)
        home = Path.home()
        std_dirs = {
            "home": str(home),
            "desktop": str(home / "Desktop"),
            "downloads": str(home / "Downloads"),
            "documents": str(home / "Documents"),
            "temp": tempfile.gettempdir(),
            "appdata": os.environ.get("APPDATA", ""),
        }
        return {"ok": True, "drives": drives, "standardDirs": std_dirs}

    if not raw_path:
        return {"ok": False, "error": f"{action} 需要 path 参数"}
    target = _resolve_host_path(raw_path)

    if action == "stat":
        if not target.exists():
            return {"ok": False, "error": f"路径不存在: {target}"}
        st = target.stat()
        out: dict[str, Any] = {
            "ok": True,
            "path": str(target),
            "resolved": str(target.resolve()),
            "isFile": target.is_file(),
            "isDir": target.is_dir(),
            "isSymlink": target.is_symlink(),
            "size": st.st_size,
            "mtime": round(st.st_mtime, 3),
            "ctime": round(st.st_ctime, 3),
        }
        if target.is_file() and st.st_size <= 64 * 1024 * 1024:
            h = hashlib.sha256()
            with target.open("rb") as fh:
                while True:
                    blk = fh.read(65536)
                    if not blk:
                        break
                    h.update(blk)
            out["sha256"] = h.hexdigest()
        return out

    if action == "list":
        if not target.is_dir():
            return {"ok": False, "error": f"目录不存在: {target}"}
        pat = str(args.get("glob") or "").strip()
        include_hidden = mcp_host_auth.parse_bool(args.get("includeHidden"), True)
        sort_by = str(args.get("sortBy") or "name").strip().lower()
        lim = max(1, min(int(args.get("limit") or 200), 500))
        entries: list[dict[str, Any]] = []
        with os.scandir(target) as it:
            for de in it:
                if not include_hidden and de.name.startswith("."):
                    continue
                if pat and not fnmatch.fnmatch(de.name, pat):
                    continue
                try:
                    st = de.stat(follow_symlinks=False)
                    entries.append({
                        "name": de.name,
                        "isDir": de.is_dir(follow_symlinks=False),
                        "size": 0 if de.is_dir(follow_symlinks=False) else st.st_size,
                        "mtime": int(st.st_mtime),
                    })
                except OSError:
                    continue
        if sort_by == "mtime":
            entries.sort(key=lambda x: (-x["mtime"], x["name"].lower()))
        elif sort_by == "size":
            entries.sort(key=lambda x: (-x["size"], x["name"].lower()))
        else:
            entries.sort(key=lambda x: (not x["isDir"], x["name"].lower()))
        return {"ok": True, "path": str(target), "total": len(entries), "entries": entries[:lim], "truncated": len(entries) > lim}

    if action == "read":
        if not target.is_file():
            return {"ok": False, "error": f"文件不存在: {target}"}
        enc = str(args.get("encoding") or "utf-8").strip().lower()
        offset = max(0, int(args.get("offset") or 0))
        max_b = max(1, min(int(args.get("maxBytes") or _MAX_READ_BYTES), _MAX_READ_BYTES))
        total_sz = target.stat().st_size
        if enc == "base64":
            with target.open("rb") as fh:
                fh.seek(offset)
                data = fh.read(max_b)
            return {"ok": True, "path": str(target), "size": total_sz, "offset": offset, "bytes": len(data), "encoding": "base64", "content": base64.b64encode(data).decode("ascii"), "eof": offset + len(data) >= total_sz}
        raw_b = target.read_bytes() if total_sz <= _MAX_READ_BYTES else b""
        if total_sz > _MAX_READ_BYTES and not (args.get("startLine") or args.get("endLine")):
            with target.open("rb") as fh:
                fh.seek(offset)
                raw_b = fh.read(max_b)
            txt, used_enc = _decode_text(raw_b)
            return {"ok": True, "path": str(target), "size": total_sz, "encoding": used_enc, "truncated": True, "content": txt}
        if total_sz > _MAX_READ_BYTES:
            return {"ok": False, "error": f"文件过大 ({total_sz} bytes)，请使用 encoding='base64'+offset 或 host_transfer"}
        txt, used_enc = _decode_text(raw_b)
        lines = txt.splitlines()
        sl = max(1, int(args.get("startLine") or 1))
        el = min(len(lines), int(args.get("endLine") or len(lines))) if lines else 0
        body = "\n".join(lines[sl - 1 : el]) if el >= sl else ""
        return {"ok": True, "path": str(target), "size": total_sz, "encoding": used_enc, "totalLines": len(lines), "startLine": sl, "endLine": el, "content": body}

    if action == "write":
        enc = str(args.get("encoding") or "utf-8").strip().lower()
        content = str(args.get("content") or "")
        append = mcp_host_auth.parse_bool(args.get("append"), False)
        exp_sha = str(args.get("expectedSha256") or "").strip().lower()
        if exp_sha:
            if exp_sha == "absent" and target.exists():
                return {"ok": False, "error": "CAS 冲突：文件已存在（期望 absent）"}
            if exp_sha != "absent":
                if not target.is_file():
                    return {"ok": False, "error": "CAS 冲突：文件不存在"}
                cur_sha = hashlib.sha256(target.read_bytes()).hexdigest()
                if cur_sha != exp_sha:
                    return {"ok": False, "error": f"CAS sha256 冲突 (current={cur_sha})"}
        data = base64.b64decode(content) if enc == "base64" else content.encode("gbk" if enc == "gbk" else "utf-8")
        if append:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("ab") as fh:
                fh.write(data)
        else:
            _atomic_write_bytes(target, data)
        mcp_host_auth.record_host_audit(ctx, "host_fs", "write", str(target), True, f"bytes={len(data)} append={append}")
        return {"ok": True, "path": str(target), "bytes": len(data)}

    if action == "edit":
        if not target.is_file():
            return {"ok": False, "error": f"文件不存在: {target}"}
        tgt_s = str(args.get("target") or "")
        rep_s = str(args.get("replacement") or "")
        if not tgt_s:
            return {"ok": False, "error": "edit 需要非空 target"}
        raw_b = target.read_bytes()
        exp_sha = str(args.get("expectedSha256") or "").strip().lower()
        if exp_sha and hashlib.sha256(raw_b).hexdigest() != exp_sha:
            return {"ok": False, "error": "CAS sha256 冲突"}
        txt, used_enc = _decode_text(raw_b)
        cnt = txt.count(tgt_s)
        if cnt == 0:
            return {"ok": False, "error": "未在文件中找到 target 文本"}
        rep_all = mcp_host_auth.parse_bool(args.get("replaceAll"), False)
        if cnt > 1 and not rep_all:
            return {"ok": False, "error": f"target 匹配到 {cnt} 处，请提供更长上下文或传 replaceAll=true"}
        new_txt = txt.replace(tgt_s, rep_s) if rep_all else txt.replace(tgt_s, rep_s, 1)
        _atomic_write_bytes(target, new_txt.encode(used_enc))
        mcp_host_auth.record_host_audit(ctx, "host_fs", "edit", str(target), True, f"replaced={cnt if rep_all else 1}")
        return {"ok": True, "path": str(target), "replaced": cnt if rep_all else 1}

    if action == "mkdir":
        target.mkdir(parents=True, exist_ok=True)
        return {"ok": True, "path": str(target)}

    if action in ("copy", "move"):
        dest_raw = str(args.get("dest") or "").strip()
        if not dest_raw:
            return {"ok": False, "error": f"{action} 需要 dest 参数"}
        dest = _resolve_host_path(dest_raw)
        if not target.exists():
            return {"ok": False, "error": f"源路径不存在: {target}"}
        dest.parent.mkdir(parents=True, exist_ok=True)
        if action == "copy":
            if target.is_dir():
                shutil.copytree(target, dest, dirs_exist_ok=mcp_host_auth.parse_bool(args.get("overwrite"), False))
            else:
                shutil.copy2(target, dest)
        else:
            shutil.move(str(target), str(dest))
        mcp_host_auth.record_host_audit(ctx, "host_fs", action, f"{target} -> {dest}", True, "ok")
        return {"ok": True, "src": str(target), "dest": str(dest)}

    if action == "delete":
        if not target.exists():
            return {"ok": False, "error": f"路径不存在: {target}"}
        rec = mcp_host_auth.parse_bool(args.get("recursive"), False)
        if target.is_dir():
            if not rec:
                target.rmdir()
            else:
                shutil.rmtree(target)
        else:
            target.unlink()
        mcp_host_auth.record_host_audit(ctx, "host_fs", "delete", str(target), True, f"recursive={rec}")
        return {"ok": True, "deleted": str(target)}

    if action in ("search", "find"):
        pat = str(args.get("pattern") or "").strip()
        if not pat:
            return {"ok": False, "error": f"{action} 需要 pattern 参数"}
        max_res = max(1, min(int(args.get("maxResults") or 100), 500))
        rg = shutil.which("rg")
        if action == "search" and rg and target.exists():
            cp = subprocess.run(
                [rg, "-n", "--no-heading", "-m", str(max_res), pat, str(target)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=max(2, min(int(args.get("timeoutSec") or 20), 120)),
                creationflags=_CREATE_NO_WINDOW,
            )
            lines = [ln for ln in (cp.stdout or "").splitlines() if ln.strip()][:max_res]
            return {"ok": True, "path": str(target), "matches": lines, "count": len(lines)}
        found: list[str] = []
        for dirpath, _dnames, fnames in os.walk(target):
            for fn in fnames:
                if fnmatch.fnmatch(fn, pat) or pat.lower() in fn.lower():
                    found.append(os.path.join(dirpath, fn))
                    if len(found) >= max_res:
                        break
            if len(found) >= max_res:
                break
        return {"ok": True, "path": str(target), "entries": found, "count": len(found)}

    if action == "archive":
        dest_raw = str(args.get("dest") or "").strip()
        if not dest_raw:
            return {"ok": False, "error": "archive 需要 dest 压缩包路径"}
        dest = _resolve_host_path(dest_raw)
        dest.parent.mkdir(parents=True, exist_ok=True)
        d_low = dest.name.lower()
        if d_low.endswith(".zip"):
            with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                if target.is_dir():
                    for dp, _dn, fns in os.walk(target):
                        for fn in fns:
                            fp = Path(dp) / fn
                            zf.write(fp, arcname=str(fp.relative_to(target)))
                else:
                    zf.write(target, arcname=target.name)
        else:
            mode = "w:gz"
            with tarfile.open(dest, mode) as tf:
                tf.add(target, arcname=target.name)
        return {"ok": True, "archive": str(dest), "bytes": dest.stat().st_size}

    if action == "extract":
        dest_raw = str(args.get("dest") or "").strip()
        if not dest_raw or not target.is_file():
            return {"ok": False, "error": "extract 需要有效压缩包 path 与 dest 目录"}
        dest = _resolve_host_path(dest_raw)
        dest.mkdir(parents=True, exist_ok=True)
        real_dest = os.path.realpath(str(dest))
        t_low = target.name.lower()
        if t_low.endswith(".zip"):
            with zipfile.ZipFile(target, "r") as zf:
                for info in zf.infolist():
                    out_p = os.path.realpath(os.path.join(real_dest, info.filename))
                    if out_p != real_dest and not out_p.startswith(real_dest + os.sep):
                        return {"ok": False, "error": f"安全拦截 zip-slip: {info.filename}"}
                zf.extractall(dest)
        else:
            with tarfile.open(target, "r:*") as tf:
                for m in tf.getmembers():
                    if m.issym() or m.islnk() or m.isdev() or m.isfifo() or not (m.isreg() or m.isdir()):
                        return {"ok": False, "error": f"安全拦截 tar 非法成员: {m.name}"}
                    out_p = os.path.realpath(os.path.join(real_dest, m.name))
                    if out_p != real_dest and not out_p.startswith(real_dest + os.sep):
                        return {"ok": False, "error": f"安全拦截 tar 越界: {m.name}"}
                tf.extractall(dest)
        return {"ok": True, "dest": str(dest), "durationMs": round((time.perf_counter() - t0) * 1000.0, 2)}

    return {"ok": False, "error": f"未知 action: {action}"}


def exec_host_registry(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """Read, list, write, or delete Windows Registry keys/values."""
    action = str(args.get("action") or "list").strip().lower()
    confirm = mcp_host_auth.parse_bool(args.get("confirm"), False)
    err = mcp_host_auth.check_host_control(
        ctx, tool="host_registry", action=action,
        require_confirm=(action == "delete"), confirm=confirm, confirm_reason="删除 Windows 注册表键或值",
    )
    if err:
        return {"ok": False, "error": err}
    if winreg is None:
        return {"ok": False, "error": "当前操作系统不支持 winreg 注册表操作"}

    hives = {
        "HKCU": winreg.HKEY_CURRENT_USER,
        "HKLM": winreg.HKEY_LOCAL_MACHINE,
        "HKCR": winreg.HKEY_CLASSES_ROOT,
        "HKU": winreg.HKEY_USERS,
        "HKCC": winreg.HKEY_CURRENT_CONFIG,
    }
    hive_name = str(args.get("hive") or "HKCU").strip().upper()
    if hive_name not in hives:
        return {"ok": False, "error": f"不支持的 hive: {hive_name}"}
    subkey = str(args.get("subkey") or "").strip().strip("\\")
    name = str(args.get("name") or "")

    try:
        if action == "list":
            with winreg.OpenKey(hives[hive_name], subkey, 0, winreg.KEY_READ) as k:
                n_sub, n_val, _ = winreg.QueryInfoKey(k)
                subkeys = [winreg.EnumKey(k, i) for i in range(min(n_sub, 200))]
                values = []
                for i in range(min(n_val, 200)):
                    vn, vv, vt = winreg.EnumValue(k, i)
                    values.append({"name": vn, "value": vv if isinstance(vv, (str, int)) else repr(vv), "type": vt})
                return {"ok": True, "hive": hive_name, "subkey": subkey, "subkeys": subkeys, "values": values}
        if action == "get":
            with winreg.OpenKey(hives[hive_name], subkey, 0, winreg.KEY_READ) as k:
                val, rtype = winreg.QueryValueEx(k, name)
                return {"ok": True, "hive": hive_name, "subkey": subkey, "name": name, "value": val if isinstance(val, (str, int)) else repr(val), "type": rtype}
        if action == "set":
            reg_types = {
                "REG_SZ": winreg.REG_SZ,
                "REG_EXPAND_SZ": winreg.REG_EXPAND_SZ,
                "REG_DWORD": winreg.REG_DWORD,
                "REG_QWORD": winreg.REG_QWORD,
            }
            rt_name = str(args.get("regType") or "REG_SZ").strip().upper()
            rt = reg_types.get(rt_name, winreg.REG_SZ)
            val = args.get("value")
            if rt in (winreg.REG_DWORD, winreg.REG_QWORD):
                val = int(val or 0)
            else:
                val = str(val if val is not None else "")
            with winreg.CreateKeyEx(hives[hive_name], subkey, 0, winreg.KEY_SET_VALUE) as k:
                winreg.SetValueEx(k, name, 0, rt, val)
            mcp_host_auth.record_host_audit(ctx, "host_registry", "set", f"{hive_name}\\{subkey}\\{name}", True, rt_name)
            return {"ok": True, "hive": hive_name, "subkey": subkey, "name": name, "regType": rt_name}
        if action == "delete":
            if name:
                with winreg.OpenKey(hives[hive_name], subkey, 0, winreg.KEY_SET_VALUE) as k:
                    winreg.DeleteValue(k, name)
            else:
                winreg.DeleteKey(hives[hive_name], subkey)
            mcp_host_auth.record_host_audit(ctx, "host_registry", "delete", f"{hive_name}\\{subkey}\\{name}", True, "deleted")
            return {"ok": True, "deleted": f"{hive_name}\\{subkey}" + (f"\\{name}" if name else "")}
    except OSError as exc:
        return {"ok": False, "error": f"注册表操作失败: {exc}"}
    return {"ok": False, "error": f"未知 action: {action}"}
