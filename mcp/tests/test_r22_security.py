"""R2.2 MCP security, protocol strictness, and installer regression tests."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

MCP_DIR = Path(__file__).resolve().parents[1]
SERVER = MCP_DIR / "openvsp_mcp_server.py"
INSTALLER = MCP_DIR / "install_mcp.py"
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

import openvsp_mcp_server  # noqa: E402


def _rpc_session(messages: list[dict], workspace: Path) -> list[dict]:
    env = os.environ.copy()
    env["OPENVSP_MCP_WORKDIR"] = str(workspace)
    env.pop("OPENVSP_MCP_ALLOW_EXTERNAL_PATHS", None)
    proc = subprocess.Popen(
        [sys.executable, str(SERVER)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    payload = "\n".join(json.dumps(m, ensure_ascii=False) for m in messages) + "\n"
    try:
        stdout, stderr = proc.communicate(payload, timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate(timeout=5)
        raise
    assert proc.returncode == 0, f"server exited {proc.returncode}: {stderr}"
    return [json.loads(line) for line in stdout.splitlines() if line.strip()]


def test_portable_root_discovery_prefers_portable_package(monkeypatch):
    monkeypatch.delenv("OPENVSP_ROOT", raising=False)
    cfg = openvsp_mcp_server.resolve_config()
    assert cfg.root and Path(cfg.root).is_dir()


def test_workspace_sandbox_blocks_path_traversal_and_external_paths(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    (outside_dir / "secret.vsp3").write_text("secret", encoding="utf-8")

    msgs = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "1"},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "openvsp_list_files", "arguments": {"dir": str(outside_dir)}},
        },
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "openvsp_get_geometry", "arguments": {"vsp3_path": str(outside_dir / "secret.vsp3")}},
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "openvsp_export", "arguments": {"output_path": "../escape.stl", "format": "stl"}},
        },
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "openvsp_generate_report", "arguments": {"report_path": str(outside_dir / "evil.docx")}},
        },
    ]
    responses = _rpc_session(msgs, ws)
    by_id = {r["id"]: r for r in responses}
    for req_id in (2, 3, 4, 5):
        resp = by_id[req_id]
        result = resp.get("result") or {}
        is_err = bool(resp.get("error")) or bool(result.get("isError"))
        assert is_err, f"req {req_id} was not blocked: {resp}"


def test_boolean_jsonrpc_id_rejected(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    msgs = [
        {"jsonrpc": "2.0", "id": True, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": False, "method": "tools/list"},
    ]
    responses = _rpc_session(msgs, ws)
    assert len(responses) == 2
    for resp in responses:
        assert resp.get("error", {}).get("code") == -32600


def test_install_dsh_does_not_create_home_dsh_when_missing(tmp_path: Path):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    env = os.environ.copy()
    env["HOME"] = str(fake_home)
    env["USERPROFILE"] = str(fake_home)
    env.pop("DSH_HOME", None)
    proc = subprocess.run(
        [sys.executable, str(INSTALLER), "--install", "--target", "dsh", "--no-cli", "--no-probe", "--json"],
        cwd=str(MCP_DIR),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    assert not (fake_home / ".dsh").exists()
    # Clean up generated standalone patch file inside mcp/ if created during test
    standalone = MCP_DIR / "openvsp-mcp.cordis.yml"
    if standalone.is_file():
        standalone.unlink()


def test_mcp_chinese_workspace_build_export_and_report(tmp_path: Path):
    ws = tmp_path / "中文用户" / "工作 目录"
    ws.mkdir(parents=True)
    msgs = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "1"},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "openvsp_build_aircraft",
                "arguments": {"name": "cn_uav", "wing_area_m2": 1.2, "aspect_ratio": 8.0},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "openvsp_export", "arguments": {"format": "stl"}},
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "openvsp_run_vspaero",
                "arguments": {"case": "polar", "alpha": [0, 4, 2], "wake_iters": 2},
            },
        },
    ]
    responses = _rpc_session(msgs, ws)
    by_id = {r["id"]: r for r in responses}
    for req_id in (2, 3, 4):
        resp = by_id[req_id]
        assert not resp.get("error"), f"req {req_id} error: {resp}"
        assert not (resp.get("result") or {}).get("isError"), f"req {req_id} tool error: {resp}"

