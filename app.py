"""FlowScript Studio — Win10 Desktop Visual Node Script Editor & Python Compiler."""

from __future__ import annotations

import argparse
import json
import os
import queue
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any

# In PyInstaller --windowed mode on Windows, sys.stdout/stderr can be None
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

# Fast-path subprocess dispatch for frozen portable .exe (no Flask/webview overhead)
if len(sys.argv) >= 3 and sys.argv[1] == "--screen-tool":
    from core import screen_tools

    screen_tools.run_cli(sys.argv[2:])
    sys.exit(0)

from flask import Flask, Response, jsonify, request, send_from_directory

from core import actions
from core.compiler import compile_graph_to_python
from core.exporter import EXPORTS_DIR, build_standalone_exe, export_python_script
from core.paths import APP_DIR, FLOWS_DIR, IS_FROZEN, TEMPLATES_DIR, WEB_DIR
from core.remote_driver import (
    RemoteDriver,
    build_driver_from_spec,
    load_saved_targets,
    normalize_url,
    save_targets,
)
from core.runtime import FlowRuntime, MultiJobManager
from core.schema import get_schema_payload

BASE_DIR = APP_DIR

FLOWS_DIR.mkdir(parents=True, exist_ok=True)
TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
EXPORTS_DIR.mkdir(parents=True, exist_ok=True)

app = Flask(__name__, static_folder=str(WEB_DIR), static_url_path="")
app.json.sort_keys = False
runtime = FlowRuntime()
job_manager = MultiJobManager()
_MAIN_WINDOW: Any = None


def _resolve_target_dict(target_spec: Any = None) -> dict[str, Any] | None:
    if isinstance(target_spec, dict) and target_spec.get("url"):
        return target_spec
    if isinstance(target_spec, str) and target_spec.strip():
        tid = target_spec.strip()
        for t in load_saved_targets():
            if t.get("id") == tid:
                return t
        if tid.startswith(("http://", "https://")) or ":" in tid:
            return {"name": tid, "url": tid, "token": ""}
    return None


def _driver_from_query() -> RemoteDriver | None:
    tid = request.args.get("targetId", "").strip()
    turl = request.args.get("targetUrl", "").strip()
    ttok = request.args.get("targetToken", "").strip()
    if turl:
        return build_driver_from_spec({"url": turl, "token": ttok})
    if tid:
        return build_driver_from_spec(_resolve_target_dict(tid))
    return None


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*]+', "_", (name or "untitled").strip()).strip(" ._")
    return cleaned or "untitled"


@app.route("/")
def index():
    return send_from_directory(str(WEB_DIR), "index.html")


@app.route("/assets/templates/<path:filename>")
def serve_template_image(filename: str):
    return send_from_directory(str(TEMPLATES_DIR), filename)


@app.route("/api/schema")
def api_schema():
    return jsonify(get_schema_payload())


@app.route("/api/status")
def api_status():
    return jsonify({"running": runtime.is_running()})


@app.route("/api/flows", methods=["GET"])
def api_list_flows():
    items = []
    for p in sorted(FLOWS_DIR.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            data = json.loads(p.read_text(encoding="utf-8-sig"))
            items.append({
                "id": p.stem,
                "name": data.get("name", p.stem),
                "nodeCount": len(data.get("nodes", [])),
                "updatedAt": int(p.stat().st_mtime),
            })
        except Exception:
            continue
    return jsonify({"flows": items})


@app.route("/api/flows/<flow_id>", methods=["GET"])
def api_get_flow(flow_id: str):
    p = FLOWS_DIR / f"{_safe_filename(flow_id)}.json"
    if not p.exists():
        return jsonify({"ok": False, "error": "流程文件不存在"}), 404
    data = json.loads(p.read_text(encoding="utf-8-sig"))
    return jsonify({"ok": True, "id": p.stem, "flow": data})


@app.route("/api/flows/save", methods=["POST"])
def api_save_flow():
    payload = request.get_json(force=True) or {}
    flow_id = _safe_filename(payload.get("id") or payload.get("name") or "flow")
    flow = payload.get("flow") or payload
    flow["name"] = flow.get("name") or flow_id
    p = FLOWS_DIR / f"{flow_id}.json"
    p.write_text(json.dumps(flow, ensure_ascii=False, indent=2), encoding="utf-8")
    return jsonify({"ok": True, "id": flow_id, "path": str(p)})


@app.route("/api/flows/<flow_id>", methods=["DELETE"])
def api_delete_flow(flow_id: str):
    p = FLOWS_DIR / f"{_safe_filename(flow_id)}.json"
    if p.exists():
        p.unlink()
    return jsonify({"ok": True})


@app.route("/api/compile", methods=["POST"])
def api_compile():
    graph = request.get_json(force=True) or {}
    result = compile_graph_to_python(graph)
    return jsonify(result)


@app.route("/api/run", methods=["POST"])
def api_run():
    payload = request.get_json(force=True) or {}
    if "graph" in payload and isinstance(payload["graph"], dict):
        graph = payload["graph"]
        target = _resolve_target_dict(payload.get("target") or payload.get("targetId"))
        initial_vars = payload.get("vars") if isinstance(payload.get("vars"), dict) else None
    else:
        graph = payload
        target = None
        initial_vars = None
    driver = build_driver_from_spec(target)
    ok, msg = runtime.start(graph, driver=driver, initial_vars=initial_vars)
    return jsonify({"ok": ok, "message": msg}), (200 if ok else 409)


@app.route("/api/targets", methods=["GET"])
def api_list_targets():
    return jsonify({"ok": True, "targets": load_saved_targets()})


@app.route("/api/targets", methods=["POST"])
def api_save_target():
    payload = request.get_json(force=True) or {}
    name = (payload.get("name") or "").strip()
    url = normalize_url(str(payload.get("url") or ""))
    token = str(payload.get("token") or "").strip()
    if not url:
        return jsonify({"ok": False, "error": "请填写被控机地址，如 http://192.168.1.50:19876"}), 400
    tid = (payload.get("id") or "").strip() or f"pc_{int(time.time() * 1000)}"
    targets = load_saved_targets()
    entry = {"id": tid, "name": name or url, "url": url, "token": token}
    replaced = False
    for idx, t in enumerate(targets):
        if t.get("id") == tid:
            targets[idx] = entry
            replaced = True
            break
    if not replaced:
        targets.append(entry)
    save_targets(targets)
    return jsonify({"ok": True, "target": entry, "targets": targets})


@app.route("/api/targets/<tid>", methods=["DELETE"])
def api_delete_target(tid: str):
    targets = [t for t in load_saved_targets() if t.get("id") != tid]
    save_targets(targets)
    return jsonify({"ok": True, "targets": targets})


@app.route("/api/targets/ping", methods=["POST"])
def api_ping_target():
    payload = request.get_json(force=True) or {}
    target = _resolve_target_dict(payload.get("target") or payload.get("id") or payload)
    drv = build_driver_from_spec(target)
    if not drv:
        return jsonify({"ok": False, "error": "缺少远程主机地址"}), 400
    try:
        info = drv.ping()
        return jsonify({"ok": True, **info})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 502


@app.route("/api/runner/start", methods=["POST"])
def api_runner_start():
    """Concurrent multi-machine runner endpoint (also callable directly from FlyButter)."""
    payload = request.get_json(force=True) or {}
    graph = payload.get("graph")
    if not isinstance(graph, dict):
        fid = payload.get("flowId") or payload.get("flow")
        if not fid:
            return jsonify({"ok": False, "error": "请提供 flowId 或 graph"}), 400
        p = FLOWS_DIR / f"{_safe_filename(str(fid))}.json"
        if not p.exists():
            return jsonify({"ok": False, "error": f"流程不存在: {fid}"}), 404
        graph = json.loads(p.read_text(encoding="utf-8-sig"))
    target = _resolve_target_dict(payload.get("target") or payload.get("targetId"))
    drv = build_driver_from_spec(target)
    initial_vars = payload.get("vars") if isinstance(payload.get("vars"), dict) else None
    job_id = job_manager.start_job(graph, driver=drv, initial_vars=initial_vars)
    return jsonify({"ok": True, "jobId": job_id})


@app.route("/api/runner/jobs", methods=["GET"])
def api_runner_jobs():
    return jsonify({"ok": True, "jobs": job_manager.list_jobs()})


@app.route("/api/runner/stop/<job_id>", methods=["POST"])
def api_runner_stop(job_id: str):
    stopped = job_manager.stop_job(job_id)
    return jsonify({"ok": True, "stopped": stopped})


@app.route("/api/stop", methods=["POST"])
def api_stop():
    stopped = runtime.stop("用户点击停止按钮")
    return jsonify({"ok": True, "stopped": stopped})


@app.route("/api/events")
def api_events():
    def stream():
        q = runtime.subscribe()
        try:
            yield f"data: {json.dumps({'type': 'connected', 'running': runtime.is_running()})}\n\n"
            while True:
                try:
                    event = q.get(timeout=15)
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                except queue.Empty:
                    yield ": keepalive\n\n"
        finally:
            runtime.unsubscribe(q)

    return Response(stream(), mimetype="text/event-stream", headers={
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
    })


@app.route("/api/windows", methods=["GET"])
def api_windows():
    try:
        drv = _driver_from_query()
        wins = drv.list_open_windows() if drv else actions.list_open_windows()
        wins = [w for w in wins if "FlowScript Studio" not in w["title"]]
        return jsonify({"ok": True, "windows": wins})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc), "windows": []})


@app.route("/api/processes", methods=["GET"])
def api_processes():
    try:
        drv = _driver_from_query()
        procs = drv.list_running_processes() if drv else actions.list_running_processes()
        return jsonify({"ok": True, "processes": procs})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc), "processes": []})


@app.route("/api/file/pick_txt", methods=["POST"])
def api_pick_txt():
    tmp_fd, tmp_out_path = tempfile.mkstemp(prefix="fss_txt_", suffix=".json")
    os.close(tmp_fd)
    out_file = Path(tmp_out_path)

    if IS_FROZEN:
        cmd = [sys.executable, "--screen-tool", "pick_txt", str(APP_DIR), "--out-file", str(out_file)]
    else:
        cmd = [sys.executable, "-m", "core.screen_tools", "pick_txt", str(APP_DIR), "--out-file", str(out_file)]

    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(cmd, cwd=str(BASE_DIR), capture_output=True, text=True, timeout=120, creationflags=creationflags)
        raw = out_file.read_text(encoding="utf-8-sig").strip() if out_file.exists() else (proc.stdout or "").strip()
        data = json.loads(raw) if raw else {"cancelled": True}
        if not data.get("cancelled") and data.get("path"):
            picked = Path(data["path"]).resolve()
            try:
                rel = picked.relative_to(APP_DIR.resolve())
                data["display_path"] = str(rel).replace("\\", "/")
            except ValueError:
                data["display_path"] = str(picked)
        return jsonify({"ok": True, **data})
    except Exception as exc:
        return jsonify({"ok": False, "cancelled": True, "error": str(exc)})
    finally:
        try:
            out_file.unlink(missing_ok=True)
        except Exception:
            pass


@app.route("/api/file/open_txt", methods=["POST"])
def api_open_txt():
    payload = request.get_json(force=True) or {}
    file_path = (payload.get("file_path") or "输入内容.txt").strip() or "输入内容.txt"
    parse_mode = payload.get("parse_mode", "whole")
    p = actions.resolve_path(file_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        if parse_mode == "kv":
            sample = "# 键值对配置示例：后续节点可直接用 {{账号}}、{{密码}} 引用\n账号=your_username\n密码=your_password\n"
        elif parse_mode == "line":
            sample = "第1行要填写的内容\n第2行要填写的内容\n第3行要填写的内容\n"
        else:
            sample = "在这里写入你要自动填写的文本内容，保存后运行脚本即可生效。"
        p.write_text(sample, encoding="utf-8")
    try:
        os.startfile(str(p))
        return jsonify({"ok": True, "path": str(p), "created": True})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)})


@app.route("/api/screen/<mode>", methods=["POST"])
def api_screen_tool(mode: str):
    if mode not in ("pick_point", "pick_color", "capture_region", "capture_template"):
        return jsonify({"ok": False, "error": f"不支持的拾取模式: {mode}"}), 400

    payload = request.get_json(silent=True) or {}
    target = _resolve_target_dict(payload.get("target") or payload.get("targetId"))
    drv = build_driver_from_spec(target)

    remote_img_file: Path | None = None
    minimized = False
    if drv is not None:
        try:
            png_bytes, _, _, _, _ = drv.snap_png_bytes(None)
            img_fd, img_path = tempfile.mkstemp(prefix="fss_remote_", suffix=".png")
            os.close(img_fd)
            remote_img_file = Path(img_path)
            remote_img_file.write_bytes(png_bytes)
        except Exception as exc:
            return jsonify({"ok": False, "cancelled": True, "error": f"获取远程画面失败: {exc}"})
    elif _MAIN_WINDOW is not None:
        try:
            _MAIN_WINDOW.minimize()
            minimized = True
            time.sleep(0.18)
        except Exception:
            pass

    tmp_fd, tmp_out_path = tempfile.mkstemp(prefix="fss_pick_", suffix=".json")
    os.close(tmp_fd)
    out_file = Path(tmp_out_path)

    if IS_FROZEN:
        cmd = [sys.executable, "--screen-tool", mode]
    else:
        cmd = [sys.executable, "-m", "core.screen_tools", mode]
    if mode == "capture_template":
        cmd.append(str(TEMPLATES_DIR))
    if remote_img_file is not None:
        cmd.extend(["--image", str(remote_img_file)])
    cmd.extend(["--out-file", str(out_file)])

    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            cmd,
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            timeout=120,
            creationflags=creationflags,
        )
        raw = out_file.read_text(encoding="utf-8-sig").strip() if out_file.exists() else ""
        if not raw:
            raw = (proc.stdout or "").strip()
        data = json.loads(raw) if raw else {"cancelled": True, "error": proc.stderr.strip()}
        return jsonify({"ok": True, **data})
    except Exception as exc:
        return jsonify({"ok": False, "cancelled": True, "error": str(exc)})
    finally:
        try:
            out_file.unlink(missing_ok=True)
        except Exception:
            pass
        if remote_img_file is not None:
            try:
                remote_img_file.unlink(missing_ok=True)
            except Exception:
                pass
        if minimized and _MAIN_WINDOW is not None:
            try:
                _MAIN_WINDOW.restore()
            except Exception:
                pass


@app.route("/api/export/py", methods=["POST"])
def api_export_py():
    graph = request.get_json(force=True) or {}
    return jsonify(export_python_script(graph))


@app.route("/api/export/exe", methods=["POST"])
def api_export_exe():
    graph = request.get_json(force=True) or {}
    return jsonify(build_standalone_exe(graph))


@app.route("/api/open_exports", methods=["POST"])
def api_open_exports():
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.startfile(str(EXPORTS_DIR))
        return jsonify({"ok": True, "path": str(EXPORTS_DIR)})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)})


def _pick_free_port(preferred: int = 18765) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex(("127.0.0.1", preferred)) != 0:
            return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start_flask(port: int, host: str = "127.0.0.1") -> None:
    import logging
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    app.run(host=host, port=port, debug=False, threaded=True, use_reloader=False)


def _run_flow_headless(flow_path: str, target_url: str = "", target_token: str = "") -> int:
    p = Path(flow_path)
    if not p.is_absolute():
        p = APP_DIR / p
    if not p.exists():
        print(f"[ERROR] Flow file not found: {p}", file=sys.stderr)
        return 1
    graph = json.loads(p.read_text(encoding="utf-8-sig"))
    drv = build_driver_from_spec({"url": target_url, "token": target_token}) if target_url else None
    q = runtime.subscribe()
    ok, msg = runtime.start(graph, driver=drv)
    if not ok:
        print(f"[ERROR] {msg}", file=sys.stderr)
        return 1
    exit_code = 0
    try:
        while True:
            try:
                ev = q.get(timeout=0.5)
            except queue.Empty:
                if not runtime.is_running():
                    break
                continue
            etype = ev.get("type")
            if etype == "log":
                print(f"[{ev.get('time')}] [{ev.get('level', 'info').upper()}] {ev.get('message')}")
            elif etype == "run_end":
                if ev.get("status") == "error":
                    exit_code = 1
                break
    except KeyboardInterrupt:
        runtime.stop("KeyboardInterrupt")
    finally:
        runtime.unsubscribe(q)
    return exit_code


def main() -> None:
    global _MAIN_WINDOW
    parser = argparse.ArgumentParser(description="FlowScript Studio")
    parser.add_argument("--web", action="store_true", help="Run in browser mode instead of native desktop window")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser in --web mode")
    parser.add_argument("--host", type=str, default="127.0.0.1", help="Host to bind (use 0.0.0.0 for LAN runner API)")
    parser.add_argument("--port", type=int, default=0, help="Port to bind")
    parser.add_argument("--run-flow", type=str, default="", help="Run a saved flow JSON file headlessly and exit")
    parser.add_argument("--target", type=str, default="", help="Remote FlowAgent URL when using --run-flow")
    parser.add_argument("--token", type=str, default="", help="Remote FlowAgent token when using --run-flow")
    args = parser.parse_args()

    if args.run_flow:
        sys.exit(_run_flow_headless(args.run_flow, args.target, args.token))

    port = args.port if args.port > 0 else _pick_free_port()
    url = f"http://127.0.0.1:{port}"

    server_thread = threading.Thread(target=_start_flask, args=(port, args.host), daemon=True)
    server_thread.start()

    for _ in range(40):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.05)

    if args.web:
        print(f"FlowScript Studio running at {url}")
        if not args.no_browser:
            webbrowser.open(url)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            return

    try:
        import webview

        _MAIN_WINDOW = webview.create_window(
            "FlowScript Studio — 可视化控制脚本编译器",
            url,
            width=1440,
            height=900,
            min_size=(1060, 680),
            background_color="#0f1115",
        )
        webview.start(debug=False)
    except Exception as exc:
        print(f"原生桌面窗口启动回退到浏览器模式: {exc}")
        webbrowser.open(url)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            return


if __name__ == "__main__":
    main()
