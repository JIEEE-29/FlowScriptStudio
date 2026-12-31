"""Live graph execution engine with SSE telemetry and global F10 emergency stop."""

from __future__ import annotations

import queue
import threading
import time
from collections import defaultdict
from datetime import datetime
from typing import Any

from core import actions
from core.schema import NODE_SCHEMAS


class _BreakLoop(Exception):
    """Internal control-flow signal raised by break_loop node."""


class FlowRuntime:
    def __init__(self, enable_hotkey: bool = True) -> None:
        self._lock = threading.Lock()
        self._running = False
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._subscribers: list[queue.Queue] = []
        self._hotkey_listener = None
        if enable_hotkey:
            self._start_global_hotkey()

    def _start_global_hotkey(self) -> None:
        try:
            from pynput import keyboard

            def on_press(key):
                if key == keyboard.Key.f10 and self.is_running():
                    self.stop(reason="全局热键 F10 触发急停")

            self._hotkey_listener = keyboard.Listener(on_press=on_press)
            self._hotkey_listener.daemon = True
            self._hotkey_listener.start()
        except Exception:
            self._hotkey_listener = None

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=200)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def _emit(self, event_type: str, data: dict[str, Any]) -> None:
        payload = {
            "type": event_type,
            "time": datetime.now().strftime("%H:%M:%S"),
            **data,
        }
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(payload)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(payload)
                except Exception:
                    pass

    def _log(self, message: str, level: str = "info", node_id: str | None = None) -> None:
        self._emit("log", {"message": message, "level": level, "nodeId": node_id})

    def start(
        self,
        graph: dict[str, Any],
        driver: Any = None,
        initial_vars: dict[str, Any] | None = None,
    ) -> tuple[bool, str]:
        with self._lock:
            if self._running:
                return False, "已有流程正在运行，请先停止"
            self._running = True
            self._stop_event.clear()

        self._thread = threading.Thread(
            target=self._run_worker,
            args=(graph, driver, dict(initial_vars or {})),
            daemon=True,
        )
        self._thread.start()
        return True, "开始执行"

    def stop(self, reason: str = "用户手动停止") -> bool:
        if not self.is_running():
            return False
        self._stop_event.set()
        self._log(reason, level="warn")
        return True

    def _stop_check(self) -> bool:
        return self._stop_event.is_set()

    def _run_worker(self, graph: dict[str, Any], driver: Any = None, initial_vars: dict[str, Any] | None = None) -> None:
        drv = driver or actions
        ctx: dict[str, Any] = dict(initial_vars or {})
        target_label = getattr(driver, "name", None) or "本机"
        nodes = {n["id"]: n for n in graph.get("nodes", [])}
        out_map: dict[str, dict[str, str]] = defaultdict(dict)
        edge_meta: dict[tuple[str, str], dict[str, Any]] = {}
        for e in graph.get("edges", []):
            src, dst = e.get("from"), e.get("to")
            port = e.get("fromPort", "out")
            if src in nodes and dst in nodes:
                out_map[src][port] = dst
                edge_meta[(src, port)] = e

        start_nodes = [n for n in nodes.values() if n.get("type") == "start"]
        self._emit("run_start", {"flowName": graph.get("name", "未命名流程"), "target": target_label})
        if ctx:
            self._emit("vars_update", {"vars": dict(ctx)})

        if not start_nodes:
            self._log("未找到「开始」节点，无法启动", level="error")
            self._finish("error")
            return

        start_node = start_nodes[0]
        if driver is None:
            try:
                import pyautogui
                pyautogui.FAILSAFE = bool(start_node.get("params", {}).get("fail_safe", True))
            except Exception:
                pass

        self._log(f"流程开始执行（目标: {target_label}，随时按 F10 可紧急停止）", level="info")
        steps_executed = 0
        max_steps = 100000
        retry_counts: dict[str, int] = {}

        def exec_chain(nid: str | None) -> None:
            nonlocal steps_executed
            cur = nid
            while cur:
                actions.check_stop(self._stop_check)
                steps_executed += 1
                if steps_executed > max_steps:
                    raise RuntimeError(f"执行步数超过上限 ({max_steps})，已自动中止以防死循环")

                node = nodes.get(cur)
                if not node:
                    return

                ntype = node["type"]
                p = node.get("params", {})
                title = node.get("label") or NODE_SCHEMAS.get(ntype, {}).get("title", ntype)
                outs = out_map.get(cur, {})

                self._emit("node_start", {"nodeId": cur, "title": title})
                t0 = time.perf_counter()

                try:
                    if ntype == "loop_count":
                        cnt = int(actions.parse_number(p.get("count", 3), ctx, 0))
                        idx_var = (p.get("index_var") or "loop_i").strip() or "loop_i"
                        interval = actions.parse_number(p.get("interval", 0.2), ctx, 0.2)
                        self._log(f"[{title}] 计划循环 {cnt} 次", level="info", node_id=cur)
                        for i in range(1, max(0, cnt) + 1):
                            actions.check_stop(self._stop_check)
                            ctx[idx_var] = i
                            self._emit("vars_update", {"vars": dict(ctx)})
                            if "body" in outs:
                                try:
                                    exec_chain(outs["body"])
                                except _BreakLoop:
                                    break
                            if interval > 0 and i < cnt:
                                actions.sleep_interruptible(interval, self._stop_check)
                        elapsed = int((time.perf_counter() - t0) * 1000)
                        self._emit("node_done", {"nodeId": cur, "ms": elapsed, "branch": "done"})
                        cur = outs.get("done")
                        continue

                    if ntype == "loop_while":
                        op = p.get("operator", "<=")
                        left_raw = p.get("left", "")
                        right_raw = p.get("right", "")
                        idx_var = (p.get("index_var") or "while_i").strip() or "while_i"
                        interval = actions.parse_number(p.get("interval", 0.3), ctx, 0.3)
                        max_iter = int(actions.parse_number(p.get("max_iterations", 0), ctx, 0))
                        ctx.setdefault(idx_var, 1)
                        rounds = 0
                        while True:
                            actions.check_stop(self._stop_check)
                            cond_ok = True if op == "always" else actions.evaluate_condition(left_raw, op, right_raw, ctx)
                            if not cond_ok:
                                break
                            rounds += 1
                            if max_iter > 0 and rounds > max_iter:
                                self._log(f"[{title}] 达到最大循环上限 ({max_iter} 次)，结束循环", level="warn", node_id=cur)
                                break
                            ctx[idx_var] = rounds
                            self._emit("vars_update", {"vars": dict(ctx)})
                            if "body" in outs:
                                try:
                                    exec_chain(outs["body"])
                                except _BreakLoop:
                                    break
                            if interval > 0:
                                actions.sleep_interruptible(interval, self._stop_check)
                        elapsed = int((time.perf_counter() - t0) * 1000)
                        self._log(f"[{title}] 共执行 {rounds} 轮", level="info", node_id=cur)
                        self._emit("node_done", {"nodeId": cur, "ms": elapsed, "branch": "done"})
                        cur = outs.get("done")
                        continue

                    if ntype == "break_loop":
                        reason = actions.render_template(p.get("reason", ""), ctx).strip()
                        elapsed = int((time.perf_counter() - t0) * 1000)
                        self._log(f"[{title}] {reason or '跳出当前循环'}", level="info", node_id=cur)
                        self._emit("node_done", {"nodeId": cur, "ms": elapsed, "branch": "out"})
                        raise _BreakLoop()

                    branch, detail = self._execute_single_node(node, ctx, drv)
                    elapsed = int((time.perf_counter() - t0) * 1000)
                    if detail:
                        self._log(f"[{title}] {detail}", level="info", node_id=cur)
                    self._emit("vars_update", {"vars": dict(ctx)})
                    self._emit("node_done", {"nodeId": cur, "ms": elapsed, "branch": branch})
                    nxt = outs.get(branch)
                    if nxt == cur:
                        edge_cfg = edge_meta.get((cur, branch), {})
                        try:
                            r_delay = max(0.05, float(edge_cfg.get("retryDelay", 0.5)))
                        except (TypeError, ValueError):
                            r_delay = 0.5
                        try:
                            r_max = int(float(edge_cfg.get("maxRetries", 0)))
                        except (TypeError, ValueError):
                            r_max = 0
                        rc = retry_counts.get(cur, 0) + 1
                        if r_max > 0 and rc > r_max:
                            self._log(f"[{title}] 自循环重试已达上限 ({r_max} 次)，停止等待", level="warn", node_id=cur)
                            retry_counts.pop(cur, None)
                            cur = None
                            continue
                        retry_counts[cur] = rc
                        limit_txt = f"/{r_max}" if r_max > 0 else ""
                        self._log(f"[{title}] 等待 {r_delay:g}s 后进行第 {rc}{limit_txt} 次重试...", level="info", node_id=cur)
                        actions.sleep_interruptible(r_delay, self._stop_check)
                    else:
                        retry_counts.pop(cur, None)
                    cur = nxt

                except (actions.StopRequested, _BreakLoop):
                    raise
                except Exception as exc:
                    self._emit("node_error", {"nodeId": cur, "error": str(exc)})
                    self._log(f"[{title}] 执行失败: {exc}", level="error", node_id=cur)
                    raise

        try:
            exec_chain(start_node["id"])
            self._log(f"流程执行完成（共执行 {steps_executed} 个节点）", level="success")
            self._finish("completed")
        except _BreakLoop:
            self._log("流程通过跳出循环提前结束", level="info")
            self._finish("completed")
        except actions.StopRequested:
            self._log("流程已停止", level="warn")
            self._finish("stopped")
        except Exception:
            self._finish("error")

    def _finish(self, status: str) -> None:
        with self._lock:
            self._running = False
        self._emit("run_end", {"status": status})

    def _execute_single_node(self, node: dict[str, Any], ctx: dict[str, Any], drv: Any = actions) -> tuple[str, str]:
        ntype = node["type"]
        p = node.get("params", {})

        if ntype == "start":
            d = actions.parse_number(p.get("delay_before", 0.5), ctx, 0.5)
            if d > 0:
                actions.sleep_interruptible(d, self._stop_check)
            return "out", f"等待 {d:.2f}s 后启动" if d > 0 else "已启动"

        if ntype == "delay":
            sec = actions.parse_number(p.get("seconds", 1.0), ctx, 1.0)
            jit = actions.parse_number(p.get("random_jitter", 0.0), ctx, 0.0)
            actual = actions.delay_with_jitter(sec, jit, self._stop_check)
            return "out", f"等待 {actual:.2f}s"

        if ntype == "set_var":
            vn = (p.get("var_name") or "var").strip()
            vt = p.get("value_type", "text")
            raw = p.get("value", "")
            if vt == "number":
                ctx[vn] = actions.parse_number(raw, ctx, 0.0)
            elif vt == "expr":
                ctx[vn] = eval(str(raw), {"__builtins__": {"int": int, "float": float, "str": str, "len": len, "abs": abs, "round": round}}, {"ctx": ctx})
            else:
                ctx[vn] = actions.render_template(raw, ctx)
            return "out", f"{vn} = {ctx[vn]!r}"

        if ntype == "log":
            msg = actions.render_template(p.get("message", ""), ctx)
            lvl = p.get("level", "info")
            self._log(msg, level=lvl, node_id=node["id"])
            return "out", ""

        if ntype == "if_condition":
            ok = actions.evaluate_condition(p.get("left", ""), p.get("operator", "=="), p.get("right", ""), ctx)
            return ("true" if ok else "false"), f"判断结果: {'成立' if ok else '不成立'}"

        if ntype == "mouse_move":
            x = actions.parse_int_or_none(p.get("x"), ctx)
            y = actions.parse_int_or_none(p.get("y"), ctx)
            if x is None or y is None:
                raise ValueError("请填写 X 和 Y 坐标")
            dur = actions.parse_number(p.get("duration", 0.2), ctx, 0.2)
            drv.mouse_move(x, y, dur)
            return "out", f"移动到 ({x}, {y})"

        if ntype == "mouse_click":
            x = actions.parse_int_or_none(p.get("x"), ctx)
            y = actions.parse_int_or_none(p.get("y"), ctx)
            btn = p.get("button", "left")
            clicks = int(actions.parse_number(p.get("clicks", 1), ctx, 1))
            dur = actions.parse_number(p.get("duration", 0.12), ctx, 0.12)
            drv.mouse_click(x, y, btn, clicks, dur)
            pos = f"({x}, {y})" if x is not None and y is not None else "当前位置"
            return "out", f"{btn} 点击 {clicks} 次 @ {pos}"

        if ntype == "mouse_drag":
            sx = actions.parse_int_or_none(p.get("start_x"), ctx)
            sy = actions.parse_int_or_none(p.get("start_y"), ctx)
            ex = actions.parse_int_or_none(p.get("end_x"), ctx)
            ey = actions.parse_int_or_none(p.get("end_y"), ctx)
            if None in (sx, sy, ex, ey):
                raise ValueError("请填写完整的起点与终点坐标")
            drv.mouse_drag(sx, sy, ex, ey, p.get("button", "left"), actions.parse_number(p.get("duration", 0.35), ctx, 0.35))
            return "out", f"拖拽 ({sx},{sy}) -> ({ex},{ey})"

        if ntype == "mouse_scroll":
            amt = int(actions.parse_number(p.get("amount", -360), ctx, -360))
            x = actions.parse_int_or_none(p.get("x"), ctx)
            y = actions.parse_int_or_none(p.get("y"), ctx)
            drv.mouse_scroll(amt, x, y)
            return "out", f"滚轮 {amt}"

        if ntype == "key_press":
            keys = actions.render_template(p.get("keys", "enter"), ctx)
            presses = int(actions.parse_number(p.get("presses", 1), ctx, 1))
            interval = actions.parse_number(p.get("interval", 0.05), ctx, 0.05)
            drv.key_press(keys, presses, interval)
            return "out", f"按键 {keys} x{presses}"

        if ntype == "type_text":
            text = actions.render_template(p.get("text", ""), ctx)
            drv.type_text(text, p.get("mode", "paste"), bool(p.get("press_enter", False)))
            preview = text if len(text) <= 24 else text[:24] + "..."
            return "out", f"输入文本: {preview}"

        if ntype == "find_image":
            tpl_path = actions.render_template(p.get("template_path", ""), ctx)
            if not tpl_path:
                raise ValueError("请先框选或填写模板图片路径")
            region = actions.parse_region(p.get("region", ""), ctx)
            res = drv.find_image(
                template_path=tpl_path,
                confidence=actions.parse_number(p.get("confidence", 0.85), ctx, 0.85),
                timeout=actions.parse_number(p.get("timeout", 3.0), ctx, 3.0),
                region=region,
                click_action=p.get("click_action", "left"),
                offset_x=int(actions.parse_number(p.get("offset_x", 0), ctx, 0)),
                offset_y=int(actions.parse_number(p.get("offset_y", 0), ctx, 0)),
                stop_check=self._stop_check,
            )
            prefix = (p.get("save_var") or "img").strip() or "img"
            if res["found"]:
                ctx[f"{prefix}_x"] = res["x"]
                ctx[f"{prefix}_y"] = res["y"]
                return "true", f"找到目标 ({res['x']}, {res['y']}) 相似度 {res['score']}"
            return "false", f"未找到目标 (最高相似度 {res['score']})"

        if ntype == "check_pixel":
            x = actions.parse_int_or_none(p.get("x"), ctx)
            y = actions.parse_int_or_none(p.get("y"), ctx)
            if x is None or y is None:
                raise ValueError("请填写 X 和 Y 坐标")
            res = drv.check_pixel(
                x, y,
                actions.render_template(p.get("color", "#FFFFFF"), ctx),
                int(actions.parse_number(p.get("tolerance", 15), ctx, 15)),
            )
            return ("true" if res["matched"] else "false"), f"当前 {res['actual']} vs 目标 {res['target']}"

        if ntype == "ocr_screen":
            region = actions.parse_region(p.get("region", ""), ctx)
            target = actions.render_template(p.get("target_text", ""), ctx)
            res = drv.ocr_screen(region, target, bool(p.get("click_if_found", False)))
            save_var = (p.get("save_var") or "ocr_text").strip() or "ocr_text"
            ctx[save_var] = res["text"]
            if target:
                if res["found"]:
                    ctx[f"{save_var}_x"] = res["x"]
                    ctx[f"{save_var}_y"] = res["y"]
                    return "true", f"找到文字「{target}」@ ({res['x']}, {res['y']})"
                return "false", f"未识别到关键词「{target}」"
            short = res["text"].replace("\n", " ")[:40]
            return ("true" if res["found"] else "false"), f"OCR 识别: {short or '(空)'}"

        if ntype == "screenshot":
            region = actions.parse_region(p.get("region", ""), ctx)
            sp = actions.render_template(p.get("save_path", "exports/screen.png"), ctx)
            out = drv.save_screenshot(sp, region)
            return "out", f"已保存截图 -> {out.name}"

        if ntype == "check_process":
            pname = actions.render_template(p.get("process_name", ""), ctx)
            res = drv.check_process(
                pname,
                p.get("match_mode", "exact"),
                p.get("action_if_found", "none"),
            )
            save_var = (p.get("save_var") or "").strip()
            if res["exists"]:
                if save_var:
                    ctx[save_var] = res["pid"]
                killed = "（已结束）" if p.get("action_if_found") == "kill" else ""
                return "true", f"进程「{res['name']}」存在 (PID {res['pid']}, 共 {res['count']} 个){killed}"
            if save_var:
                ctx[save_var] = ""
            return "false", f"未检测到进程「{pname}」"

        if ntype == "window_control":
            kw = actions.render_template(p.get("title_keyword", ""), ctx)
            act = p.get("action", "activate")
            match_by = p.get("match_by", "title")
            res = drv.window_control(
                kw,
                act,
                actions.parse_int_or_none(p.get("x"), ctx),
                actions.parse_int_or_none(p.get("y"), ctx),
                actions.parse_int_or_none(p.get("width"), ctx),
                actions.parse_int_or_none(p.get("height"), ctx),
                match_by=match_by,
            )
            if res["found"]:
                return "true", f"窗口「{res['title']}」({act}) 成功"
            return "false", f"未满足窗口条件「{kw}」({match_by}/{act})"

        if ntype == "launch_app":
            t = actions.render_template(p.get("target", ""), ctx)
            a = actions.render_template(p.get("args", ""), ctx)
            w = actions.parse_number(p.get("wait_seconds", 1.0), ctx, 1.0)
            drv.launch_app(t, a, w, self._stop_check)
            return "out", f"已启动 {t}"

        if ntype == "run_command":
            cmd = actions.render_template(p.get("command", ""), ctx)
            timeout = actions.parse_number(p.get("timeout", 15), ctx, 15)
            res = drv.run_command(cmd, timeout)
            vn = (p.get("save_var") or "cmd_out").strip() or "cmd_out"
            ctx[vn] = res["output"]
            return "out", f"命令退出码 {res['returncode']}"

        if ntype == "read_external_txt":
            fp = actions.render_template(p.get("file_path", "输入内容.txt"), ctx)
            pmode = p.get("parse_mode", "whole")
            lidx = int(actions.parse_number(p.get("line_index", 1), ctx, 1))
            strip_ws = bool(p.get("strip_whitespace", True))
            res = drv.read_external_txt(fp, pmode, lidx, strip_ws)
            if not res["ok"]:
                return "false", res.get("error", f"读取外部 TXT 失败: {fp}")
            if pmode == "kv":
                for k, v in res["kv"].items():
                    ctx[k] = v
                keys_preview = ", ".join(f"{{{{{k}}}}}" for k in res["keys"][:5])
                return "true", f"已加载 {len(res['keys'])} 个配置项: {keys_preview}"
            vn = (p.get("var_name") or "txt_text").strip() or "txt_text"
            ctx[vn] = res["value"]
            val_preview = res["value"].replace("\n", " ")[:32]
            if pmode == "line":
                return "true", f"第 {res['index']}/{res['line_count']} 行 -> {{{{{vn}}}}}: {val_preview}"
            return "true", f"已读取 TXT -> {{{{{vn}}}}}: {val_preview}"

        if ntype == "clipboard":
            mode = p.get("mode", "read")
            if mode == "write":
                txt = actions.render_template(p.get("text", ""), ctx)
                drv.clipboard_op("write", txt)
                return "out", f"已写入剪贴板 ({len(txt)} 字符)"
            val = drv.clipboard_op("read")
            vn = (p.get("var_name") or "clip_text").strip() or "clip_text"
            ctx[vn] = val
            return "out", f"已读取剪贴板 -> {vn} ({len(val)} 字符)"

        if ntype == "file_rw":
            mode = p.get("mode", "append")
            fp = actions.render_template(p.get("file_path", "exports/output.txt"), ctx)
            content = actions.render_template(p.get("content", ""), ctx)
            res = drv.file_rw(mode, fp, content)
            if mode == "read":
                vn = (p.get("var_name") or "file_text").strip() or "file_text"
                ctx[vn] = res
                return "out", f"已读取文件 -> {vn} ({len(res)} 字符)"
            return "out", f"已{'覆盖' if mode == 'write' else '追加'}写入 {fp}"

        raise ValueError(f"未知节点类型: {ntype}")


class MultiJobManager:
    """Runs multiple concurrent flows targeting different LAN PCs (for controller PC / FlyButter API)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._counter = 0

    def start_job(
        self,
        graph: dict[str, Any],
        driver: Any = None,
        initial_vars: dict[str, Any] | None = None,
    ) -> str:
        with self._lock:
            self._counter += 1
            job_id = f"job_{int(time.time())}_{self._counter}"
            rt = FlowRuntime(enable_hotkey=False)
            job: dict[str, Any] = {
                "id": job_id,
                "flowName": graph.get("name", "未命名流程"),
                "target": getattr(driver, "name", None) or "本机",
                "targetUrl": getattr(driver, "url", ""),
                "status": "running",
                "startedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "endedAt": "",
                "logs": [],
                "vars": dict(initial_vars or {}),
                "runtime": rt,
            }
            self._jobs[job_id] = job
            # Keep history bounded
            if len(self._jobs) > 60:
                oldest_done = [k for k, v in self._jobs.items() if v["status"] != "running"]
                for k in oldest_done[:20]:
                    self._jobs.pop(k, None)

        q = rt.subscribe()

        def collector() -> None:
            try:
                while True:
                    try:
                        ev = q.get(timeout=0.5)
                    except queue.Empty:
                        if not rt.is_running():
                            break
                        continue
                    etype = ev.get("type")
                    with self._lock:
                        if etype == "log":
                            job["logs"].append({"time": ev.get("time"), "level": ev.get("level"), "message": ev.get("message")})
                            if len(job["logs"]) > 200:
                                job["logs"] = job["logs"][-200:]
                        elif etype == "vars_update":
                            job["vars"] = dict(ev.get("vars") or {})
                        elif etype == "run_end":
                            job["status"] = ev.get("status", "completed")
                            job["endedAt"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                            break
            finally:
                rt.unsubscribe(q)
                with self._lock:
                    if job["status"] == "running":
                        job["status"] = "completed"
                        job["endedAt"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        threading.Thread(target=collector, daemon=True).start()
        rt.start(graph, driver=driver, initial_vars=initial_vars)
        return job_id

    def stop_job(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
        if not job:
            return False
        return job["runtime"].stop("通过远程控制 API 停止任务")

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            items = []
            for job in reversed(list(self._jobs.values())):
                items.append({
                    "id": job["id"],
                    "flowName": job["flowName"],
                    "target": job["target"],
                    "targetUrl": job["targetUrl"],
                    "status": job["status"],
                    "startedAt": job["startedAt"],
                    "endedAt": job["endedAt"],
                    "logs": job["logs"][-50:],
                    "vars": job["vars"],
                })
            return items
