"""Reproducible 2x Retina live product screenshot generator for AllHarness.

Spins up an isolated ephemeral AllHarness runtime on 127.0.0.1:0 with a seeded
multi-agent workspace (exclusive file lock, FIFO queued contender, HMAC-SHA256
gateway_verified receipts, 3-agent Collaboration Room transcript, and MCP
Control Center registry), then captures real Dark & Light 2x Retina WebP
screenshots via Playwright + Pillow.

Usage:
    python packaging/showcase/capture_showcase.py
"""
from __future__ import annotations

from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import urllib.error
import urllib.request

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
PARENT_ROOT = PACKAGE_ROOT.parent
if (PACKAGE_ROOT / "agent_board").is_dir():
    if str(PACKAGE_ROOT) not in sys.path:
        sys.path.insert(0, str(PACKAGE_ROOT))
elif str(PARENT_ROOT) not in sys.path:
    sys.path.insert(0, str(PARENT_ROOT))

from agent_board import api as board_api  # noqa: E402
from agent_board import collaboration, collaboration_tools, server  # noqa: E402
from agent_board.collaboration_avatars import normalize_avatar  # noqa: E402

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(repo),
        check=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        creationflags=_CREATE_NO_WINDOW,
    )


def _api(gateway: str, token: str, method: str, path: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"X-Maintenance-Key": token, "Accept": "application/json"}
    if raw is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(gateway + path, data=raw, headers=headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=15.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        return exc.code, json.loads(body or "{}")


def _seed_workspace_repo(workspace: Path) -> None:
    (workspace / "src" / "auth").mkdir(parents=True, exist_ok=True)
    (workspace / "src" / "mcp").mkdir(parents=True, exist_ok=True)
    (workspace / "src" / "storage").mkdir(parents=True, exist_ok=True)
    (workspace / "tests").mkdir(parents=True, exist_ok=True)

    (workspace / "src" / "auth" / "pkce.py").write_text(
        '"""OAuth 2.1 PKCE refresh token rotation and replay fencing."""\n'
        "import hashlib\nimport secrets\n\n"
        "def verify_pkce_challenge(verifier: str, challenge: str) -> bool:\n"
        "    digest = hashlib.sha256(verifier.encode('ascii')).hexdigest()\n"
        "    return secrets.compare_digest(digest, challenge)\n",
        encoding="utf-8",
    )
    (workspace / "src" / "mcp" / "firewall.py").write_text(
        '"""Default-deny MCP SSRF and command-injection egress firewall."""\n'
        "BLOCKED_HOSTS = frozenset({'169.254.169.254', 'metadata.google.internal'})\n\n"
        "def allow_upstream_host(host: str) -> bool:\n"
        "    return host.strip().lower() not in BLOCKED_HOSTS\n",
        encoding="utf-8",
    )
    (workspace / "src" / "storage" / "wal_ledger.py").write_text(
        '"""Append-only HMAC-SHA256 verification ledger over SQLite WAL."""\n'
        "SCHEMA_VERSION = 4\n",
        encoding="utf-8",
    )
    (workspace / "tests" / "test_pkce.py").write_text(
        "import hashlib\nimport unittest\nfrom src.auth.pkce import verify_pkce_challenge\n\n"
        "class PkceTests(unittest.TestCase):\n"
        "    def test_verify_challenge(self):\n"
        "        v = 'verifier-token-123'\n"
        "        c = hashlib.sha256(v.encode('ascii')).hexdigest()\n"
        "        self.assertTrue(verify_pkce_challenge(v, c))\n\n"
        "if __name__ == '__main__':\n"
        "    unittest.main()\n",
        encoding="utf-8",
    )
    _git(workspace, "init")
    _git(workspace, "config", "user.email", "showcase@allharness.dev")
    _git(workspace, "config", "user.name", "AllHarness Showcase")
    _git(workspace, "add", ".")
    _git(workspace, "commit", "-m", "feat: initialize oauth2 pkce and mcp firewall workspace")


def _seed_gateway_state(board, gateway_url: str, token: str) -> None:
    # 1. Task #1: Claude Code holds exclusive lock + gateway_verified proof + independent_review stage
    st, acq1 = _api(gateway_url, token, "POST", "/_board/api/v1/acquire", {
        "agent": "claude-code",
        "title": "Harden OAuth 2.1 PKCE refresh token rotation & replay fencing",
        "scope": ["src/auth/pkce.py", "tests/test_pkce.py"],
        "harness": "claude-code",
        "priority": 9,
    })
    assert st == 200 and acq1.get("decision") == "granted", acq1
    tid1 = int(acq1["task"]["id"])

    _api(gateway_url, token, "POST", "/_board/api/v1/verify", {
        "id": tid1,
        "agent": "claude-code",
        "mode": "gateway",
        "command": [sys.executable, "-m", "unittest", "tests/test_pkce.py"],
    })
    _api(gateway_url, token, "POST", "/_board/api/v1/handoff", {
        "id": tid1,
        "agent": "claude-code",
        "to": "codex-reviewer",
        "stage": "independent_review",
        "note": "PKCE rotation tests gateway_verified green; ready for cross-model security review.",
    })

    # 2. Task #2: OpenCode contends for src/auth/pkce.py -> safely FIFO queued
    st, acq2 = _api(gateway_url, token, "POST", "/_board/api/v1/acquire", {
        "agent": "opencode",
        "title": "Instrument PKCE token refresh OpenTelemetry latency spans",
        "scope": ["src/auth/pkce.py"],
        "harness": "opencode",
        "priority": 6,
    })
    assert st == 200 and acq2.get("decision") == "queued", acq2

    # 3. Task #3: Codex active on disjoint MCP firewall scope + gateway_verified proof
    st, clm3 = _api(gateway_url, token, "POST", "/_board/api/v1/claim", {
        "agent": "codex-auditor",
        "title": "Enforce default-deny MCP SSRF & command-injection egress firewall",
        "scope": ["src/mcp/firewall.py"],
        "harness": "codex",
        "priority": 8,
    })
    assert st == 200, clm3
    tid3 = int(clm3["task"]["id"])
    _api(gateway_url, token, "POST", "/_board/api/v1/verify", {
        "id": tid3,
        "agent": "codex-auditor",
        "mode": "gateway",
        "command": [sys.executable, "-c", "from src.mcp.firewall import allow_upstream_host; assert not allow_upstream_host('169.254.169.254')"],
    })

    # 4. Task #4: Gemini CLI active on SQLite WAL 4D Context Packer
    st, clm4 = _api(gateway_url, token, "POST", "/_board/api/v1/claim", {
        "agent": "gemini-cli",
        "title": "Tune 4D FTS5 context pack ranker (<=1.8k tokens across Linux/Win11/macOS)",
        "scope": ["src/storage/wal_ledger.py"],
        "harness": "gemini-cli",
        "priority": 7,
    })
    assert st == 200, clm4
    tid4 = int(clm4["task"]["id"])
    _api(gateway_url, token, "POST", "/_board/api/v1/heartbeat", {
        "id": tid4,
        "agent": "gemini-cli",
        "phase": "testing",
        "progress": 88,
        "activity": "Benchmarking FTS5 BM25 + AST entrypoint ranker (P95 3.1ms)",
        "files": ["src/storage/wal_ledger.py"],
    })

    # 5. Seed Collaboration Room with 3 cross-vendor AI experts and realistic relay messages
    svc = collaboration.manager(board)
    now = time.time()
    experts_spec = [
        {
            "id": "exp-claude-lead",
            "name": "Claude Code Architect",
            "role": "lead",
            "backend": "harness",
            "harness": "claude-code",
            "model": "claude-sonnet-4-6",
            "capabilities": ["Architecture", "Lock Arbitration", "OAuth 2.1 PKCE"],
            "prompt": "Lead architect coordinating zero-collision scope locks and verified handoffs.",
        },
        {
            "id": "exp-gemini-worker",
            "name": "Gemini Systems Engineer",
            "role": "worker",
            "backend": "harness",
            "harness": "gemini-cli",
            "model": "gemini-3.1-pro",
            "capabilities": ["SQLite WAL", "Cross-Platform", "4D Context Pack"],
            "prompt": "Systems engineer verifying Linux, Windows 11, and macOS parity.",
        },
        {
            "id": "exp-codex-auditor",
            "name": "Codex Security Reviewer",
            "role": "reviewer",
            "backend": "harness",
            "harness": "codex",
            "model": "gpt-5.4",
            "capabilities": ["Independent Review", "HMAC Evidence", "MCP Firewall"],
            "prompt": "Independent security reviewer enforcing gateway_verified proofs.",
        },
    ]
    for idx, spec in enumerate(experts_spec):
        avatar = normalize_avatar(None, {
            "name": spec["name"],
            "role": spec["role"],
            "backend": spec["backend"],
            "harness": spec["harness"],
            "capabilities": spec["capabilities"],
            "prompt": spec["prompt"],
            "attributes": {},
        })
        svc.store.save("expert", {
            **spec,
            "providerId": "",
            "permissionMode": "read-write",
            "resolvedPermission": "read-write",
            "attributes": {},
            "avatar": avatar,
            "maxOutputTokens": 16384,
            "maxTotalTokens": 262144,
            "mcpConfig": collaboration_tools.default_mcp_config(),
            "skillsConfig": collaboration_tools.default_skills_config(),
            "createdAt": now + idx * 0.01,
            "enabled": True,
        }, 0)

    room_id = "room-pkce-security-relay"
    svc.store.save("room", {
        "id": room_id,
        "name": "OAuth 2.1 PKCE & MCP Firewall Release Gate",
        "members": ["exp-claude-lead", "exp-gemini-worker", "exp-codex-auditor"],
        "leadId": "exp-claude-lead",
        "reviewerId": "exp-codex-auditor",
        "projectId": "",
        "createdAt": now - 180,
        "instructions": "Enforce disjoint file scopes, <=1.8k-token context packs, and gateway_verified HMAC receipts.",
        "tokenBudget": 524288,
        "timeoutSec": 900,
        "maxTasks": 6,
        "maxPeerExchanges": 4,
        "maxRepairRounds": 2,
        "mcpConfig": collaboration_tools.default_mcp_config(),
        "skillsConfig": collaboration_tools.default_skills_config(),
        "continuousMode": True,
        "longHorizon": False,
        "enforceQuantGate": False,
    }, 0)

    run_id = "run-pkce-relay-01"
    svc.store.message(
        room_id,
        "user",
        "Coordinate OAuth 2.1 PKCE replay protection and default-deny MCP SSRF firewall checks across Linux, Windows 11, and macOS. Require independent gateway_verified proof before acceptance.",
        runId=run_id,
    )
    svc.store.message(
        room_id,
        "exp-claude-lead",
        "**Scope Plan & Context Pack (`1,390 / 1,800 tokens`, `-87%` vs raw tree dump)**\n"
        "- Acquired exclusive lock on `src/auth/pkce.py` (`task #1`, `fenceToken: 1`); contending OpenCode telemetry edit (`task #2`) safely entered the FIFO wait queue with zero overwritten bytes.\n"
        "- Assigned `src/mcp/firewall.py` (`task #3`) and `src/storage/wal_ledger.py` (`task #4`) in parallel with disjoint scopes.",
        runId=run_id,
        step="plan",
        durationSec=2.4,
        model="claude-sonnet-4-6",
    )
    svc.store.message(
        room_id,
        "exp-gemini-worker",
        "**Cross-Platform & WAL Ledger Verification**\n"
        "- Verified `PATHEXT` (`.exe`/`.cmd`) binary resolution on Windows 11, `/opt/homebrew/bin` on macOS, and `~/.local/bin` on Linux.\n"
        "- SQLite WAL FTS5 4D context ranker settled at `P95 = 3.1 ms` with zero unclosed file handles.",
        runId=run_id,
        step="execute",
        durationSec=3.9,
        model="gemini-3.1-pro",
    )
    svc.store.message(
        room_id,
        "exp-codex-auditor",
        "**Independent Security Audit — `GATEWAY_VERIFIED` PASS**\n"
        "- Daemon-executed `python -m unittest tests/test_pkce.py` exited `0` (anchored to `hmac-sha256-chain-v1` entry `#01`).\n"
        "- Cloud metadata SSRF (`169.254.169.254`) blocked by default-deny MCP egress firewall (entry `#02`).\n"
        "- Distinct-reviewer invariant (`author != reviewer`) satisfied — advancing workflow stage to **ACCEPTED**.",
        runId=run_id,
        step="review",
        durationSec=3.1,
        model="gpt-5.4",
    )

    # 6. Register 2 sample MCP servers in the registry for MCP Control Center showcase
    _api(gateway_url, token, "POST", "/_board/api/collaboration/mcp/server", {
        "name": "playwright-e2e-runner",
        "transport": "stdio",
        "command": "npx",
        "args": ["@playwright/mcp@latest", "--headless"],
        "description": "Headless Chromium visual diff & accessibility verification runner",
        "enabled": True,
        "allowWrite": False,
    })
    _api(gateway_url, token, "POST", "/_board/api/collaboration/mcp/server", {
        "name": "sqlite-readonly-inspector",
        "transport": "stdio",
        "command": "uvx",
        "args": ["mcp-server-sqlite", "--read-only"],
        "description": "Read-only schema & query explain analyzer guarded by AllHarness firewall",
        "enabled": True,
        "allowWrite": False,
    })


def _save_animated_webp(frames: list[tuple[bytes, int]], target_path: Path, quality: int = 80) -> dict[str, Any]:
    from PIL import Image

    assert frames, "frames must not be empty"
    target_path.parent.mkdir(parents=True, exist_ok=True)
    pil_frames: list[Image.Image] = []
    durations: list[int] = []
    width, height = 0, 0
    for png_bytes, dur_ms in frames:
        with Image.open(BytesIO(png_bytes)) as im:
            rgb = im.convert("RGB")
            if width == 0:
                width, height = rgb.size
            elif rgb.size != (width, height):
                rgb = rgb.resize((width, height), Image.Resampling.LANCZOS)
            pil_frames.append(rgb)
            durations.append(max(120, int(dur_ms)))

    pil_frames[0].save(
        target_path,
        format="WEBP",
        save_all=True,
        append_images=pil_frames[1:],
        duration=durations,
        loop=0,
        quality=quality,
        method=4,
    )
    return {
        "path": str(target_path),
        "width": width,
        "height": height,
        "frames": len(pil_frames),
        "bytes": target_path.stat().st_size,
        "animated": b"ANIM" in target_path.read_bytes()[:64],
    }


def _detect_playwright_browsers_path() -> str | None:
    existing = (os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or "").strip()
    if existing:
        return existing
    candidates: list[Path] = []
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            candidates.append(Path(local_app) / "ms-playwright")
    elif sys.platform == "darwin":
        candidates.append(Path.home() / "Library" / "Caches" / "ms-playwright")
    else:
        xdg = os.environ.get("XDG_CACHE_HOME")
        if xdg:
            candidates.append(Path(xdg) / "ms-playwright")
        candidates.append(Path.home() / ".cache" / "ms-playwright")
    for cand in candidates:
        if cand.is_dir():
            return str(cand)
    return None


def generate_showcase_assets(output_dir: str | Path | None = None) -> dict[str, Any]:
    """Spin up an isolated seeded runtime and capture 6 Dark/Light 2x Retina WebP screenshots."""
    from playwright.sync_api import sync_playwright

    out_dir = Path(output_dir) if output_dir is not None else (PACKAGE_ROOT / "docs" / "assets")
    out_dir.mkdir(parents=True, exist_ok=True)

    pw_browsers = _detect_playwright_browsers_path()
    old_token = board_api.TOKEN
    old_sec_log = board_api.SECURITY_LOG
    saved_env = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE", "ALLHARNESS_STATE_DIR", "PLAYWRIGHT_BROWSERS_PATH")}

    captured: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="allharness-showcase-", ignore_cleanup_errors=True) as td:
        root = Path(td)
        fake_home = root / "isolated-home"
        workspace = root / "oauth-gateway"
        state_dir = root / "state"
        fake_home.mkdir(parents=True, exist_ok=True)
        workspace.mkdir(parents=True, exist_ok=True)
        state_dir.mkdir(parents=True, exist_ok=True)

        if pw_browsers:
            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = pw_browsers
        os.environ["HOME"] = str(fake_home)
        os.environ["USERPROFILE"] = str(fake_home)
        os.environ["ALLHARNESS_STATE_DIR"] = str(state_dir)

        _seed_workspace_repo(workspace)
        rt = server.create_runtime([
            "--host", "127.0.0.1",
            "--port", "0",
            "--workspace", str(workspace),
            "--state-dir", str(state_dir),
            "--profile", "full",
        ])
        token = str(board_api.TOKEN)
        th = threading.Thread(target=rt.serve_forever, daemon=True)
        th.start()
        try:
            _seed_gateway_state(rt.board, rt.gateway_url, token)

            with sync_playwright() as pw:
                browser = pw.chromium.launch(headless=True)
                try:
                    context = browser.new_context(
                        viewport={"width": 1280, "height": 760},
                        device_scale_factor=1.25,
                        extra_http_headers={"X-Maintenance-Key": token},
                    )
                    context.add_init_script(
                        "try { "
                        "localStorage.setItem('lang', 'en'); "
                        "localStorage.setItem('allharness.lang', 'en'); "
                        "localStorage.setItem('allharness.cockpit.lang', 'en'); "
                        "localStorage.setItem('theme', 'dark'); "
                        "localStorage.setItem('allharness.cockpit.guide.v2', JSON.stringify({dismissedAll: true, seen: {}})); "
                        "} catch (e) {}"
                    )
                    page = context.new_page()
                    page.goto(rt.gateway_url + "/_board", wait_until="networkidle", timeout=30000)
                    page.wait_for_selector("nav.nav [data-view='tasks']", timeout=15000)
                    page.evaluate(
                        "() => { "
                        "var ob = document.getElementById('ob-overlay'); if (ob) ob.classList.remove('open'); "
                        "if (typeof state !== 'undefined' && state.lang !== 'en') { state.lang = 'en'; } "
                        "if (document.documentElement.lang !== 'en') { "
                        "  var lb = document.getElementById('lang-toggle'); if (lb && (document.getElementById('lang-toggle-badge')||{}).textContent !== 'EN') lb.click(); "
                        "} "
                        "}"
                    )
                    page.wait_for_timeout(750)

                    def _install_showcase_overlay() -> None:
                        page.evaluate(
                            """() => {
                            if (window.__ahShowcase) return;
                            var st = document.createElement('style');
                            st.id = 'ah-showcase-style';
                            st.textContent = `
                              #ah-sc-badge {
                                position: fixed; right: 18px; bottom: 16px; z-index: 99999;
                                padding: 7px 14px; border-radius: 999px;
                                font: 600 12px/1.2 -apple-system, BlinkMacSystemFont, 'Segoe UI', Inter, sans-serif;
                                letter-spacing: 0.01em; pointer-events: none;
                                backdrop-filter: blur(10px);
                                box-shadow: 0 8px 24px rgba(2, 6, 23, 0.35);
                                border: 1px solid rgba(56, 189, 248, 0.45);
                                background: rgba(11, 17, 32, 0.86); color: #E2E8F0;
                                display: inline-flex; align-items: center; gap: 8px;
                              }
                              html[data-theme="light"] #ah-sc-badge {
                                background: rgba(255, 255, 255, 0.92); color: #0F172A;
                                border-color: rgba(2, 132, 199, 0.45);
                                box-shadow: 0 8px 20px rgba(15, 23, 42, 0.14);
                              }
                              #ah-sc-badge .dot {
                                width: 8px; height: 8px; border-radius: 50%;
                                background: #38BDF8; box-shadow: 0 0 8px #38BDF8;
                              }
                              #ah-sc-cursor {
                                position: fixed; z-index: 99999; pointer-events: none;
                                width: 22px; height: 22px; margin: -11px 0 0 -11px;
                                border-radius: 50%;
                                border: 2px solid #38BDF8;
                                background: rgba(56, 189, 248, 0.22);
                                box-shadow: 0 0 14px rgba(56, 189, 248, 0.65);
                                display: none;
                              }
                              #ah-sc-ring {
                                position: fixed; z-index: 99998; pointer-events: none;
                                width: 42px; height: 42px; margin: -21px 0 0 -21px;
                                border-radius: 50%;
                                border: 2px solid rgba(168, 85, 247, 0.85);
                                display: none;
                              }
                            `;
                            document.head.appendChild(st);
                            var badge = document.createElement('div');
                            badge.id = 'ah-sc-badge';
                            badge.innerHTML = '<span class="dot"></span><span id="ah-sc-label"></span>';
                            document.body.appendChild(badge);
                            var cur = document.createElement('div');
                            cur.id = 'ah-sc-cursor';
                            document.body.appendChild(cur);
                            var ring = document.createElement('div');
                            ring.id = 'ah-sc-ring';
                            document.body.appendChild(ring);
                            window.__ahShowcase = {
                              step: function(txt) {
                                var lbl = document.getElementById('ah-sc-label');
                                if (lbl) lbl.textContent = txt || '';
                                badge.style.display = txt ? 'inline-flex' : 'none';
                              },
                              focusEl: function(sel, showRing) {
                                var el = typeof sel === 'string' ? document.querySelector(sel) : sel;
                                if (!el) { cur.style.display = 'none'; ring.style.display = 'none'; return false; }
                                var r = el.getBoundingClientRect();
                                var x = (r.left + r.width / 2).toFixed(1) + 'px';
                                var y = (r.top + r.height / 2).toFixed(1) + 'px';
                                cur.style.left = x; cur.style.top = y; cur.style.display = 'block';
                                if (showRing) {
                                  ring.style.left = x; ring.style.top = y; ring.style.display = 'block';
                                } else {
                                  ring.style.display = 'none';
                                }
                                return true;
                              },
                              hidePointer: function() {
                                cur.style.display = 'none';
                                ring.style.display = 'none';
                              }
                            };
                            }"""
                        )

                    def _switch_theme(target_theme: str) -> None:
                        page.evaluate(
                            "(t) => { "
                            "var ob = document.getElementById('ob-overlay'); if (ob) ob.classList.remove('open'); "
                            "if (document.documentElement.dataset.theme !== t) { "
                            "  var btn = document.getElementById('theme-toggle'); "
                            "  if (btn) btn.click(); else document.documentElement.dataset.theme = t; "
                            "} "
                            "}",
                            target_theme,
                        )
                        page.wait_for_function(
                            "(t) => document.documentElement.dataset.theme === t",
                            arg=target_theme,
                            timeout=5000,
                        )
                        page.wait_for_timeout(350)

                    def _snap(frames: list[tuple[bytes, int]], duration_ms: int = 900) -> None:
                        frames.append((page.screenshot(type="png"), duration_ms))

                    def _click_with_fx(selector: str, step_label: str, frames: list[tuple[bytes, int]], settle_ms: int = 380, hold_ms: int = 1150) -> bool:
                        loc = page.locator(selector).first
                        if loc.count() == 0:
                            return False
                        page.evaluate(
                            "([sel, lbl]) => { if (window.__ahShowcase) { window.__ahShowcase.step(lbl); window.__ahShowcase.focusEl(sel, true); } }",
                            [selector, step_label],
                        )
                        page.wait_for_timeout(120)
                        _snap(frames, 450)
                        loc.click()
                        page.wait_for_timeout(settle_ms)
                        page.evaluate("() => { if (window.__ahShowcase) window.__ahShowcase.hidePointer(); }")
                        _snap(frames, hold_ms)
                        return True

                    _install_showcase_overlay()

                    # View 1: Task Control Workbench (Overview) — Animated Walkthrough
                    page.click("nav.nav [data-view='tasks']")
                    page.wait_for_timeout(600)
                    for theme in ("dark", "light"):
                        _switch_theme(theme)
                        frames: list[tuple[bytes, int]] = []
                        page.evaluate("() => { if (window.__ahShowcase) { window.__ahShowcase.hidePointer(); window.__ahShowcase.step('1/4 · Live Task Queue & 6-Channel Liveness Radar'); } }")
                        _snap(frames, 1200)
                        _click_with_fx("[data-client-filter='claude']", "2/4 · Filter by Claude Code harness", frames, hold_ms=1100)
                        _click_with_fx("[data-client-filter='all']", "2/4 · Show all active harnesses", frames, settle_ms=300, hold_ms=500)
                        if page.locator(".task-row").count() >= 3:
                            _click_with_fx(".task-row:nth-of-type(3)", "3/4 · Inspect #1 PKCE Exclusive Lock & Review", frames, hold_ms=1300)
                            _click_with_fx(".task-row:nth-of-type(2)", "4/4 · Inspect #3 MCP Firewall gateway_verified", frames, hold_ms=1300)
                            _click_with_fx(".task-row:nth-of-type(1)", "1/4 · Active #4 Gemini 4D Context Ranker", frames, hold_ms=900)
                        captured.append(_save_animated_webp(frames, out_dir / f"cockpit-overview-{theme}.webp"))

                    # View 2: Multi-Agent Collaboration Room — Animated Walkthrough
                    page.click("nav.nav [data-view='collaboration']")
                    page.wait_for_selector("#mas-root", timeout=15000)
                    page.wait_for_timeout(700)
                    room_card = page.locator(".mas-room[data-mas='open-room']").first
                    if room_card.count() > 0:
                        room_card.click()
                        page.wait_for_timeout(700)
                    for theme in ("dark", "light"):
                        _switch_theme(theme)
                        frames = []
                        page.evaluate(
                            "() => { "
                            "var sc = document.querySelector('#mas-conversation .mas-msgs, #mas-conversation .mas-thread, .mas-msgs'); "
                            "if (sc) sc.scrollTop = 0; "
                            "if (window.__ahShowcase) { window.__ahShowcase.hidePointer(); window.__ahShowcase.step('1/4 · 3-Vendor Relay: Claude Lead · Gemini Worker · Codex Reviewer'); } "
                            "}"
                        )
                        _snap(frames, 1250)
                        page.evaluate(
                            "() => { "
                            "var sc = document.querySelector('#mas-conversation .mas-msgs, #mas-conversation .mas-thread, .mas-msgs'); "
                            "if (sc) sc.scrollTop = Math.round(sc.scrollHeight * 0.48); "
                            "if (window.__ahShowcase) window.__ahShowcase.step('2/4 · Cross-Platform WAL & <=1.8k Context Proof'); "
                            "}"
                        )
                        page.wait_for_timeout(250)
                        _snap(frames, 1150)
                        page.evaluate(
                            "() => { "
                            "var sc = document.querySelector('#mas-conversation .mas-msgs, #mas-conversation .mas-thread, .mas-msgs'); "
                            "if (sc) sc.scrollTop = sc.scrollHeight; "
                            "if (window.__ahShowcase) window.__ahShowcase.step('3/4 · Codex Independent Audit: GATEWAY_VERIFIED PASS'); "
                            "}"
                        )
                        page.wait_for_timeout(250)
                        _snap(frames, 1300)
                        _click_with_fx("[data-mas-ctx='switch-tab'][data-tab='context']", "4/4 · Inspect Context Pool & Snapshot Audit", frames, hold_ms=1150)
                        _click_with_fx("[data-mas-ctx='switch-tab'][data-tab='workspace']", "1/4 · Workspace & Independent Review Gate", frames, settle_ms=300, hold_ms=700)
                        captured.append(_save_animated_webp(frames, out_dir / f"cockpit-collab-{theme}.webp"))

                    # View 3: 5-Workspace MCP Control Center — Animated Walkthrough
                    page.wait_for_selector("nav.nav [data-view='mcp']", timeout=15000)
                    page.click("nav.nav [data-view='mcp']")
                    page.wait_for_selector("#mh-root", timeout=15000)
                    page.wait_for_timeout(750)
                    for theme in ("dark", "light"):
                        _switch_theme(theme)
                        frames = []
                        _click_with_fx(".mh-nav-btn[data-mh-tab='overview']", "1/5 · Client Connect Studio (Claude Code HTTP MCP)", frames, settle_ms=250, hold_ms=950)
                        _click_with_fx(".mh-client-tabs [data-mh-act='tab'][data-mh-val='codex']", "2/5 · One-Click Codex CLI Config", frames, hold_ms=950)
                        _click_with_fx(".mh-client-tabs [data-mh-act='tab'][data-mh-val='cursor']", "2/5 · One-Click Cursor MCP Config", frames, hold_ms=950)
                        _click_with_fx(".mh-nav-btn[data-mh-tab='federation']", "3/5 · Federated Upstream MCP Servers", frames, hold_ms=1200)
                        _click_with_fx(".mh-nav-btn[data-mh-tab='security']", "4/5 · Default-Deny SSRF & Schema-Pin Firewall", frames, hold_ms=1200)
                        _click_with_fx(".mh-nav-btn[data-mh-tab='inspector']", "5/5 · 162-Tool Catalog & Live Inspector", frames, hold_ms=1150)
                        _click_with_fx(".mh-nav-btn[data-mh-tab='overview']", "1/5 · Overview & OAuth 2.1 PKCE", frames, settle_ms=250, hold_ms=650)
                        _click_with_fx(".mh-client-tabs [data-mh-act='tab'][data-mh-val='claude-code']", "1/5 · Client Connect Studio", frames, settle_ms=200, hold_ms=450)
                        captured.append(_save_animated_webp(frames, out_dir / f"cockpit-mcp-{theme}.webp"))

                    context.close()
                finally:
                    browser.close()
        finally:
            rt.shutdown()
            board_api.TOKEN = old_token
            board_api.SECURITY_LOG = old_sec_log
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    return {"ok": True, "count": len(captured), "assets": captured}


def main() -> int:
    report = generate_showcase_assets()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
