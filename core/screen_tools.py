"""Standalone DPI-aware fullscreen picker tools (run in subprocess to avoid GUI thread conflicts).

Usage:
    python -m core.screen_tools pick_point
    python -m core.screen_tools pick_color
    python -m core.screen_tools capture_region
    python -m core.screen_tools capture_template <output_dir>
"""

from __future__ import annotations

import ctypes
import json
import sys
import time
from datetime import datetime
from pathlib import Path


def _enable_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _capture_primary_screen():
    import mss
    from PIL import Image

    with mss.mss() as sct:
        mon = sct.monitors[1]
        shot = sct.grab(mon)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        return img, mon["left"], mon["top"], mon["width"], mon["height"]


def _load_screen_image(image_path: str | None = None):
    if image_path:
        from PIL import Image
        img = Image.open(image_path).convert("RGB")
        return img, 0, 0, img.width, img.height
    return _capture_primary_screen()


def run_point_or_color_picker(with_color: bool = False, image_path: str | None = None) -> dict:
    import tkinter as tk
    from PIL import Image, ImageTk

    if not image_path:
        time.sleep(0.22)  # allow main app window to hide/minimize first
    src_img, ox, oy, orig_w, orig_h = _load_screen_image(image_path)
    result: dict = {"cancelled": True}

    root = tk.Tk()
    scr_w = root.winfo_screenwidth()
    scr_h = root.winfo_screenheight()

    # If picking from a remote PC image of different resolution, fit neatly to local screen and map coordinates back 1:1
    if image_path and (orig_w > scr_w or orig_h > scr_h):
        scale = min(scr_w / orig_w, scr_h / orig_h)
        disp_w, disp_h = max(1, int(orig_w * scale)), max(1, int(orig_h * scale))
        disp_img = src_img.resize((disp_w, disp_h), Image.Resampling.LANCZOS)
        win_x, win_y = (scr_w - disp_w) // 2, (scr_h - disp_h) // 2
    else:
        scale = 1.0
        disp_w, disp_h = orig_w, orig_h
        disp_img = src_img
        win_x, win_y = ox, oy

    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.geometry(f"{disp_w}x{disp_h}+{win_x}+{win_y}")
    root.configure(cursor="crosshair")

    canvas = tk.Canvas(root, width=disp_w, height=disp_h, highlightthickness=0, bd=0)
    canvas.pack(fill="both", expand=True)

    tk_img = ImageTk.PhotoImage(disp_img)
    canvas.create_image(0, 0, anchor="nw", image=tk_img)

    hline = canvas.create_line(0, -10, disp_w, -10, fill="#38bdf8", width=1, dash=(4, 4))
    vline = canvas.create_line(-10, 0, -10, disp_h, fill="#38bdf8", width=1, dash=(4, 4))

    prefix = "[远程画面] " if image_path else ""
    banner_text = (
        f"{prefix}左键点击拾取坐标与像素颜色  |  右键或 ESC 取消"
        if with_color
        else f"{prefix}左键点击拾取屏幕坐标  |  右键或 ESC 取消"
    )
    canvas.create_rectangle(disp_w // 2 - 230, 14, disp_w // 2 + 230, 48, fill="#0f1115", outline="#38bdf8", width=1)
    canvas.create_text(disp_w // 2, 31, text=banner_text, fill="#f8fafc", font=("Microsoft YaHei UI", 10, "bold"))

    hud_bg = canvas.create_rectangle(0, 0, 0, 0, fill="#0f1115", outline="#475569", width=1)
    swatch = canvas.create_rectangle(0, 0, 0, 0, fill="#ffffff", outline="#e2e8f0", width=1)
    hud_txt = canvas.create_text(0, 0, text="", fill="#f8fafc", anchor="w", font=("Consolas", 10, "bold"))

    def map_pt(ex: int, ey: int) -> tuple[int, int]:
        rx = max(0, min(orig_w - 1, int(round(ex / scale))))
        ry = max(0, min(orig_h - 1, int(round(ey / scale))))
        return rx, ry

    def on_move(event):
        px = max(0, min(disp_w - 1, event.x))
        py = max(0, min(disp_h - 1, event.y))
        canvas.coords(hline, 0, py, disp_w, py)
        canvas.coords(vline, px, 0, px, disp_h)

        rx, ry = map_pt(px, py)
        r, g, b = src_img.getpixel((rx, ry))
        hex_c = f"#{r:02X}{g:02X}{b:02X}"
        label = f"({ox + rx}, {oy + ry})  {hex_c}" if with_color else f"X: {ox + rx}   Y: {oy + ry}"

        bx = px + 18 if px + 220 < disp_w else px - 220
        by = py + 18 if py + 50 < disp_h else py - 50
        box_w = 205 if with_color else 150
        canvas.coords(hud_bg, bx, by, bx + box_w, by + 30)
        if with_color:
            canvas.coords(swatch, bx + 8, by + 7, bx + 24, by + 23)
            canvas.itemconfig(swatch, fill=hex_c, state="normal")
            canvas.coords(hud_txt, bx + 32, by + 15)
        else:
            canvas.itemconfig(swatch, state="hidden")
            canvas.coords(hud_txt, bx + 10, by + 15)
        canvas.itemconfig(hud_txt, text=label)

    def on_click(event):
        rx, ry = map_pt(event.x, event.y)
        r, g, b = src_img.getpixel((rx, ry))
        result.clear()
        result.update({
            "cancelled": False,
            "x": ox + rx,
            "y": oy + ry,
            "color": f"#{r:02X}{g:02X}{b:02X}",
        })
        root.destroy()

    def on_cancel(_event=None):
        root.destroy()

    canvas.bind("<Motion>", on_move)
    canvas.bind("<Button-1>", on_click)
    canvas.bind("<Button-3>", on_cancel)
    root.bind("<Escape>", on_cancel)
    root.focus_force()
    root.mainloop()
    return result


def run_region_or_template_capture(save_dir: str | None = None, image_path: str | None = None) -> dict:
    import tkinter as tk
    from PIL import Image, ImageEnhance, ImageTk

    if not image_path:
        time.sleep(0.22)
    orig_img, ox, oy, orig_w, orig_h = _load_screen_image(image_path)
    result: dict = {"cancelled": True}

    root = tk.Tk()
    scr_w = root.winfo_screenwidth()
    scr_h = root.winfo_screenheight()

    if image_path and (orig_w > scr_w or orig_h > scr_h):
        scale = min(scr_w / orig_w, scr_h / orig_h)
        disp_w, disp_h = max(1, int(orig_w * scale)), max(1, int(orig_h * scale))
        disp_orig = orig_img.resize((disp_w, disp_h), Image.Resampling.LANCZOS)
        win_x, win_y = (scr_w - disp_w) // 2, (scr_h - disp_h) // 2
    else:
        scale = 1.0
        disp_w, disp_h = orig_w, orig_h
        disp_orig = orig_img
        win_x, win_y = ox, oy

    dim_img = ImageEnhance.Brightness(disp_orig).enhance(0.55)

    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.geometry(f"{disp_w}x{disp_h}+{win_x}+{win_y}")
    root.configure(cursor="crosshair")

    canvas = tk.Canvas(root, width=disp_w, height=disp_h, highlightthickness=0, bd=0)
    canvas.pack(fill="both", expand=True)

    tk_dim = ImageTk.PhotoImage(dim_img)
    canvas.create_image(0, 0, anchor="nw", image=tk_dim)

    prefix = "[远程画面] " if image_path else ""
    banner_text = (
        f"{prefix}按住鼠标左键框选要截取的模板图  |  右键或 ESC 取消"
        if save_dir
        else f"{prefix}按住鼠标左键框选屏幕识别区域  |  右键或 ESC 取消"
    )
    canvas.create_rectangle(disp_w // 2 - 240, 14, disp_w // 2 + 240, 48, fill="#0f1115", outline="#f59e0b", width=1)
    canvas.create_text(disp_w // 2, 31, text=banner_text, fill="#f8fafc", font=("Microsoft YaHei UI", 10, "bold"))

    state = {"dragging": False, "sx": 0, "sy": 0, "crop_tk": None}
    crop_item = canvas.create_image(0, 0, anchor="nw")
    rect_item = canvas.create_rectangle(0, 0, 0, 0, outline="#38bdf8", width=2)
    size_bg = canvas.create_rectangle(0, 0, 0, 0, fill="#0f1115", outline="#38bdf8", width=1, state="hidden")
    size_txt = canvas.create_text(0, 0, text="", fill="#f8fafc", anchor="w", font=("Consolas", 10, "bold"), state="hidden")

    def on_press(event):
        state["dragging"] = True
        state["sx"] = event.x
        state["sy"] = event.y
        canvas.coords(rect_item, event.x, event.y, event.x, event.y)

    def on_drag(event):
        if not state["dragging"]:
            return
        x1, x2 = sorted((max(0, min(disp_w, state["sx"])), max(0, min(disp_w, event.x))))
        y1, y2 = sorted((max(0, min(disp_h, state["sy"])), max(0, min(disp_h, event.y))))
        cw, ch = x2 - x1, y2 - y1
        if cw > 2 and ch > 2:
            cropped = disp_orig.crop((x1, y1, x2, y2))
            state["crop_tk"] = ImageTk.PhotoImage(cropped)
            canvas.coords(crop_item, x1, y1)
            canvas.itemconfig(crop_item, image=state["crop_tk"])
        canvas.coords(rect_item, x1, y1, x2, y2)
        rx1, ry1 = int(round(x1 / scale)), int(round(y1 / scale))
        rcw, rch = max(1, int(round(cw / scale))), max(1, int(round(ch / scale)))
        ty = y1 - 28 if y1 > 34 else y2 + 6
        tx = x1
        canvas.coords(size_bg, tx, ty, tx + 175, ty + 24)
        canvas.coords(size_txt, tx + 8, ty + 12)
        canvas.itemconfig(size_bg, state="normal")
        canvas.itemconfig(size_txt, state="normal", text=f"{ox + rx1},{oy + ry1}  {rcw}x{rch}")

    def on_release(event):
        if not state["dragging"]:
            return
        state["dragging"] = False
        x1, x2 = sorted((max(0, min(disp_w, state["sx"])), max(0, min(disp_w, event.x))))
        y1, y2 = sorted((max(0, min(disp_h, state["sy"])), max(0, min(disp_h, event.y))))
        if (x2 - x1) < 6 or (y2 - y1) < 6:
            root.destroy()
            return
        rx1 = max(0, min(orig_w - 1, int(round(x1 / scale))))
        ry1 = max(0, min(orig_h - 1, int(round(y1 / scale))))
        rx2 = max(rx1 + 1, min(orig_w, int(round(x2 / scale))))
        ry2 = max(ry1 + 1, min(orig_h, int(round(y2 / scale))))
        rcw, rch = rx2 - rx1, ry2 - ry1
        data = {
            "cancelled": False,
            "x": ox + rx1,
            "y": oy + ry1,
            "w": rcw,
            "h": rch,
            "region": f"{ox + rx1},{oy + ry1},{rcw},{rch}",
        }
        if save_dir:
            out_dir = Path(save_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            fname = f"tpl_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:19]}.png"
            out_path = out_dir / fname
            orig_img.crop((rx1, ry1, rx2, ry2)).save(out_path, format="PNG")
            data["template_path"] = f"assets/templates/{fname}"
            data["filename"] = fname
        result.clear()
        result.update(data)
        root.destroy()

    def on_cancel(_event=None):
        root.destroy()

    canvas.bind("<Button-1>", on_press)
    canvas.bind("<B1-Motion>", on_drag)
    canvas.bind("<ButtonRelease-1>", on_release)
    canvas.bind("<Button-3>", on_cancel)
    root.bind("<Escape>", on_cancel)
    root.focus_force()
    root.mainloop()
    return result


def run_pick_txt_file(initial_dir: str | None = None) -> dict:
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        path = filedialog.askopenfilename(
            parent=root,
            title="选择外部 TXT 文本或配置文件",
            initialdir=initial_dir or None,
            filetypes=[("文本 / 配置文件", "*.txt *.csv *.ini *.conf"), ("所有文件", "*.*")],
        )
    finally:
        root.destroy()
    if not path:
        return {"cancelled": True}
    return {"cancelled": False, "path": path}


def run_cli(argv: list[str]) -> None:
    _enable_dpi_awareness()
    out_file: str | None = None
    image_path: str | None = None
    positional: list[str] = []
    i = 0
    while i < len(argv):
        if argv[i] == "--out-file" and i + 1 < len(argv):
            out_file = argv[i + 1]
            i += 2
        elif argv[i] == "--image" and i + 1 < len(argv):
            image_path = argv[i + 1]
            i += 2
        else:
            positional.append(argv[i])
            i += 1

    if not positional:
        res = {"cancelled": True, "error": "missing mode"}
    else:
        mode = positional[0]
        if mode == "pick_point":
            res = run_point_or_color_picker(with_color=False, image_path=image_path)
        elif mode == "pick_color":
            res = run_point_or_color_picker(with_color=True, image_path=image_path)
        elif mode == "capture_region":
            res = run_region_or_template_capture(save_dir=None, image_path=image_path)
        elif mode == "capture_template":
            out_dir = positional[1] if len(positional) > 1 else "assets/templates"
            res = run_region_or_template_capture(save_dir=out_dir, image_path=image_path)
        elif mode == "pick_txt":
            init_dir = positional[1] if len(positional) > 1 else None
            res = run_pick_txt_file(initial_dir=init_dir)
        else:
            res = {"cancelled": True, "error": f"unknown mode: {mode}"}

    payload = json.dumps(res, ensure_ascii=False)
    if out_file:
        Path(out_file).write_text(payload, encoding="utf-8")
    if sys.stdout is not None:
        try:
            print(payload)
        except Exception:
            pass


def main() -> None:
    run_cli(sys.argv[1:])


if __name__ == "__main__":
    main()
