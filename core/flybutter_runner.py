"""Background LAN Runner daemon that polls FlyButter `flow.script` for jobs
and executes them against FlyLan online PCs on this controller machine.
"""

from __future__ import annotations

import base64
import copy
import queue
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from core.flybutter_driver import FlyButterClient, FlyLanAgentDriver, build_flybutter_client, load_flybutter_config
from core.runtime import FlowRuntime


def _materialize_templates(graph: dict[str, Any], templates: dict[str, str] | None) -> tuple[dict[str, Any], Path | None]:
    """Extract base64 PNG templates into a job-scoped temp directory and remap template_path."""
    if not templates:
        return graph, None
    tmp_dir = Path(tempfile.mkdtemp(prefix="fss_job_tpl_"))
    written: dict[str, str] = {}
    for fname, b64 in templates.items():
        safe = Path(fname).name
        if not safe:
            continue
        try:
            raw = base64.b64decode(b64)
            out = tmp_dir / safe
            out.write_bytes(raw)
            written[safe] = str(out)
        except Exception:
            continue

    if not written:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return graph, None

    patched = copy.deepcopy(graph)
    for node in patched.get("nodes", []):
        params = node.get("params")
        if not isinstance(params, dict):
            continue
        tpl = str(params.get("template_path") or "").strip()
        if not tpl:
            continue
        base = Path(tpl).name
        if base in written:
            params["template_path"] = written[base]
    return patched, tmp_dir


class FlyButterRunner:
    def __init__(self, on_log: Any = None) -> None:
        self._lock = threading.Lock()
        self._running = False
        self._connected = False
        self._disabled = False
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._client: FlyButterClient | None = None
        self._active_runtimes: dict[str, FlowRuntime] = {}
        self._last_error = ""
        self._last_poll_at = 0.0
        self._completed_count = 0
        self._on_log = on_log

    def _emit_log(self, msg: str) -> None:
        if callable(self._on_log):
            try:
                self._on_log(msg)
            except Exception:
                pass

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self._running,
                "connected": self._connected,
                "disabled": self._disabled,
                "last_error": self._last_error,
                "last_poll_at": int(self._last_poll_at * 1000) if self._last_poll_at else 0,
                "active_count": len(self._active_runtimes),
                "active_job_ids": list(self._active_runtimes.keys()),
                "completed_count": self._completed_count,
            }

    def start(self, client: FlyButterClient | None = None) -> tuple[bool, str]:
        c = client or build_flybutter_client()
        if not c:
            return False, "请先填写 FlyButter 接口地址和执行器令牌"
        with self._lock:
            if self._running:
                self._client = c
                return True, "副机执行器已在运行"
            self._client = c
            self._running = True
            self._connected = False
            self._last_error = ""
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._poll_loop, daemon=True, name="FlyButterRunner")
            self._thread.start()
        return True, "副机执行器已启动"

    def stop(self) -> bool:
        with self._lock:
            if not self._running:
                return False
            self._running = False
            self._connected = False
            self._stop_event.set()
            active = list(self._active_runtimes.values())
        for rt in active:
            try:
                rt.stop("副机执行器已停止")
            except Exception:
                pass
        return True

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                client = self._client
            if not client:
                break
            try:
                res = client.poll(timeout=18.0)
                disabled = bool(res.get("disabled"))
                with self._lock:
                    self._connected = True
                    self._disabled = disabled
                    self._last_error = ""
                    self._last_poll_at = time.time()

                for stop_id in res.get("stopIds") or []:
                    with self._lock:
                        rt = self._active_runtimes.get(stop_id)
                    if rt:
                        self._emit_log(f"Stopping job {stop_id} on FlyButter request")
                        rt.stop("FlyButter 控制台请求停止")

                if res.get("selfStop"):
                    self._emit_log("Received selfStop from FlyButter; shutting down runner")
                    self.stop()
                    break

                if disabled:
                    self._stop_event.wait(12.0)
                    continue

                for claimed in res.get("jobs") or []:
                    self._spawn_job(client, claimed)
            except Exception as exc:
                with self._lock:
                    self._connected = False
                    self._last_error = str(exc)
                self._emit_log(f"Poll error: {exc}")
                # Backoff cleanly on network error while staying interruptible
                self._stop_event.wait(3.0)

        with self._lock:
            self._running = False
            self._connected = False

    def _spawn_job(self, client: FlyButterClient, claimed: dict[str, Any]) -> None:
        job = claimed.get("job") or {}
        job_id = str(job.get("id") or "")
        if not job_id:
            return
        with self._lock:
            if job_id in self._active_runtimes:
                return

        t = threading.Thread(
            target=self._run_job,
            args=(client, claimed),
            daemon=True,
            name=f"FBJob-{job_id}",
        )
        self._emit_log(f"Starting job {job_id} ({job.get('flowName') or ''}) on {job.get('agentName') or job.get('agentId') or ''}")
        t.start()

    def _run_job(self, client: FlyButterClient, claimed: dict[str, Any]) -> None:
        job = claimed.get("job") or {}
        job_id = str(job.get("id") or "")
        agent_id = str(job.get("agentId") or "")
        agent_name = str(job.get("agentName") or agent_id)
        graph = claimed.get("graph") or {}
        templates = claimed.get("templates") or {}
        initial_vars = job.get("vars") if isinstance(job.get("vars"), dict) else {}

        patched_graph, tmp_dir = _materialize_templates(graph, templates)
        rt = FlowRuntime(enable_hotkey=False)
        q = rt.subscribe()

        with self._lock:
            self._active_runtimes[job_id] = rt

        driver = FlyLanAgentDriver(client, agent_id=agent_id, agent_name=agent_name)
        final_status = "completed"
        final_err = ""
        latest_vars: dict[str, Any] = dict(initial_vars)

        try:
            ok, msg = rt.start(patched_graph, driver=driver, initial_vars=initial_vars)
            if not ok:
                client.send_job_event(job_id, "run_end", status="error", error=msg)
                return

            while True:
                try:
                    ev = q.get(timeout=0.5)
                except queue.Empty:
                    if not rt.is_running():
                        break
                    continue

                etype = ev.get("type")
                if etype == "log":
                    lvl = str(ev.get("level") or "info")
                    msg_txt = str(ev.get("message") or "")
                    if lvl == "error":
                        final_err = msg_txt
                    try:
                        client.send_job_event(job_id, "log", level=lvl, message=msg_txt)
                    except Exception:
                        pass
                elif etype == "vars_update":
                    latest_vars = ev.get("vars") or {}
                    try:
                        client.send_job_event(job_id, "vars_update", vars_out=latest_vars)
                    except Exception:
                        pass
                elif etype == "run_end":
                    final_status = str(ev.get("status") or "completed")
                    try:
                        client.send_job_event(
                            job_id,
                            "run_end",
                            status=final_status,
                            error=final_err if final_status == "error" else "",
                            vars_out=latest_vars,
                        )
                    except Exception:
                        pass
                    break
        except Exception as exc:
            try:
                client.send_job_event(job_id, "run_end", status="error", error=str(exc), vars_out=latest_vars)
            except Exception:
                pass
        finally:
            rt.unsubscribe(q)
            with self._lock:
                self._active_runtimes.pop(job_id, None)
                self._completed_count += 1
            if tmp_dir is not None:
                shutil.rmtree(tmp_dir, ignore_errors=True)


def run_forever_cli(server: str = "", token: str = "", name: str = "") -> int:
    cfg = load_flybutter_config()
    if server:
        cfg["server"] = server
    if token:
        cfg["token"] = token
    if name:
        cfg["runner_name"] = name
    client = build_flybutter_client(cfg)
    if not client:
        print("[ERROR] Missing FlyButter server or token. Pass --fb-server and --fb-token or save via FlowScript Studio UI.")
        return 1
    print(f"[FlowScript Runner] Connecting to {client.server} as '{client.runner_name}' ({client.runner_id}) ...")
    runner = FlyButterRunner()
    ok, msg = runner.start(client)
    if not ok:
        print(f"[ERROR] {msg}")
        return 1
    last_state: tuple[bool, str] | None = None
    try:
        while True:
            st = runner.status()
            cur = (st["connected"], st["last_error"])
            if cur != last_state:
                if st["connected"]:
                    print(f"[FlowScript Runner] Online and waiting for FlyButter jobs (completed={st['completed_count']})")
                elif st["last_error"]:
                    print(f"[FlowScript Runner] Reconnecting: {st['last_error']}")
                last_state = cur
            time.sleep(1.0)
    except KeyboardInterrupt:
        print("\n[FlowScript Runner] Shutting down...")
        runner.stop()
        return 0
