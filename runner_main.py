"""FlowRunner — Standalone headless execution worker for FlyButter `flow.script`.

Runs silently in the background on a designated FlyLan Windows PC (zero GUI,
zero Flask/webview/.NET overhead). Polls FlyButter for jobs, executes OpenCV
image matching and RapidOCR locally, and drives any online FlyLan target PC
through FlyButter's `flow.script` -> `fly.lan` gateway.
"""

from __future__ import annotations

import argparse
import ctypes
import logging
import os
import signal
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

# In PyInstaller --noconsole mode on Windows, sys.stdout/stderr can be None.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

from core.flybutter_driver import build_flybutter_client, load_runner_config
from core.flybutter_runner import FlyButterRunner
from core.paths import APP_DIR
from core.version import RUNNER_VERSION

ERROR_ALREADY_EXISTS = 183


def _acquire_singleton_mutex() -> int | None:
    """Ensure only one FlowRunner instance runs at a time on this Windows host."""
    if os.name != "nt":
        return 1
    kernel32 = ctypes.windll.kernel32
    kernel32.SetLastError(0)
    for name in ("Global\\FlyLanFlowRunnerSingleton", "Local\\FlyLanFlowRunnerSingleton"):
        handle = kernel32.CreateMutexW(None, False, name)
        if not handle:
            continue
        last_err = kernel32.GetLastError()
        if last_err == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return None
        return int(handle)
    return 1


def _setup_logger(log_path: Path) -> logging.Logger:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("flowrunner")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = RotatingFileHandler(str(log_path), maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)
    try:
        if sys.stdout and not sys.stdout.closed and getattr(sys.stdout, "name", "") != os.devnull:
            sh = logging.StreamHandler(sys.stdout)
            sh.setFormatter(fmt)
            logger.addHandler(sh)
    except Exception:
        pass
    return logger


def _resolve_config_path(explicit: str) -> Path | None:
    if explicit:
        return Path(explicit)
    for cand in (APP_DIR / "runner_config.json", APP_DIR.parent / "runner_config.json"):
        if cand.exists():
            return cand
    return APP_DIR / "runner_config.json"


def _file_mtime(path: Path | None) -> float:
    if not path:
        return 0.0
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def main() -> int:
    parser = argparse.ArgumentParser(description="FlowRunner — Headless FlyButter Flow Executor")
    parser.add_argument("--config", type=str, default="", help="Path to runner_config.json")
    parser.add_argument("--server", type=str, default="", help="FlyButter flow.script gateway URL")
    parser.add_argument("--token", type=str, default="", help="FlyButter runner token")
    parser.add_argument("--runner-id", type=str, default="", help="Stable runner ID")
    parser.add_argument("--name", type=str, default="", help="Display name for this executor")
    parser.add_argument("--log-file", type=str, default="", help="Log file path")
    parser.add_argument("--allow-multi", action="store_true", help="Skip single-instance mutex check")
    parser.add_argument("--version", action="store_true", help="Print version and exit")
    parser.add_argument("--self-test", action="store_true", help="Verify OpenCV/PIL/RapidOCR runtime imports and exit")
    args = parser.parse_args()

    if args.version:
        print(f"FlowRunner {RUNNER_VERSION}")
        return 0

    if args.self_test:
        import cv2
        import numpy as np
        from PIL import Image
        from rapidocr_onnxruntime import RapidOCR

        img = np.zeros((32, 32, 3), dtype=np.uint8)
        ok_enc, buf = cv2.imencode(".png", img)
        assert ok_enc
        dec = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        assert dec is not None and dec.shape == (32, 32, 3)
        res = cv2.matchTemplate(dec, dec[4:16, 4:16], cv2.TM_CCOEFF_NORMED)
        assert res.size > 0
        _ = Image.fromarray(dec)
        ocr = RapidOCR()
        assert ocr is not None
        print(f"FlowRunner {RUNNER_VERSION} self-test OK (cv2={cv2.__version__})")
        return 0

    cfg_path = _resolve_config_path(args.config)
    default_log = (cfg_path.parent / "runner.log") if (cfg_path and args.config) else (APP_DIR / "runner.log")
    log_path = Path(args.log_file) if args.log_file else default_log
    logger = _setup_logger(log_path)

    mutex_handle = None
    if not args.allow_multi:
        mutex_handle = _acquire_singleton_mutex()
        if mutex_handle is None:
            logger.info("Another FlowRunner instance is already running; exiting.")
            return 0

    def load_client():
        cfg = load_runner_config(cfg_path if (cfg_path and cfg_path.exists()) else None)
        if args.server:
            cfg["server"] = args.server
        if args.token:
            cfg["token"] = args.token
        if args.runner_id:
            cfg["runner_id"] = args.runner_id
        if args.name:
            cfg["runner_name"] = args.name
        return build_flybutter_client(cfg), cfg

    client, cfg = load_client()
    if not client:
        logger.error("Missing FlyButter server or token. Provide runner_config.json or --server/--token.")
        return 1

    logger.info(
        "FlowRunner v%s starting (id=%s name=%s server=%s)",
        RUNNER_VERSION,
        client.runner_id,
        client.runner_name,
        client.server,
    )

    runner = FlyButterRunner(on_log=logger.info)
    ok, msg = runner.start(client)
    if not ok:
        logger.error("Failed to start runner: %s", msg)
        return 1

    stop_requested = False

    def _handle_signal(signum, _frame):
        nonlocal stop_requested
        stop_requested = True
        logger.info("Received signal %s; shutting down...", signum)
        runner.stop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handle_signal)
        except Exception:
            pass

    last_mtime = _file_mtime(cfg_path)
    last_state: tuple[bool, bool, str] | None = None

    try:
        while not stop_requested:
            st = runner.status()
            if not st["running"]:
                logger.info("Runner loop exited.")
                break

            cur_state = (bool(st["connected"]), bool(st.get("disabled")), str(st["last_error"]))
            if cur_state != last_state:
                if st["connected"] and st.get("disabled"):
                    logger.info("Connected to FlyButter (standby: another PC is currently active executor)")
                elif st["connected"]:
                    logger.info("Online and waiting for FlyButter jobs (completed=%d)", st["completed_count"])
                elif st["last_error"]:
                    logger.warning("Reconnecting: %s", st["last_error"])
                last_state = cur_state

            # Hot-reload if runner_config.json changed on disk
            cur_mtime = _file_mtime(cfg_path)
            if cur_mtime and cur_mtime != last_mtime:
                last_mtime = cur_mtime
                new_client, _ = load_client()
                if new_client:
                    logger.info("Detected updated runner_config.json; applying new connection settings")
                    runner.start(new_client)

            time.sleep(1.0)
    except KeyboardInterrupt:
        logger.info("Interrupted; stopping runner...")
        runner.stop()
    finally:
        runner.stop()
        if os.name == "nt" and isinstance(mutex_handle, int) and mutex_handle > 1:
            try:
                ctypes.windll.kernel32.CloseHandle(mutex_handle)
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
