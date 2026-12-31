"""Controller-side HTTP driver that executes actions on a remote FlowAgent / FlyLan PC.

Vision computation (OpenCV template matching & low-CPU RapidOCR) stays strictly
on the controller PC; only lightweight on-demand region snapshots and Win32
primitives travel over LAN.
"""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from core import actions
from core.paths import APP_DIR

TARGETS_FILE = APP_DIR / "targets.json"


def normalize_url(url: str) -> str:
    u = (url or "").strip().rstrip("/")
    if u and not u.startswith(("http://", "https://")):
        u = "http://" + u
    return u


class RemoteDriver:
    def __init__(self, url: str, token: str = "", name: str = "", timeout: float = 20.0) -> None:
        self.url = normalize_url(url)
        self.token = (token or "").strip()
        self.name = name or self.url
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self.token:
            h["X-Flow-Token"] = self.token
        return h

    def _request(self, method: str, path: str, payload: dict[str, Any] | None = None, timeout: float | None = None) -> dict[str, Any]:
        endpoint = f"{self.url}{path}"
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
            raise RuntimeError(f"远程主机错误 ({exc.code}): {msg}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"无法连接远程主机 {self.url}: {exc.reason}") from exc

        if out.get("ok") is False and "error" in out and path != "/agent/file":
            raise RuntimeError(str(out["error"]))
        return out

    def ping(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        res = self._request("GET", "/agent/ping", timeout=5.0)
        ms = round((time.perf_counter() - t0) * 1000, 1)
        return {**res, "latency_ms": ms}

    def snap_png_bytes(self, region: tuple[int, int, int, int] | None = None) -> tuple[bytes, int, int, int, int]:
        res = self._request("POST", "/agent/snap", {"region": list(region) if region else None})
        png_bytes = base64.b64decode(res["png_b64"])
        return png_bytes, int(res["left"]), int(res["top"]), int(res["width"]), int(res["height"])

    def capture_screen_bgr(self, region: tuple[int, int, int, int] | None = None):
        import cv2
        import numpy as np

        png_bytes, lx, ly, _, _ = self.snap_png_bytes(region)
        arr = np.frombuffer(png_bytes, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None:
            raise RuntimeError("解码远程截图 PNG 失败")
        return img, lx, ly

    def save_screenshot(self, save_path: str, region: tuple[int, int, int, int] | None = None) -> Path:
        png_bytes, _, _, _, _ = self.snap_png_bytes(region)
        out = actions.resolve_path(save_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(png_bytes)
        return out

    def mouse_move(self, x: int, y: int, duration: float = 0.2) -> None:
        self._request("POST", "/agent/input", {"action": "mouse_move", "x": x, "y": y, "duration": duration})

    def mouse_click(self, x: int | None = None, y: int | None = None, button: str = "left", clicks: int = 1, duration: float = 0.12) -> None:
        self._request("POST", "/agent/input", {
            "action": "mouse_click", "x": x, "y": y, "button": button, "clicks": clicks, "duration": duration,
        })

    def mouse_drag(self, start_x: int, start_y: int, end_x: int, end_y: int, button: str = "left", duration: float = 0.35) -> None:
        self._request("POST", "/agent/input", {
            "action": "mouse_drag", "start_x": start_x, "start_y": start_y,
            "end_x": end_x, "end_y": end_y, "button": button, "duration": duration,
        })

    def mouse_scroll(self, amount: int, x: int | None = None, y: int | None = None) -> None:
        self._request("POST", "/agent/input", {"action": "mouse_scroll", "amount": amount, "x": x, "y": y})

    def key_press(self, keys: str, presses: int = 1, interval: float = 0.05) -> None:
        self._request("POST", "/agent/input", {"action": "key_press", "keys": keys, "presses": presses, "interval": interval})

    def type_text(self, text: str, mode: str = "paste", press_enter: bool = False) -> None:
        self._request("POST", "/agent/input", {"action": "type_text", "text": text, "mode": mode, "press_enter": press_enter})

    def check_pixel(self, x: int, y: int, target_hex: str, tolerance: int = 15) -> dict[str, Any]:
        return self._request("POST", "/agent/pixel", {"x": x, "y": y, "color": target_hex, "tolerance": tolerance})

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
        # Template matching runs on controller PC; only small screenshots & clicks go over LAN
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

    def ocr_screen(self, region: tuple[int, int, int, int] | None = None, target_text: str = "", click_if_found: bool = False) -> dict[str, Any]:
        # Low-CPU RapidOCR runs on controller PC; remote PC sends only tiny region PNG
        return actions.ocr_screen(
            region=region,
            target_text=target_text,
            click_if_found=click_if_found,
            grab_fn=self.capture_screen_bgr,
            click_fn=self.mouse_click,
        )

    def list_running_processes(self) -> list[dict[str, Any]]:
        res = self._request("POST", "/agent/process", {"action": "list"})
        return res.get("processes", [])

    def check_process(self, process_name: str, match_mode: str = "exact", action_if_found: str = "none") -> dict[str, Any]:
        return self._request("POST", "/agent/process", {
            "action": "check", "process_name": process_name, "match_mode": match_mode, "action_if_found": action_if_found,
        })

    def list_open_windows(self) -> list[dict[str, Any]]:
        res = self._request("POST", "/agent/window", {"action": "list"})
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
        return self._request("POST", "/agent/window", {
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
        self._request("POST", "/agent/launch", {"target": target, "args": args})
        if wait_seconds > 0:
            actions.sleep_interruptible(wait_seconds, stop_check)

    def run_command(self, command: str, timeout: float = 15.0) -> dict[str, Any]:
        return self._request("POST", "/agent/command", {"command": command, "timeout": timeout}, timeout=timeout + 5.0)

    def clipboard_op(self, mode: str, text: str = "") -> str:
        res = self._request("POST", "/agent/clipboard", {"mode": mode, "text": text})
        return str(res.get("text", ""))

    def file_rw(self, mode: str, file_path: str, content: str = "") -> str:
        res = self._request("POST", "/agent/file", {"action": "rw", "mode": mode, "file_path": file_path, "content": content})
        return str(res.get("content", ""))

    def read_external_txt(self, file_path: str, parse_mode: str = "whole", line_index: int = 1, strip_whitespace: bool = True) -> dict[str, Any]:
        return self._request("POST", "/agent/file", {
            "action": "read_ext_txt",
            "file_path": file_path,
            "parse_mode": parse_mode,
            "line_index": line_index,
            "strip_whitespace": strip_whitespace,
        })


def load_saved_targets() -> list[dict[str, Any]]:
    if not TARGETS_FILE.exists():
        return []
    try:
        data = json.loads(TARGETS_FILE.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_targets(targets: list[dict[str, Any]]) -> None:
    TARGETS_FILE.write_text(json.dumps(targets, ensure_ascii=False, indent=2), encoding="utf-8")


def build_driver_from_spec(target: dict[str, Any] | None) -> RemoteDriver | None:
    if not target:
        return None
    url = normalize_url(str(target.get("url", "")))
    if not url:
        return None
    return RemoteDriver(url=url, token=str(target.get("token", "")), name=str(target.get("name", "")))
