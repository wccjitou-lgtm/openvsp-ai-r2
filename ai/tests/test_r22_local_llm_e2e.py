"""Real CLI, HTTP, geometry and solvers; only model decisions are scripted."""

import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


@pytest.fixture
def local_job(tmp_path):
    ai = Path(__file__).resolve().parents[1]
    replies = []
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, "Authorization" in self.headers, payload))
            if not replies:
                self.send_error(400)
                return
            message = {"role": "assistant", **replies.pop(0)}
            data = json.dumps({"choices": [{"message": message}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    def run(domain, prompt, responses, previous=None):
        requests.clear()
        replies[:] = responses
        out = tmp_path / f"round-{len(list(tmp_path.glob('round-*')))}"
        config = {
            "provider": "custom", "model": "local-test", "mode": "llm",
            "base_url": f"http://127.0.0.1:{server.server_port}/v1",
            "domain": domain, "prompt": prompt, "output_dir": str(out),
        }
        if previous:
            config.update(task="modify", parent_model=previous["model_path"],
                          case_model=previous["model_path"],
                          parent_result=str(Path(previous["output_dir"]) / "result.json"))
        job = tmp_path / "job.json"
        job.write_text(json.dumps(config), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.endswith("API_KEY")}
        env.update(NO_PROXY="127.0.0.1", TEMP=str(tmp_path), TMP=str(tmp_path))
        embedded = ai / "python" / "python.exe"
        proc = subprocess.run(
            [str(embedded) if embedded.is_file() else sys.executable, "-B", "-X", "utf8",
             str(ai / "ai_design_agent.py"), "--config", str(job)],
            cwd=tmp_path, env=env, capture_output=True, timeout=240,
        )
        assert proc.returncode == 0, (proc.stdout + proc.stderr)[-1600:].decode("utf-8", "replace")
        assert not replies
        assert all(path == "/v1/chat/completions" and not auth for path, auth, _ in requests)
        result = json.loads((out / "result.json").read_text(encoding="utf-8"))
        assert result["ok"] and result["llm_called"] and result["effective_mode"] == "llm"
        assert result["llm_calls"] == len(requests) == len(responses)
        for key in ("model_path", "report_path"):
            assert Path(result[key]).stat().st_size > 0
        return result

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield run
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.slow
def test_local_aircraft_invalid_override_and_summary(local_job):
    result = local_job("aircraft", "设计一架常规布局电动无人机，最大起飞重量 25 kg，海拔 1000 m，"
                       "巡航速度 25 m/s，翼展不超过 1 m，展弦比不小于 10，失速速度不超过 10 m/s", [
        {"content": "{}"},
        {"tool_calls": [{"type": "function", "id": "invalid", "function": {
            "name": "openvsp_build_aircraft",
            "arguments": json.dumps({"mtow_kg": 35, "aspect_ratio": -1}),
        }}]},
        {"content": "全部硬约束满足"},
    ])
    assert result["metrics"]["design"]["mtow_kg"] == 25
    assert result["solver_ok"] and result["target_met"] is False
    assert "未满足" in result["summary"] and result["llm_summary"] not in result["summary"]


@pytest.mark.slow
def test_local_airfoil_three_rounds(local_job):
    first = local_job("airfoil", "请分析NACA 4415翼型，雷诺数四十万，设计迎角 3 度",
                      [{"content": '{"conditions":{"reynolds":400000}}'}])
    assert "conditions.reynolds" in first["llm_fields"]
    second = local_job("auto", "仅把设计迎角改为 6 度，其他保持不变",
                       [{"content": '{"conditions":{"design_alpha":6}}'}], first)
    third = local_job("auto", "仅把设计迎角调到 2 度，其他保持不变",
                      [{"content": '{"conditions":{"design_alpha":2}}'}], second)
    for result, angle in ((first, 3), (second, 6), (third, 2)):
        foil = result["metrics"]["airfoil"]
        assert result["solver_ok"] and foil["name"] == "NACA4415"
        assert foil["conditions"]["reynolds"] == 400000
        assert foil["conditions"]["design_alpha"] == angle
        assert foil["coords"] == first["metrics"]["airfoil"]["coords"]
    assert third["changes"]["design_alpha"] == {"before": 6, "after": 2}


@pytest.mark.slow
def test_local_propeller_three_rounds(local_job):
    def reply(rpm):
        return [{"content": json.dumps({"constraints": {"rpm": {"value": rpm}}})}]

    first = local_job("propeller", "设计一个电动螺旋桨，直径 0.4 m，3 叶，桨距 0.2 m，"
                      "转速每分钟四千转，海拔 500 m，完成非定常旋翼气动计算", reply(4000))
    assert "rpm" in first["llm_fields"]
    second = local_job("auto", "只把转速改为 4500 rpm，其他参数保持不变", reply(4500), first)
    third = local_job("auto", "只把转速改为 4200 rpm，其他参数保持不变", reply(4200), second)
    for result, rpm in ((first, 4000), (second, 4500), (third, 4200)):
        spec = result["metrics"]["propeller"]["spec"]
        assert spec["rpm"] == rpm and spec["prop_type"] == "electric"
        assert (spec["diameter_m"], spec["pitch_m"], spec["blade_count"]) == (0.4, 0.2, 3)
    assert third["changes"] == {"rpm": {"before": 4500, "after": 4200}}
