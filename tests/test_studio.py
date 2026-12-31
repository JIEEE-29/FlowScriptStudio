"""Automated end-to-end verification tests for FlowScript Studio compiler, runtime, and API."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import app
from core.compiler import compile_graph_to_python


def test_compile_demo_flows() -> None:
    for p in sorted((ROOT / "flows").glob("*.json")):
        graph = json.loads(p.read_text(encoding="utf-8"))
        res = compile_graph_to_python(graph)
        assert res["ok"], f"{p.name} compile failed: {res}"
        assert "def run_flow():" in res["code"]
        print(f"[PASS] Compiled {p.name} ({res['mode']}, {res['node_count']} nodes)")


def test_compile_and_execute_diamond_and_loop() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        out_txt = str(Path(tmp) / "result.txt")
        graph = {
            "name": "test_diamond_loop",
            "nodes": [
                {"id": "s", "type": "start", "label": "Start", "params": {"delay_before": 0, "fail_safe": False}},
                {"id": "v1", "type": "set_var", "label": "Init", "params": {"var_name": "total", "value_type": "number", "value": "0"}},
                {"id": "lp", "type": "loop_count", "label": "Loop 3", "params": {"count": "3", "index_var": "i", "interval": 0}},
                {"id": "add", "type": "set_var", "label": "Accum", "params": {"var_name": "total", "value_type": "expr", "value": "ctx['total'] + ctx['i']"}},
                {"id": "cond", "type": "if_condition", "label": "Check 6", "params": {"left": "{{total}}", "operator": "==", "right": "6"}},
                {"id": "t_var", "type": "set_var", "label": "TrueBranch", "params": {"var_name": "status", "value_type": "text", "value": "PASS_{{total}}"}},
                {"id": "f_var", "type": "set_var", "label": "FalseBranch", "params": {"var_name": "status", "value_type": "text", "value": "FAIL"}},
                {"id": "merge", "type": "file_rw", "label": "WriteOut", "params": {"mode": "write", "file_path": out_txt, "content": "{{status}}"}},
            ],
            "edges": [
                {"id": "e1", "from": "s", "fromPort": "out", "to": "v1", "toPort": "in"},
                {"id": "e2", "from": "v1", "fromPort": "out", "to": "lp", "toPort": "in"},
                {"id": "e3", "from": "lp", "fromPort": "body", "to": "add", "toPort": "in"},
                {"id": "e4", "from": "lp", "fromPort": "done", "to": "cond", "toPort": "in"},
                {"id": "e5", "from": "cond", "fromPort": "true", "to": "t_var", "toPort": "in"},
                {"id": "e6", "from": "cond", "fromPort": "false", "to": "f_var", "toPort": "in"},
                {"id": "e7", "from": "t_var", "fromPort": "out", "to": "merge", "toPort": "in"},
                {"id": "e8", "from": "f_var", "fromPort": "out", "to": "merge", "toPort": "in"},
            ],
        }
        res = compile_graph_to_python(graph)
        assert res["ok"], res
        assert res["mode"] == "structured"
        # Ensure merge node emitted only ONCE (diamond reconvergence worked!)
        assert res["code"].count("# [WriteOut]") == 1, res["code"]

        script = Path(tmp) / "compiled.py"
        script.write_text(res["code"], encoding="utf-8")
        proc = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=15)
        assert proc.returncode == 0, proc.stderr
        written = Path(out_txt).read_text(encoding="utf-8").strip()
        assert written in ("PASS_6", "PASS_6.0"), f"Unexpected output: {written}"
        print(f"[PASS] Structured compiled script executed cleanly -> {written}")


def test_compile_and_execute_cyclic_state_machine() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        out_txt = str(Path(tmp) / "cycle.txt")
        graph = {
            "name": "test_cycle",
            "nodes": [
                {"id": "s", "type": "start", "label": "Start", "params": {"delay_before": 0, "fail_safe": False}},
                {"id": "init", "type": "set_var", "label": "Init", "params": {"var_name": "n", "value_type": "number", "value": "0"}},
                {"id": "inc", "type": "set_var", "label": "Inc", "params": {"var_name": "n", "value_type": "expr", "value": "int(ctx['n']) + 1"}},
                {"id": "chk", "type": "if_condition", "label": "Less3", "params": {"left": "{{n}}", "operator": "<", "right": "3"}},
                {"id": "fin", "type": "file_rw", "label": "Save", "params": {"mode": "write", "file_path": out_txt, "content": "N={{n}}"}},
            ],
            "edges": [
                {"id": "e1", "from": "s", "fromPort": "out", "to": "init", "toPort": "in"},
                {"id": "e2", "from": "init", "fromPort": "out", "to": "inc", "toPort": "in"},
                {"id": "e3", "from": "inc", "fromPort": "out", "to": "chk", "toPort": "in"},
                {"id": "e4", "from": "chk", "fromPort": "true", "to": "inc", "toPort": "in"},
                {"id": "e5", "from": "chk", "fromPort": "false", "to": "fin", "toPort": "in"},
            ],
        }
        res = compile_graph_to_python(graph)
        assert res["ok"], res
        assert res["mode"] == "state_machine"
        script = Path(tmp) / "cycle.py"
        script.write_text(res["code"], encoding="utf-8")
        proc = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=15)
        assert proc.returncode == 0, proc.stderr
        assert Path(out_txt).read_text(encoding="utf-8").strip() == "N=3"
        print("[PASS] Cyclic state-machine compiled & executed cleanly -> N=3")


def test_flask_api_and_live_runtime() -> None:
    client = app.test_client()
    assert client.get("/").status_code == 200
    schema = client.get("/api/schema").get_json()
    assert len(schema["nodes"]) >= 20
    flows = client.get("/api/flows").get_json()
    assert len(flows["flows"]) >= 2
    wins = client.get("/api/windows").get_json()
    assert wins["ok"] is True

    with tempfile.TemporaryDirectory() as tmp:
        out_txt = str(Path(tmp) / "live.txt")
        graph = {
            "name": "live_test",
            "nodes": [
                {"id": "s", "type": "start", "label": "Start", "params": {"delay_before": 0, "fail_safe": False}},
                {"id": "v", "type": "set_var", "label": "Set", "params": {"var_name": "msg", "value_type": "text", "value": "hello_live"}},
                {"id": "w", "type": "file_rw", "label": "Write", "params": {"mode": "write", "file_path": out_txt, "content": "{{msg}}"}},
            ],
            "edges": [
                {"id": "e1", "from": "s", "fromPort": "out", "to": "v", "toPort": "in"},
                {"id": "e2", "from": "v", "fromPort": "out", "to": "w", "toPort": "in"},
            ],
        }
        r = client.post("/api/run", json=graph)
        assert r.status_code == 200 and r.get_json()["ok"]
        for _ in range(40):
            if not client.get("/api/status").get_json()["running"]:
                break
            time.sleep(0.05)
        assert Path(out_txt).read_text(encoding="utf-8").strip() == "hello_live"
        print("[PASS] Flask API + live FlowRuntime executed cleanly -> hello_live")


def test_vision_and_system_imports() -> None:
    import cv2
    import mss
    import pyautogui
    import pyperclip
    import webview
    import win32gui
    from rapidocr_onnxruntime import RapidOCR

    assert cv2 and mss and pyautogui and pyperclip and webview and win32gui and RapidOCR
    print("[PASS] All Windows 1A+1B native packages import cleanly")


def test_self_loop_compile() -> None:
    graph = {
        "name": "test_self_loop",
        "nodes": [
            {"id": "s", "type": "start", "label": "Start", "params": {"delay_before": 0, "fail_safe": False}},
            {"id": "ocr", "type": "ocr_screen", "label": "找登录", "params": {"region": "0,0,100,100", "target_text": "登录", "click_if_found": True, "save_var": "ocr_text"}},
            {"id": "ok", "type": "log", "label": "已登录", "params": {"message": "found", "level": "success"}},
        ],
        "edges": [
            {"id": "e1", "from": "s", "fromPort": "out", "to": "ocr", "toPort": "in"},
            {"id": "e2", "from": "ocr", "fromPort": "true", "to": "ok", "toPort": "in"},
            {"id": "e3", "from": "ocr", "fromPort": "false", "to": "ocr", "toPort": "in", "retryDelay": 2.5, "maxRetries": 5},
        ],
    }
    res = compile_graph_to_python(graph)
    assert res["ok"], res
    assert res["mode"] == "state_machine"
    assert "time.sleep(2.5)" in res["code"]
    assert "_rc > 5" in res["code"]
    print("[PASS] Self-loop compiled cleanly with custom retryDelay=2.5s and maxRetries=5")


def test_process_and_external_txt() -> None:
    client = app.test_client()
    procs = client.get("/api/processes").get_json()
    assert procs["ok"] and len(procs["processes"]) > 0

    with tempfile.TemporaryDirectory() as tmp:
        # 1) Whole TXT + GBK/UTF-8 + KV TXT + Process check compiled & executed
        kv_txt = Path(tmp) / "account.txt"
        kv_txt.write_text("# comment\n账号=alice_88\n密码=pass_99\n", encoding="utf-8-sig")
        lines_txt = Path(tmp) / "lines.txt"
        lines_txt.write_text("第一行内容\n第二行内容\n", encoding="gbk")
        out_txt = Path(tmp) / "verify.txt"

        graph = {
            "name": "test_proc_and_txt",
            "nodes": [
                {"id": "s", "type": "start", "label": "Start", "params": {"delay_before": 0, "fail_safe": False}},
                {"id": "p", "type": "check_process", "label": "CheckPython", "params": {"process_name": "python.exe", "match_mode": "exact", "action_if_found": "none", "save_var": "py_pid"}},
                {"id": "kv", "type": "read_external_txt", "label": "LoadKV", "params": {"file_path": str(kv_txt), "parse_mode": "kv", "var_name": "txt_text", "line_index": "1", "strip_whitespace": True}},
                {"id": "ln", "type": "read_external_txt", "label": "LoadLine2", "params": {"file_path": str(lines_txt), "parse_mode": "line", "var_name": "line2", "line_index": "2", "strip_whitespace": True}},
                {"id": "w", "type": "file_rw", "label": "Save", "params": {"mode": "write", "file_path": str(out_txt), "content": "{{账号}}|{{密码}}|{{line2}}|{{py_pid}}"}},
            ],
            "edges": [
                {"id": "e1", "from": "s", "fromPort": "out", "to": "p", "toPort": "in"},
                {"id": "e2", "from": "p", "fromPort": "true", "to": "kv", "toPort": "in"},
                {"id": "e3", "from": "kv", "fromPort": "true", "to": "ln", "toPort": "in"},
                {"id": "e4", "from": "ln", "fromPort": "true", "to": "w", "toPort": "in"},
            ],
        }
        res = compile_graph_to_python(graph)
        assert res["ok"], res
        script = Path(tmp) / "proc_txt.py"
        script.write_text(res["code"], encoding="utf-8")
        proc = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=15)
        assert proc.returncode == 0, proc.stderr
        got = out_txt.read_text(encoding="utf-8").strip()
        assert got.startswith("alice_88|pass_99|第二行内容|"), f"Unexpected compiled output: {got}"

        # Also test via live FlowRuntime
        out_txt.unlink()
        r = client.post("/api/run", json=graph)
        assert r.status_code == 200 and r.get_json()["ok"]
        for _ in range(40):
            if not client.get("/api/status").get_json()["running"]:
                break
            time.sleep(0.05)
        got2 = out_txt.read_text(encoding="utf-8").strip()
        assert got2.startswith("alice_88|pass_99|第二行内容|"), f"Unexpected live runtime output: {got2}"
        print(f"[PASS] check_process + read_external_txt (KV + GBK Line) verified -> {got2}")


def test_while_and_break_loop() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        out_txt = str(Path(tmp) / "while_out.txt")
        graph = {
            "name": "test_while_break",
            "nodes": [
                {"id": "s", "type": "start", "label": "Start", "params": {"delay_before": 0, "fail_safe": False}},
                {"id": "v0", "type": "set_var", "label": "Init", "params": {"var_name": "cnt", "value_type": "number", "value": "0"}},
                {"id": "wl", "type": "loop_while", "label": "WhileAlways", "params": {"operator": "always", "left": "", "right": "", "index_var": "while_i", "interval": 0, "max_iterations": 20}},
                {"id": "inc", "type": "set_var", "label": "Inc", "params": {"var_name": "cnt", "value_type": "expr", "value": "int(ctx['cnt']) + 1"}},
                {"id": "chk", "type": "if_condition", "label": "StopAt4", "params": {"left": "{{cnt}}", "operator": ">=", "right": "4"}},
                {"id": "brk", "type": "break_loop", "label": "Break", "params": {"reason": "reached 4"}},
                {"id": "done", "type": "file_rw", "label": "Write", "params": {"mode": "write", "file_path": out_txt, "content": "WHILE={{cnt}}"}},
            ],
            "edges": [
                {"id": "e1", "from": "s", "fromPort": "out", "to": "v0", "toPort": "in"},
                {"id": "e2", "from": "v0", "fromPort": "out", "to": "wl", "toPort": "in"},
                {"id": "e3", "from": "wl", "fromPort": "body", "to": "inc", "toPort": "in"},
                {"id": "e4", "from": "inc", "fromPort": "out", "to": "chk", "toPort": "in"},
                {"id": "e5", "from": "chk", "fromPort": "true", "to": "brk", "toPort": "in"},
                {"id": "e6", "from": "wl", "fromPort": "done", "to": "done", "toPort": "in"},
            ],
        }
        res = compile_graph_to_python(graph)
        assert res["ok"], res
        assert "while True:" in res["code"] and "break" in res["code"]
        script = Path(tmp) / "while_compiled.py"
        script.write_text(res["code"], encoding="utf-8")
        proc = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=15)
        assert proc.returncode == 0, proc.stderr
        assert Path(out_txt).read_text(encoding="utf-8").strip() == "WHILE=4"

        # Verify live runtime too
        Path(out_txt).unlink()
        client = app.test_client()
        r = client.post("/api/run", json=graph)
        assert r.status_code == 200 and r.get_json()["ok"]
        for _ in range(40):
            if not client.get("/api/status").get_json()["running"]:
                break
            time.sleep(0.05)
        assert Path(out_txt).read_text(encoding="utf-8").strip() == "WHILE=4"
        print("[PASS] loop_while (while True) + break_loop verified in compiler & runtime -> WHILE=4")


def test_remote_agent_and_multi_runner() -> None:
    import socket
    import threading
    from agent.remote_agent import create_server
    from core.remote_driver import RemoteDriver

    # Pick ephemeral port for real FlowAgent server
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    srv = create_server("127.0.0.1", port, token="secret123")
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()

    try:
        # 1) Wrong token rejected
        bad = RemoteDriver(f"http://127.0.0.1:{port}", token="wrong")
        try:
            bad.ping()
            raise AssertionError("Expected 401 for wrong token")
        except RuntimeError as exc:
            assert "401" in str(exc)

        # 2) Valid token ping + remote process/window/snap
        drv = RemoteDriver(f"http://127.0.0.1:{port}", token="secret123", name="TestRemotePC")
        ping = drv.ping()
        assert ping["ok"] and ping["screen_width"] > 0
        procs = drv.list_running_processes()
        assert len(procs) > 0
        img, lx, ly = drv.capture_screen_bgr((0, 0, 80, 40))
        assert img.shape[0] == 40 and img.shape[1] == 80 and lx == 0 and ly == 0

        # 3) Run full .json flow via /api/runner/start targeting remote agent + vars injection + controller-side OCR
        with tempfile.TemporaryDirectory() as tmp:
            out_txt = str(Path(tmp) / "remote_result.txt")
            graph = {
                "name": "remote_e2e",
                "nodes": [
                    {"id": "s", "type": "start", "label": "Start", "params": {"delay_before": 0, "fail_safe": False}},
                    {"id": "p", "type": "check_process", "label": "CheckRemotePy", "params": {"process_name": "python.exe", "match_mode": "exact", "action_if_found": "none", "save_var": "r_pid"}},
                    {"id": "o", "type": "ocr_screen", "label": "RemoteSnapLocalOCR", "params": {"region": "0,0,80,40", "target_text": "", "click_if_found": False, "save_var": "r_ocr"}},
                    {"id": "w", "type": "file_rw", "label": "WriteRemote", "params": {"mode": "write", "file_path": out_txt, "content": "REMOTE_OK|{{账号}}|{{r_pid}}"}},
                ],
                "edges": [
                    {"id": "e1", "from": "s", "fromPort": "out", "to": "p", "toPort": "in"},
                    {"id": "e2", "from": "p", "fromPort": "true", "to": "o", "toPort": "in"},
                    {"id": "e3", "from": "o", "fromPort": "true", "to": "w", "toPort": "in"},
                    {"id": "e4", "from": "o", "fromPort": "false", "to": "w", "toPort": "in"},
                ],
            }
            client = app.test_client()
            resp = client.post("/api/runner/start", json={
                "graph": graph,
                "target": {"name": "TestRemotePC", "url": f"http://127.0.0.1:{port}", "token": "secret123"},
                "vars": {"账号": "flybutter_01"},
            })
            assert resp.status_code == 200
            job_id = resp.get_json()["jobId"]

            final_job = None
            for _ in range(100):
                jobs = client.get("/api/runner/jobs").get_json()["jobs"]
                final_job = next((j for j in jobs if j["id"] == job_id), None)
                if final_job and final_job["status"] != "running":
                    break
                time.sleep(0.1)
            assert final_job and final_job["status"] == "completed", final_job
            got = Path(out_txt).read_text(encoding="utf-8").strip()
            assert got.startswith("REMOTE_OK|flybutter_01|"), f"Unexpected remote output: {got}"
            print(f"[PASS] Remote FlowAgent + Controller OCR + MultiJobManager + vars injection verified -> {got} (ping={ping['latency_ms']}ms)")
    finally:
        srv.shutdown()
        srv.server_close()


if __name__ == "__main__":
    test_vision_and_system_imports()
    test_compile_demo_flows()
    test_compile_and_execute_diamond_and_loop()
    test_compile_and_execute_cyclic_state_machine()
    test_self_loop_compile()
    test_process_and_external_txt()
    test_while_and_break_loop()
    test_remote_agent_and_multi_runner()
    test_flask_api_and_live_runtime()
    print("\nALL TESTS PASSED!")
