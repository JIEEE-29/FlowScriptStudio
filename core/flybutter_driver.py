"""FlyButter + FlyLan bridge client & remote driver for FlowScript Studio.

Connects a controller PC (or LAN Runner) to the FlyButter `flow.script` plugin
using just the FlyButter plugin URL and runner token — no manual LAN IPs and no
extra agent binary required on controlled PCs (all primitives execute through
the existing FlyLan Windows service, while OpenCV/OCR stays strictly on the
controller PC).
"""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from core import actions
from core.paths import APP_DIR, TEMPLATES_DIR
from core.version import RUNNER_VERSION

FLYBUTTER_CONFIG_FILE = APP_DIR / "flybutter.json"

_BUILTIN_VARS = {"last_x", "last_y", "last_text", "last_window", "clipboard"}
_VAR_PATTERN = re.compile(r"\{\{\s*([a-zA-Z0-9_\u4e00-\u9fa5]+)\s*\}\}")


def normalize_flybutter_server(url: str) -> str:
    u = (url or "").strip().rstrip("/")
    if not u:
        return ""
    if not u.startswith(("http://", "https://")):
        u = "http://" + u
    parsed = urllib.parse.urlparse(u)
    if not parsed.path or parsed.path == "/":
        u = u + "/p/flow.script"
    return u


def load_flybutter_config() -> dict[str, Any]:
    default_cfg: dict[str, Any] = {
        "server": "",
        "token": "",
        "runner_id": f"runner_{secrets.token_hex(4)}",
        "runner_name": socket.gethostname() or "LAN副机",
        "auto_runner": False,
    }
    if not FLYBUTTER_CONFIG_FILE.exists():
        return default_cfg
    try:
        raw = json.loads(FLYBUTTER_CONFIG_FILE.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            return default_cfg
        cfg = {**default_cfg, **raw}
        if not cfg.get("runner_id"):
            cfg["runner_id"] = default_cfg["runner_id"]
        if not cfg.get("runner_name"):
            cfg["runner_name"] = default_cfg["runner_name"]
        return cfg
    except Exception:
        return default_cfg


def save_flybutter_config(cfg: dict[str, Any]) -> dict[str, Any]:
    cur = load_flybutter_config()
    merged = {
        "server": normalize_flybutter_server(str(cfg.get("server", cur["server"]))),
        "token": str(cfg.get("token", cur["token"])).strip(),
        "runner_id": str(cfg.get("runner_id", cur["runner_id"])).strip() or cur["runner_id"],
        "runner_name": str(cfg.get("runner_name", cur["runner_name"])).strip() or cur["runner_name"],
        "auto_runner": bool(cfg.get("auto_runner", cur["auto_runner"])),
    }
    FLYBUTTER_CONFIG_FILE.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    return merged


def extract_flow_params(graph: dict[str, Any]) -> list[dict[str, str]]:
    """Scan node parameters for external {{var}} placeholders to prefill FlyButter param forms."""
    produced: set[str] = set(_BUILTIN_VARS)
    for node in graph.get("nodes", []):
        ntype = node.get("type")
        p = node.get("params") or {}
        if ntype in ("set_var", "read_external_txt", "file_rw", "clipboard_op", "run_command"):
            vn = str(p.get("var_name") or p.get("save_var") or "").strip()
            if vn:
                produced.add(vn)
        elif ntype in ("loop_count", "loop_while"):
            iv = str(p.get("index_var") or "i").strip()
            if iv:
                produced.add(iv)
        elif ntype == "find_image":
            pre = str(p.get("save_var") or "img").strip() or "img"
            produced.update({f"{pre}_x", f"{pre}_y"})
        elif ntype == "ocr_screen":
            sv = str(p.get("save_var") or "ocr_text").strip() or "ocr_text"
            produced.update({sv, f"{sv}_x", f"{sv}_y"})
        elif ntype == "check_process":
            sv = str(p.get("save_var") or "").strip()
            if sv:
                produced.add(sv)

    found: list[str] = []
    seen: set[str] = set()

    def walk(val: Any) -> None:
        if isinstance(val, str):
            for m in _VAR_PATTERN.finditer(val):
                key = m.group(1)
                if key not in produced and key not in seen:
                    seen.add(key)
                    found.append(key)
        elif isinstance(val, list):
            for item in val:
                walk(item)
        elif isinstance(val, dict):
            for v in val.values():
                walk(v)

    for node in graph.get("nodes", []):
        walk(node.get("params", {}))

    return [{"key": k, "label": k, "default": "", "placeholder": ""} for k in found]


def collect_flow_templates(graph: dict[str, Any]) -> dict[str, str]:
    """Read template images referenced by find_image nodes and base64-encode them."""
    templates: dict[str, str] = {}
    for node in graph.get("nodes", []):
        params = node.get("params") or {}
        tpl = str(params.get("template_path") or "").strip()
        if not tpl:
            continue
        p = Path(tpl)
        candidates = [p] if p.is_absolute() else [APP_DIR / tpl, TEMPLATES_DIR / p.name]
        for cand in candidates:
            if cand.exists() and cand.is_file():
                try:
                    raw = cand.read_bytes()
                    if len(raw) <= 6 * 1024 * 1024:
                        templates[cand.name] = base64.b64encode(raw).decode("ascii")
                except Exception:
                    pass
                break
    return templates


def build_flow_package(
    graph: dict[str, Any],
    name: str = "",
    description: str = "",
    params: list[dict[str, str]] | None = None,
    templates: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Build a self-contained single-file JSON flow bundle for FlyButter upload."""
    flow_name = (name or graph.get("name") or "未命名流程").strip()
    clean_graph = dict(graph)
    clean_graph["name"] = flow_name
    return {
        "format": "flowscript-bundle",
        "schemaVersion": 1,
        "name": flow_name,
        "description": (description or "").strip(),
        "params": params if params is not None else extract_flow_params(clean_graph),
        "templates": templates if templates is not None else collect_flow_templates(clean_graph),
        "graph": clean_graph,
    }


def load_runner_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Load headless FlowRunner configuration from file and environment overrides."""
    default_cfg: dict[str, Any] = {
        "server": "",
        "token": "",
        "runner_id": "",
        "runner_name": socket.gethostname() or "LAN副机",
    }
    candidates: list[Path] = []
    if config_path:
        candidates.append(Path(config_path))
    else:
        candidates.extend([
            APP_DIR / "runner_config.json",
            APP_DIR.parent / "runner_config.json",
            FLYBUTTER_CONFIG_FILE,
        ])
    loaded: dict[str, Any] = {}
    for cand in candidates:
        if cand.exists() and cand.is_file():
            try:
                raw = json.loads(cand.read_text(encoding="utf-8-sig"))
                if isinstance(raw, dict):
                    loaded = raw
                    break
            except Exception:
                continue

    cfg = {**default_cfg, **loaded}
    if os.environ.get("FLOWRUNNER_SERVER"):
        cfg["server"] = os.environ["FLOWRUNNER_SERVER"]
    if os.environ.get("FLOWRUNNER_TOKEN"):
        cfg["token"] = os.environ["FLOWRUNNER_TOKEN"]
    if os.environ.get("FLOWRUNNER_ID"):
        cfg["runner_id"] = os.environ["FLOWRUNNER_ID"]
    if os.environ.get("FLOWRUNNER_NAME"):
        cfg["runner_name"] = os.environ["FLOWRUNNER_NAME"]

    cfg["server"] = normalize_flybutter_server(str(cfg.get("server") or ""))
    cfg["token"] = str(cfg.get("token") or "").strip()
    cfg["runner_id"] = str(cfg.get("runner_id") or "").strip() or f"runner_{secrets.token_hex(4)}"
    cfg["runner_name"] = str(cfg.get("runner_name") or "").strip() or socket.gethostname() or "LAN副机"
    return cfg


class FlyButterClient:
    def __init__(
        self,
        server: str,
        token: str,
        runner_id: str = "",
        runner_name: str = "",
        timeout: float = 20.0,
        runner_version: str = RUNNER_VERSION,
    ) -> None:
        self.server = normalize_flybutter_server(server)
        self.token = (token or "").strip()
        self.runner_id = (runner_id or "").strip() or f"runner_{secrets.token_hex(4)}"
        self.runner_name = (runner_name or "").strip() or socket.gethostname() or "LAN副机"
        self.hostname = socket.gethostname() or ""
        self.runner_version = (runner_version or RUNNER_VERSION).strip()
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self.token:
            h["X-Flow-Token"] = self.token
            h["Authorization"] = f"Bearer {self.token}"
        return h

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        if not self.server:
            raise RuntimeError("尚未配置 FlyButter 接口地址")
        endpoint = f"{self.server}{path}"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(endpoint, data=data, headers=self._headers(), method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read().decode("utf-8-sig")
                out = json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            try:
                err_obj = json.loads(body)
                msg = err_obj.get("error", body)
            except Exception:
                msg = body or str(exc)
            if exc.code == 401:
                raise RuntimeError("FlyButter 执行器令牌无效，请检查是否已重置") from exc
            raise RuntimeError(f"FlyButter 网关错误 ({exc.code}): {msg}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"无法连接 FlyButter 中心 ({self.server}): {exc.reason}") from exc

        if isinstance(out, dict) and out.get("ok") is False and "error" in out:
            raise RuntimeError(str(out["error"]))
        return out if isinstance(out, dict) else {"ok": True, "data": out}

    def _runner_qs(self) -> str:
        return urllib.parse.urlencode({
            "runnerId": self.runner_id,
            "name": self.runner_name,
            "hostname": self.hostname,
            "version": self.runner_version,
        })

    def ping(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        res = self._request("GET", f"/api/runner/ping?{self._runner_qs()}", timeout=6.0)
        ms = round((time.perf_counter() - t0) * 1000, 1)
        return {**res, "latency_ms": ms}

    def list_agents(self) -> list[dict[str, Any]]:
        res = self._request("GET", "/api/runner/agents", timeout=6.0)
        agents = res.get("agents")
        return agents if isinstance(agents, list) else []

    def list_flows(self) -> list[dict[str, Any]]:
        res = self._request("GET", "/api/runner/flows", timeout=8.0)
        flows = res.get("flows")
        return flows if isinstance(flows, list) else []

    def upload_flow(
        self,
        graph: dict[str, Any],
        name: str = "",
        description: str = "",
        flow_id: str = "",
        params: list[dict[str, str]] | None = None,
        templates: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": flow_id,
            "name": (name or graph.get("name") or "未命名流程").strip(),
            "description": description.strip(),
            "graph": graph,
            "params": params if params is not None else extract_flow_params(graph),
            "templates": templates if templates is not None else collect_flow_templates(graph),
        }
        return self._request("POST", "/api/runner/flows", payload, timeout=25.0)

    def poll(self, timeout: float = 18.0) -> dict[str, Any]:
        return self._request("GET", f"/api/runner/poll?{self._runner_qs()}", timeout=timeout)

    def send_job_event(
        self,
        job_id: str,
        event_type: str,
        level: str = "info",
        message: str = "",
        status: str = "",
        error: str = "",
        vars_out: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"type": event_type}
        if level:
            payload["level"] = level
        if message:
            payload["message"] = message
        if status:
            payload["status"] = status
        if error:
            payload["error"] = error
        if vars_out is not None:
            payload["varsOut"] = vars_out
        return self._request(
            "POST",
            f"/api/runner/job/{urllib.parse.quote(job_id, safe='')}/event",
            payload,
            timeout=8.0,
        )

    def exec_agent(
        self,
        agent_id: str,
        action: str,
        params: dict[str, Any] | None = None,
        timeout: float = 35.0,
    ) -> dict[str, Any]:
        path = f"/api/runner/agent/{urllib.parse.quote(agent_id, safe='')}/exec"
        return self._request("POST", path, {"action": action, "params": params or {}}, timeout=timeout)


class FlyLanAgentDriver:
    """Driver backed by a FlyLan agent via FlyButter `flow.script` gateway.

    Implements the exact same interface as RemoteDriver: OpenCV template
    matching and RapidOCR run locally on the controller PC, while lightweight
    Win32 primitives execute on the controlled PC's existing FlyLan service.
    """

    def __init__(self, client: FlyButterClient, agent_id: str, agent_name: str = "") -> None:
        self.client = client
        self.agent_id = agent_id
        self.name = f"FlyLan: {agent_name or agent_id}"

    def _exec(self, action: str, params: dict[str, Any] | None = None, timeout: float = 35.0) -> dict[str, Any]:
        return self.client.exec_agent(self.agent_id, action, params or {}, timeout=timeout)

    def ping(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        res = self._exec("ping", {}, timeout=8.0)
        ms = round((time.perf_counter() - t0) * 1000, 1)
        return {**res, "latency_ms": ms}

    def snap_png_bytes(self, region: tuple[int, int, int, int] | None = None) -> tuple[bytes, int, int, int, int]:
        res = self._exec("snap", {"region": list(region) if region else None})
        png_bytes = base64.b64decode(res["png_b64"])
        return png_bytes, int(res["left"]), int(res["top"]), int(res["width"]), int(res["height"])

    def capture_screen_bgr(self, region: tuple[int, int, int, int] | None = None):
        import cv2
        import numpy as np

        png_bytes, lx, ly, _, _ = self.snap_png_bytes(region)
        arr = np.frombuffer(png_bytes, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None:
            raise RuntimeError("解码 FlyLan 远程截图 PNG 失败")
        return img, lx, ly

    def save_screenshot(self, save_path: str, region: tuple[int, int, int, int] | None = None) -> Path:
        png_bytes, _, _, _, _ = self.snap_png_bytes(region)
        out = actions.resolve_path(save_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(png_bytes)
        return out

    def mouse_move(self, x: int, y: int, duration: float = 0.2) -> None:
        self._exec("input", {"action": "mouse_move", "x": x, "y": y, "duration": duration})

    def mouse_click(
        self,
        x: int | None = None,
        y: int | None = None,
        button: str = "left",
        clicks: int = 1,
        duration: float = 0.12,
    ) -> None:
        self._exec("input", {
            "action": "mouse_click",
            "x": x,
            "y": y,
            "button": button,
            "clicks": clicks,
            "duration": duration,
        })

    def mouse_drag(
        self,
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        button: str = "left",
        duration: float = 0.35,
    ) -> None:
        self._exec("input", {
            "action": "mouse_drag",
            "start_x": start_x,
            "start_y": start_y,
            "end_x": end_x,
            "end_y": end_y,
            "button": button,
            "duration": duration,
        })

    def mouse_scroll(self, amount: int, x: int | None = None, y: int | None = None) -> None:
        self._exec("input", {"action": "mouse_scroll", "amount": amount, "x": x, "y": y})

    def key_press(self, keys: str, presses: int = 1, interval: float = 0.05) -> None:
        self._exec("input", {"action": "key_press", "keys": keys, "presses": presses, "interval": interval})

    def type_text(self, text: str, mode: str = "paste", press_enter: bool = False) -> None:
        self._exec("input", {"action": "type_text", "text": text, "mode": mode, "press_enter": press_enter})

    def check_pixel(self, x: int, y: int, target_hex: str, tolerance: int = 15) -> dict[str, Any]:
        return self._exec("pixel", {"x": x, "y": y, "color": target_hex, "tolerance": tolerance})

    def find_image(
        self,
        template_path: str,
        confidence: float = 0.85,
        timeout: float = 3.0,
        region: tuple[int, int, int, int] | None = None,
        click_action: str = "left",
        offset_x: int = 0,
        offset_y: int = 0,
        stop_check=None,
    ) -> dict[str, Any]:
        return actions.find_image(
            template_path=template_path,
            confidence=confidence,
            timeout=timeout,
            region=region,
            click_action=click_action,
            offset_x=offset_x,
            offset_y=offset_y,
            stop_check=stop_check,
            grab_fn=self.capture_screen_bgr,
            click_fn=self.mouse_click,
            move_fn=self.mouse_move,
        )

    def ocr_screen(
        self,
        region: tuple[int, int, int, int] | None = None,
        target_text: str = "",
        click_if_found: bool = False,
    ) -> dict[str, Any]:
        return actions.ocr_screen(
            region=region,
            target_text=target_text,
            click_if_found=click_if_found,
            grab_fn=self.capture_screen_bgr,
            click_fn=self.mouse_click,
        )

    def list_running_processes(self) -> list[dict[str, Any]]:
        res = self._exec("process", {"action": "list"})
        return res.get("processes", [])

    def check_process(self, process_name: str, match_mode: str = "exact", action_if_found: str = "none") -> dict[str, Any]:
        return self._exec("process", {
            "action": "check",
            "process_name": process_name,
            "match_mode": match_mode,
            "action_if_found": action_if_found,
        })

    def list_open_windows(self) -> list[dict[str, Any]]:
        res = self._exec("window", {"action": "list"})
        return res.get("windows", [])

    def window_control(
        self,
        title_keyword: str,
        action: str = "activate",
        x: int | None = None,
        y: int | None = None,
        width: int | None = None,
        height: int | None = None,
        match_by: str = "title",
    ) -> dict[str, Any]:
        return self._exec("window", {
            "action": "control",
            "title_keyword": title_keyword,
            "win_action": action,
            "match_by": match_by,
            "x": x,
            "y": y,
            "width": width,
            "height": height,
        })

    def launch_app(self, target: str, args: str = "", wait_seconds: float = 1.0, stop_check=None) -> None:
        self._exec("launch", {"target": target, "args": args})
        if wait_seconds > 0:
            actions.sleep_interruptible(wait_seconds, stop_check)

    def run_command(self, command: str, timeout: float = 15.0) -> dict[str, Any]:
        return self._exec("command", {"command": command, "timeout": timeout}, timeout=timeout + 8.0)

    def clipboard_op(self, mode: str, text: str = "") -> str:
        res = self._exec("clipboard", {"mode": mode, "text": text})
        return str(res.get("text", ""))

    def file_rw(self, mode: str, file_path: str, content: str = "") -> str:
        res = self._exec("file", {"action": "rw", "mode": mode, "file_path": file_path, "content": content})
        return str(res.get("content", ""))

    def read_external_txt(
        self,
        file_path: str,
        parse_mode: str = "whole",
        line_index: int = 1,
        strip_whitespace: bool = True,
    ) -> dict[str, Any]:
        return self._exec("file", {
            "action": "read_ext_txt",
            "file_path": file_path,
            "parse_mode": parse_mode,
            "line_index": line_index,
            "strip_whitespace": strip_whitespace,
        })


def build_flybutter_client(cfg: dict[str, Any] | None = None) -> FlyButterClient | None:
    c = cfg or load_flybutter_config()
    srv = normalize_flybutter_server(str(c.get("server") or ""))
    tok = str(c.get("token") or "").strip()
    if not srv or not tok:
        return None
    return FlyButterClient(
        server=srv,
        token=tok,
        runner_id=str(c.get("runner_id") or ""),
        runner_name=str(c.get("runner_name") or ""),
    )
