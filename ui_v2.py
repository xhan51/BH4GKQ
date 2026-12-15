# -*- coding: utf-8 -*-
"""BH4GKQ 界面：深/浅色主题 + 系统声音回环 + 副屏字幕 + 全程记录。"""
from __future__ import annotations

import os
import queue
import threading
import time
import wave

import numpy as np
import tkinter as tk
from tkinter import ttk, colorchooser

FONT = "Microsoft YaHei UI"

THEMES = {
    "dark": {
        "bg": "#0d1016", "panel": "#141922", "card": "#1a202b", "border": "#252d3c",
        "text": "#e9eef7", "dim": "#8892a4", "accent": "#4d8dfd",
        "green": "#2dd37a", "amber": "#f2b544", "red": "#ef5f5f",
        "btn": "#232b38", "btn_hover": "#2c3646",
        "ok_bg": "#1d3b2a", "ok_fg": "#2dd37a", "rec_off": "#1a202b",
        "meter_off": "#1c2230", "live": "#9fc0ff", "src_text": "#c9d4e2",
        "chip": "#12161d",
    },
    "light": {
        "bg": "#f4f6fa", "panel": "#ffffff", "card": "#ffffff", "border": "#dfe4ec",
        "text": "#161a21", "dim": "#6b7484", "accent": "#2563eb",
        "green": "#12a150", "amber": "#c98a00", "red": "#dc2626",
        "btn": "#eef1f7", "btn_hover": "#e2e7f0",
        "ok_bg": "#e6f6ec", "ok_fg": "#12a150", "rec_off": "#eef1f7",
        "meter_off": "#e3e8f0", "live": "#2563eb", "src_text": "#3b4351",
        "chip": "#f7f9fc",
    },
}
T = dict(THEMES["dark"])

DEFAULT_SET = {
    "monitor": 0, "mode": "both", "alpha": 0.72, "size": 30, "bg": "#000000",
    "clear": True, "strip": True, "color_tgt": "#ffffff", "color_src": "#93a8bf",
    "color_old": "#5d6a7d", "theme": "dark",
}


def _dpi_aware():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        return
    except Exception:  # noqa: BLE001
        pass
    try:
        import ctypes
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:  # noqa: BLE001
        pass


def _monitors():
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        out = []
        Proc = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
                                  ctypes.POINTER(wintypes.RECT), ctypes.c_void_p)
        user32.EnumDisplayMonitors.argtypes = [ctypes.c_void_p, ctypes.c_void_p, Proc,
                                               ctypes.c_void_p]
        user32.EnumDisplayMonitors.restype = ctypes.c_bool

        def cb(hmon, hdc, lprc, data):  # noqa: ANN001, ARG001
            r = lprc.contents
            out.append((int(r.left), int(r.top), int(r.right - r.left),
                        int(r.bottom - r.top)))
            return 1

        user32.EnumDisplayMonitors(None, None, Proc(cb), None)
        out = [m for m in out if m[2] > 0 and m[3] > 0]
        return out or [(0, 0, 1920, 1080)]
    except Exception:  # noqa: BLE001
        return [(0, 0, 1920, 1080)]


def _work_area():
    """桌面可用区域（不含任务栏），字幕条默认贴在这里。"""
    try:
        import ctypes
        from ctypes import wintypes
        r = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0):
            return (int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))
    except Exception:  # noqa: BLE001
        pass
    return None


def _srt_time(t):
    h = int(t // 3600)
    m = int(t % 3600 // 60)
    s = int(t % 60)
    ms = int((t - int(t)) * 1000)
    return "%02d:%02d:%02d,%03d" % (h, m, s, ms)


def _load_set(path):
    import json
    out = dict(DEFAULT_SET)
    try:
        with open(path, "r", encoding="utf-8") as f:
            out.update(json.load(f) or {})
    except Exception:  # noqa: BLE001
        pass
    return out


def _save_set(path, data):
    import json
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:  # noqa: BLE001
        pass


def loopback_devices():
    """所有输出端点的回环（系统声音）。用它们能翻译本机播放的电影 / 网课。"""
    try:
        import pyaudiowpatch as pa
    except Exception:  # noqa: BLE001
        return []
    out, p = [], None
    try:
        p = pa.PyAudio()
        for i in range(p.get_device_count()):
            d = p.get_device_info_by_index(i)
            if not d.get("isLoopbackDevice"):
                continue
            name = str(d["name"]).replace("[Loopback]", "").strip()
            out.append((int(d["index"]), name, float(d["defaultSampleRate"])))
    except Exception:  # noqa: BLE001
        return out
    finally:
        try:
            p.terminate()
        except Exception:  # noqa: BLE001
            pass
    return out


class LoopbackStream:
    """WASAPI 回环输入：把本机正在播放的声音当麦克风。"""

    def __init__(self, dev_index, on_block, core):
        import pyaudiowpatch as pa
        self.pa = pa
        self.core = core
        self.on_block = on_block
        self.p = pa.PyAudio()
        info = self.p.get_device_info_by_index(dev_index)
        self.rate = int(info["defaultSampleRate"])
        self.ch = min(2, int(info["maxInputChannels"]) or 2)
        self.name = str(info["name"]).replace("[Loopback]", "").strip()
        self.res = None if self.rate == core.SR else core.Resampler(self.rate, core.SR)
        self.frames = 0
        self.stream = self.p.open(format=pa.paFloat32, channels=self.ch, rate=self.rate,
                                  input=True, input_device_index=dev_index,
                                  stream_callback=self._cb, frames_per_buffer=1024)

    def _cb(self, data, n, tinfo, status):  # noqa: ANN001
        a = np.frombuffer(data, dtype=np.float32)
        if self.ch > 1:
            a = a.reshape(-1, self.ch).mean(axis=1)
        a = np.ascontiguousarray(a, dtype=np.float32)
        self.frames += len(a)
        y = self.res.process(a) if self.res is not None else a
        try:
            self.on_block(y)
        except Exception:  # noqa: BLE001
            pass
        return (None, self.pa.paContinue)

    def stop(self):
        try:
            self.stream.stop_stream()
        except Exception:  # noqa: BLE001
            pass

    def close(self):
        try:
            self.stream.stop_stream()
            self.stream.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.p.terminate()
        except Exception:  # noqa: BLE001
            pass


class Recorder:
    """每次同传写成 txt + srt。"""

    def __init__(self, directory, src_lang, dst_lang):
        os.makedirs(directory, exist_ok=True)
        base = time.strftime("%Y%m%d_%H%M%S")
        self.txt = os.path.join(directory, "BH4GKQ_%s.txt" % base)
        self.srt = os.path.join(directory, "BH4GKQ_%s.srt" % base)
        self.t0 = time.time()
        self.n = 0
        self.last_end = 0.0
        with open(self.txt, "w", encoding="utf-8") as f:
            f.write("BH4GKQ 同传记录  %s\n%s → %s\n%s\n\n"
                    % (time.strftime("%Y-%m-%d %H:%M:%S"), src_lang, dst_lang, "=" * 52))

    def add(self, source, target):
        if not target:
            return
        el = time.time() - self.t0
        with open(self.txt, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), source))
            f.write("         → %s\n\n" % target)
        start = el if self.n == 0 else max(el, self.last_end + 0.05)
        dur = max(1.6, min(9.0, len(source) / 7.0 + len(target) / 12.0))
        end = start + dur
        self.last_end = end
        self.n += 1
        with open(self.srt, "a", encoding="utf-8") as f:
            f.write("%d\n%s --> %s\n%s\n\n" % (self.n, _srt_time(start), _srt_time(end), target))



class Projector:
    """讯飞同传式字幕条：半透明贴底、可拖动、右键调参、上一句渐隐。"""

    KEY = "#010203"

    def __init__(self, root, settings, on_save=None):
        self.root = root
        self.set = settings
        self.on_save = on_save or (lambda: None)
        self.win = None
        self.labels = {}
        self.size = (1920, 1080)
        self.strip = False
        self.src = ""
        self.tgt = ""
        self.prev = ""
        self._drag = None

    def is_open(self):
        return self.win is not None and self.win.winfo_exists()

    def _bg(self):
        if self.set.get("clear", True) and not self.strip:
            return self.KEY
        return self.set.get("bg", "#000000")

    # ---------------------------------------------------------------- 打开
    def open(self, index=None, fullscreen=True):
        self.close()
        mons = _monitors()
        idx = self.set.get("monitor", 0) if index is None else index
        idx = max(0, min(idx, len(mons) - 1))
        x, y, w, h = mons[idx]
        clear = bool(self.set.get("clear", True))
        strip = bool(self.set.get("strip", True))
        use_strip = clear and strip and fullscreen
        self.strip = use_strip
        bg = self._bg()

        win = tk.Toplevel(self.root)
        win.withdraw()
        win.configure(bg=bg)
        win.title("BH4GKQ 字幕")
        self.win = win

        box = tk.Frame(win, bg=bg)
        box.pack(side="bottom", fill="x", padx=int(w * 0.03),
                 pady=(0, int(h * 0.02) if not use_strip else 10))
        self._box = box
        for key, pt, bold in (("prev", 14, False), ("src", 16, False), ("tgt", 28, True)):
            lb = tk.Label(box, text="", bg=bg, anchor="w", justify="left", bd=0,
                          font=(FONT, pt, "bold" if bold else "normal"))
            lb.pack(fill="x")
            self.labels[key] = lb

        if use_strip:
            try:
                win.overrideredirect(True)
            except Exception:  # noqa: BLE001
                pass
            win.attributes("-alpha", float(self.set.get("alpha", 0.72)))
            close = tk.Label(win, text="✕", bg=bg, fg="#8a93a3", font=(FONT, 11),
                             cursor="hand2")
            close.place(relx=1.0, x=-12, y=6, anchor="ne")
            close.bind("<Button-1>", lambda e: self.close())
            self._close_btn = close
            for widget in (win, box) + tuple(self.labels.values()):
                widget.bind("<Button-1>", self._press, add="+")
                widget.bind("<B1-Motion>", self._motion, add="+")
                widget.bind("<ButtonRelease-1>", self._release, add="+")
                widget.bind("<Button-3>", self._menu, add="+")
            self._place_strip(win, w, h, x, y)
        else:
            hint = tk.Label(win, text="Esc 退出 · 双击关闭 · 右键菜单", bg=bg, fg="#4a5464",
                            font=(FONT, 9))
            hint.pack(side="bottom", anchor="e", padx=14, pady=(0, 6))
            win.geometry("%dx%d+%d+%d" % (w, h, x, y))
            win.deiconify()
            try:
                win.attributes("-fullscreen", True)
            except Exception:  # noqa: BLE001
                pass

        self.restyle()
        if not win.winfo_ismapped():
            win.deiconify()
        try:
            win.attributes("-topmost", True)
        except Exception:  # noqa: BLE001
            pass
        win.lift()
        win.bind("<Escape>", lambda e: self.close())
        win.bind("<Double-Button-1>", lambda e: self.close())
        return True

    def _place_strip(self, win, w, h, x, y):
        win.update_idletasks()
        need = self._box.winfo_reqheight() + 26
        bx = self.set.get("bar_x")
        by = self.set.get("bar_y")
        wa = _work_area()
        bottom = (wa[1] + wa[3]) if wa else (y + h)
        if bx is None or by is None or not (x <= bx <= x + w) or not (y <= by <= y + h):
            bx, by = x + 20, bottom - need - 6
        else:
            bx = max(x, min(int(bx), x + w - 200))
            by = max(y, min(int(by), y + h - need))
        win.geometry("%dx%d+%d+%d" % (w, need, bx, by))

    # ---------------------------------------------------------------- 拖动 / 菜单
    def _press(self, e):
        if not self.is_open() or not self.strip:
            return
        self._drag = (e.x_root - self.win.winfo_x(), e.y_root - self.win.winfo_y())

    def _motion(self, e):
        if self._drag is None or not self.is_open():
            return
        self.win.geometry("+%d+%d" % (e.x_root - self._drag[0], e.y_root - self._drag[1]))

    def _release(self, e):
        if self._drag is None:
            return
        self._drag = None
        try:
            self.set["bar_x"] = self.win.winfo_x()
            self.set["bar_y"] = self.win.winfo_y()
            self.on_save()
        except Exception:  # noqa: BLE001
            pass

    def _menu(self, e):
        if not self.is_open():
            return
        m = tk.Menu(self.win, tearoff=0, bg=self.set.get("bg", "#111"), fg="#e9eef7",
                    activebackground="#2563eb", activeforeground="#ffffff", font=(FONT, 10))

        def bump_size(d):
            self.set["size"] = max(14, min(72, int(self.set.get("size", 30)) + d))
            self.restyle()
            self.on_save()

        def bump_alpha(d):
            self.set["alpha"] = round(max(0.2, min(1.0, float(self.set.get("alpha", 0.72)) + d)), 2)
            self.restyle()
            self.on_save()

        def set_mode(v):
            self.set["mode"] = v
            self.restyle()
            self.on_save()

        m.add_command(label="字号 +", command=lambda: bump_size(2))
        m.add_command(label="字号 −", command=lambda: bump_size(-2))
        m.add_separator()
        m.add_command(label="更不透明", command=lambda: bump_alpha(0.08))
        m.add_command(label="更透明", command=lambda: bump_alpha(-0.08))
        m.add_separator()
        m.add_command(label="仅译文", command=lambda: set_mode("tgt"))
        m.add_command(label="原文 + 译文", command=lambda: set_mode("both"))
        m.add_command(label="仅原文", command=lambda: set_mode("src_only"))
        m.add_separator()
        m.add_command(label="回到屏幕底部",
                      command=lambda: (self.set.pop("bar_x", None), self.set.pop("bar_y", None),
                                       self.set.__setitem__("bar_x", None),
                                       self.set.__setitem__("bar_y", None),
                                       self.on_save(), self.open(self.set.get("monitor", 0), True)))
        m.add_command(label="关闭字幕", command=self.close)
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    def close(self):
        try:
            if self.win is not None and self.win.winfo_exists():
                self.win.destroy()
        except Exception:  # noqa: BLE001
            pass
        self.win = None
        self.labels = {}
        self.src = ""
        self.tgt = ""
        self.prev = ""

    # ---------------------------------------------------------------- 显示
    @staticmethod
    def _split(text):
        import re
        parts = re.split(r"(?<=[。！？!?；;.])", (text or "").strip())
        return [p.strip() for p in parts if p.strip()]

    @staticmethod
    def _clip(text, n):
        t = (text or "").strip()
        return t if len(t) <= n else "…" + t[-n:]

    def restyle(self):
        if not self.is_open():
            return
        bg = self._bg()
        win = self.win
        win.configure(bg=bg)
        size = int(self.set.get("size", 30))
        if self.strip:
            size = min(size, 34)
        tgt_pt = max(14, int(size))
        src_pt = max(10, int(size * 0.52))
        prev_pt = max(9, int(size * 0.46))
        try:
            win.attributes("-alpha", float(self.set.get("alpha", 0.72)))
        except Exception:  # noqa: BLE001
            pass
        if self.set.get("clear", True) and not self.strip:
            try:
                win.attributes("-transparentcolor", self.KEY)
            except Exception:  # noqa: BLE001
                pass
        else:
            try:
                win.attributes("-transparentcolor", "")
            except Exception:  # noqa: BLE001
                pass
        wrap = int(self.size[0] * 0.94)
        for child in self.labels.values():
            child.master.configure(bg=bg)
            child.configure(bg=bg, wraplength=wrap, justify="left", anchor="w")
        self.labels["prev"].configure(fg=self.set.get("color_old", "#5d6a7d"),
                                      font=(FONT, prev_pt))
        self.labels["src"].configure(fg=self.set.get("color_src", "#93a8bf"),
                                     font=(FONT, src_pt))
        self.labels["tgt"].configure(fg=self.set.get("color_tgt", "#ffffff"),
                                     font=(FONT, tgt_pt, "bold"))
        b = getattr(self, "_close_btn", None)
        if b is not None:
            try:
                b.configure(bg=bg)
            except Exception:  # noqa: BLE001
                pass
        if self.strip:
            win.update_idletasks()
            need = self._box.winfo_reqheight() + 26
            w = self.size[0]
            win.geometry("%dx%d" % (w, need))
        self.render()

    def push(self, source=None, target=None, final=False):
        if source is not None:
            self.src = source
        if target is not None:
            if final and self.tgt:
                sents = self._split(self.tgt)
                if sents:
                    self.prev = self._clip(" ".join(sents), 120)
            self.tgt = target
        self.render()

    def render(self):
        if not self.is_open():
            return
        mode = self.set.get("mode", "both")
        show_src = mode in ("both", "src_only")
        lim = 84 if self.strip else 140
        sents = self._split(self.tgt)
        cur = sents[-1] if sents else self.tgt
        if len(cur) > lim:
            cur = "…" + cur[-lim:]
        src_txt = self._clip(self.src, 60 if self.strip else 90)
        prev_txt = self._clip(self.prev, 70 if self.strip else 110)
        self.labels["prev"].configure(text=prev_txt if (show_src and self.prev) else "")
        self.labels["src"].configure(text=src_txt if show_src else "")
        self.labels["tgt"].configure(text=src_txt if mode == "src_only" else cur)


def run(args, core):
    _dpi_aware()
    LANGS = {"zh": "中文", "en": "英语", "ja": "日语", "ko": "韩语", "yue": "粤语",
             "fr": "法语", "de": "德语", "es": "西班牙语", "ru": "俄语",
             "ar": "阿拉伯语", "pt": "葡萄牙语", "it": "意大利语"}
    AUTO = "自动识别"
    L2C = {v: k for k, v in LANGS.items()}
    L2C[AUTO] = "auto"

    set_path = os.path.join(core.app_dir(), "ui_settings.json")
    SET = _load_set(set_path)
    T.update(THEMES.get(SET.get("theme", "dark"), THEMES["dark"]))

    root = tk.Tk()
    root.title("BH4GKQ · 本地同声传译")
    root.geometry("1180x760")
    root.minsize(1000, 620)
    root.configure(bg=T["bg"])

    disp = queue.Queue()
    state = {"pipe": None, "stream": None, "running": False, "loading": False,
             "t0": 0.0, "n_seg": 0, "n_tr": 0, "test_stream": None, "rec": None,
             "record": True, "last_src": "", "kind": "idle", "lv": 0.0,
             "src_kind": "mic"}
    testrec = {"rec": [], "n": 0, "rate": 48000}
    proj = Projector(root, SET, on_save=lambda: _save_set(set_path, SET))

    def save_set():
        _save_set(set_path, SET)
        proj.restyle()

    def paths():
        return os.path.join(core.app_dir(), "recordings")

    style = ttk.Style()
    try:
        style.theme_use("clam")
    except Exception:  # noqa: BLE001
        pass

    def style_combo():
        style.configure("TCombobox", fieldbackground=T["panel"], background=T["panel"],
                        foreground=T["text"], arrowcolor=T["dim"], bordercolor=T["border"],
                        lightcolor=T["border"], darkcolor=T["border"],
                        selectbackground=T["panel"], selectforeground=T["text"], padding=4)
        style.map("TCombobox", fieldbackground=[("readonly", T["panel"])],
                  foreground=[("readonly", T["text"])],
                  selectbackground=[("readonly", T["panel"])],
                  selectforeground=[("readonly", T["text"])])
        root.option_add("*TCombobox*Listbox.background", T["panel"])
        root.option_add("*TCombobox*Listbox.foreground", T["text"])
        root.option_add("*TCombobox*Listbox.selectBackground", T["accent"])
        root.option_add("*TCombobox*Listbox.font", (FONT, 10))

    style_combo()

    # ---------------------------------------------------------------- 顶部
    head = tk.Frame(root, bg=T["bg"])
    head.pack(fill="x", padx=18, pady=(14, 6))
    title = tk.Label(head, text="BH4GKQ", bg=T["bg"], fg=T["text"], font=(FONT, 17, "bold"))
    title.pack(side="left")
    subtitle = tk.Label(head, text="  本地同声传译 · 字幕模式", bg=T["bg"], fg=T["dim"],
                        font=(FONT, 10))
    subtitle.pack(side="left", pady=(6, 0))

    pill = tk.Canvas(head, width=160, height=30, bg=T["bg"], highlightthickness=0)
    pill.pack(side="left", padx=(18, 0))
    dot = pill.create_oval(9, 11, 19, 21, fill=T["dim"], outline="")
    pill_txt = pill.create_text(27, 16, text="未开始", anchor="w", fill=T["dim"],
                                font=(FONT, 10))

    def set_state(kind, detail=""):
        state["kind"] = kind
        conf = {"idle": (T["dim"], "未开始"), "loading": (T["amber"], "启动中"),
                "running": (T["green"], "聆听中"), "test": (T["accent"], "试音中"),
                "error": (T["red"], "出错"), "stopped": (T["dim"], "已停止")}
        color, text = conf.get(kind, conf["idle"])
        pill.configure(bg=T["bg"])
        pill.itemconfigure(dot, fill=color)
        pill.itemconfigure(pill_txt, text=detail or text, fill=color)

    def mkbtn(parent, text, cmd, kind="ghost", w=None, size=10):
        bg = {"primary": T["green"], "danger": T["red"], "accent": T["accent"],
              "ghost": T["btn"], "ok": T["ok_bg"]}.get(kind, T["btn"])
        fg = {"primary": "#06210f" if T["green"].startswith("#2") else "#ffffff",
              "danger": "#ffffff", "accent": "#ffffff",
              "ghost": T["text"], "ok": T["ok_fg"]}.get(kind, T["text"])
        b = tk.Button(parent, text=text, command=cmd, bg=bg, fg=fg, bd=0, padx=16, pady=7,
                      cursor="hand2", activebackground=bg, activeforeground=fg,
                      font=(FONT, size, "bold" if kind in ("primary", "danger") else "normal"))
        if w:
            b.configure(width=w)
        base = bg

        def enter(_e):
            b.configure(bg=T["btn_hover"] if kind == "ghost" else base)

        def leave(_e):
            b.configure(bg=base)
        b.bind("<Enter>", enter)
        b.bind("<Leave>", leave)
        b._base = base          # 主题切换时用来重设
        b._kind = kind
        return b

    def theme_toggle():
        name = "light" if SET.get("theme", "dark") == "dark" else "dark"
        apply_theme(name)

    btn_theme = mkbtn(head, "◐  主题", lambda: theme_toggle(), "ghost")
    btn_theme.pack(side="right", padx=(8, 0))
    btn_proj = mkbtn(head, "投屏 / Screen", lambda: menu_proj(), "ghost")
    btn_proj.pack(side="right", padx=(8, 0))
    btn_pcfg = mkbtn(head, "投屏设置", lambda: settings_dialog(), "ghost", size=9)
    btn_pcfg.pack(side="right", padx=(8, 0))
    btn_rec = mkbtn(head, "记录 开 / Record ON", lambda: toggle_record(), "ok")
    btn_rec.pack(side="right", padx=(8, 0))
    btn_stop = mkbtn(head, "■  停止", lambda: None, "danger")
    btn_stop.pack(side="right", padx=(8, 0))
    btn_start = mkbtn(head, "▶  开始", lambda: None, "primary")
    btn_start.pack(side="right")

    # ---------------------------------------------------------------- 工具条
    bar = tk.Frame(root, bg=T["panel"], highlightbackground=T["border"], highlightthickness=1)
    bar.pack(fill="x", padx=18, pady=(4, 0))

    def lab(parent, text, size=9, fg=None):
        return tk.Label(parent, text=text, bg=parent["bg"], fg=fg or T["dim"],
                        font=(FONT, size))

    lab(bar, "输入 Input").pack(side="left", padx=(14, 6), pady=10)

    devices, dev_map = [], {}
    default_idx = 0
    try:
        import sounddevice as sd
        apis = sd.query_hostapis()
        wasapi = [i for i, a in enumerate(apis) if "WASAPI" in a["name"].upper()]
        try:
            default_dev = int(sd.default.device[0])
        except Exception:  # noqa: BLE001
            default_dev = None
        seen = set()
        mics = []
        for i, d in enumerate(list(sd.query_devices())):
            if d["max_input_channels"] <= 0 or (wasapi and d["hostapi"] not in wasapi):
                continue
            name = d["name"].strip()
            if not name or name in seen:
                continue
            seen.add(name)
            mics.append((i, name))
        for idx, name, rate in loopback_devices():
            label = "🔊 系统声音 · %s" % name
            devices.append(label)
            dev_map[label] = ("loop", idx)
        base = len(devices)
        for i, name in mics:
            label = "🎤 %s" % name
            devices.append(label)
            dev_map[label] = ("mic", i)
        if default_dev is not None:
            for k, (i, _n) in enumerate(mics):
                if str(i) == str(default_dev):
                    default_idx = base + k
                    break
    except Exception as e:  # noqa: BLE001
        core.log("枚举音频设备失败:", e)

    dev_cb = ttk.Combobox(bar, values=devices, width=30, state="readonly", font=(FONT, 10))
    if devices:
        saved = SET.get("device", "")
        if saved and saved in devices:
            dev_cb.set(saved)
        else:
            dev_cb.current(min(default_idx, len(devices) - 1))
    dev_cb.pack(side="left", padx=(0, 8), pady=10)

    def on_dev_pick(_e=None):
        SET["device"] = dev_cb.get()
        _save_set(set_path, SET)
    dev_cb.bind("<<ComboboxSelected>>", on_dev_pick)

    btn_test = mkbtn(bar, "试音 / Test", lambda: None, "ghost", size=9)
    btn_test.pack(side="left", padx=(0, 16), pady=10)

    lab(bar, "源").pack(side="left", padx=(0, 6))
    src_cb = ttk.Combobox(bar, values=[AUTO] + [LANGS[c] for c in LANGS], width=12,
                          state="readonly", font=(FONT, 10))
    src_cb.set(LANGS.get(args.source, AUTO))
    src_cb.pack(side="left", padx=(0, 6))
    lab(bar, "→").pack(side="left", padx=(2, 8))
    lab(bar, "目标").pack(side="left", padx=(0, 6))
    tgt_cb = ttk.Combobox(bar, values=[LANGS[c] for c in LANGS], width=12,
                          state="readonly", font=(FONT, 10))
    tgt_cb.set(LANGS.get(args.target, LANGS["en"]))
    tgt_cb.pack(side="left", padx=(0, 16))
    lab(bar, "引擎").pack(side="left", padx=(0, 6))
    eng_cb = ttk.Combobox(bar, values=["多语言", "流式中英"], width=12,
                          state="readonly", font=(FONT, 10))
    eng_cb.current(0 if args.engine == "multilingual" else 1)
    eng_cb.pack(side="left", padx=(0, 14))

    # ---------------------------------------------------------------- 电平
    meter_wrap = tk.Frame(root, bg=T["bg"])
    meter_wrap.pack(fill="x", padx=18, pady=(8, 0))
    meter = tk.Canvas(meter_wrap, height=14, bg=T["bg"], highlightthickness=0)
    meter.pack(fill="x")
    lbl_lvl = tk.Label(meter_wrap, text="输入电平 —", bg=T["bg"], fg=T["dim"], font=(FONT, 9))
    lbl_lvl.pack(anchor="w", pady=(2, 0))

    M = {"rms": 0.0, "hold": 0.0, "hold_t": 0.0, "peak_max": 0.0}

    def meter_feed(y):
        if y is None or len(y) == 0:
            return
        if state["test_stream"] is not None:
            testrec["rec"].append(np.asarray(y, dtype=np.float32).copy())
            testrec["n"] += len(y)
            while testrec["n"] > int(testrec["rate"] * 20) and len(testrec["rec"]) > 1:
                testrec["n"] -= len(testrec["rec"].pop(0))
        a = np.asarray(y, dtype=np.float32)
        rms = float(np.sqrt(np.mean(a * a)) + 1e-9)
        peak = float(np.max(np.abs(a)))
        M["peak_max"] = max(M["peak_max"], peak)
        M["rms"] = max(M["rms"] * 0.7, rms)
        if peak >= M["hold"] or time.time() - M["hold_t"] > 1.2:
            M["hold"] = peak
            M["hold_t"] = time.time()

    def draw_meter():
        meter.delete("all")
        meter.configure(bg=T["bg"])
        w = max(meter.winfo_width(), 10)
        h = 14
        seg = 60
        db = 20 * np.log10(max(M["rms"], 1e-9))
        frac = min(max((db + 60) / 60.0, 0.0), 1.0)
        live = state["running"] or state["test_stream"] is not None
        for i in range(seg):
            x1 = i * w / seg + 1
            x2 = (i + 1) * w / seg - 1
            on = (i / seg) < frac
            if live and on:
                color = T["green"] if i < seg * 0.75 else (T["amber"] if i < seg * 0.9 else T["red"])
            else:
                color = T["meter_off"]
            meter.create_rectangle(x1, 2, x2, h - 2, fill=color, outline="")
        mdb = 20 * np.log10(max(M["hold"], 1e-9))
        hfrac = min(max((mdb + 60) / 60.0, 0.0), 1.0)
        meter.create_rectangle(hfrac * w - 2, 0, hfrac * w + 2, h, fill=T["text"], outline="")
        if db > -28:
            txt = "偏大"
        elif db > -50:
            txt = "正常"
        elif db > -60:
            txt = "偏小"
        else:
            txt = "静音"
        lbl_lvl.configure(bg=T["bg"], text="输入电平 %d dB · %s" % (int(db) if db > -90 else -90, txt),
                          fg=(T["green"] if txt == "正常" else (T["amber"] if "偏" in txt else T["dim"])))

    # ---------------------------------------------------------------- 主体
    body = tk.Frame(root, bg=T["bg"])
    body.pack(fill="both", expand=True, padx=18, pady=(10, 0))
    body.grid_columnconfigure(0, weight=1)
    body.grid_columnconfigure(1, weight=1)
    body.grid_rowconfigure(0, weight=1)

    def card(col, title_text, accent):
        wrap = tk.Frame(body, bg=T["border"])
        wrap.grid(row=0, column=col, sticky="nsew", padx=(0, 8) if col == 0 else (8, 0))
        inner = tk.Frame(wrap, bg=T["card"])
        inner.pack(fill="both", expand=True, padx=1, pady=1)
        top = tk.Frame(inner, bg=T["card"])
        top.pack(fill="x")
        tk.Label(top, text=title_text, bg=T["card"], fg=accent,
                 font=(FONT, 10, "bold")).pack(side="left", padx=14, pady=(10, 6))
        t = tk.Text(inner, bg=T["card"], fg=T["text"], bd=0, highlightthickness=0,
                    wrap="word", font=(FONT, 13), padx=14, pady=4, spacing1=4, spacing3=6,
                    insertwidth=0)
        t.pack(fill="both", expand=True, padx=4, pady=(0, 10))
        t.configure(state="disabled")
        return t, wrap, inner, top

    left, lw, li, lt = card(0, "原文 / Source", T["dim"])
    right, rw, ri, rt = card(1, "译文 / Translation", T["accent"])
    left.tag_configure("dim", foreground=T["src_text"])
    right.tag_configure("live", foreground=T["live"])

    ui_state = {"partial": False, "tpart": False}

    def insert_pane(w, text, partial, tag=None):
        w.configure(state="normal")
        if partial:
            w.delete("end-2l", "end-1l")
        w.insert("end", text + "\n", tag) if tag else w.insert("end", text + "\n")
        w.see("end")
        w.configure(state="disabled")

    def _flat(t):
        return " ".join((t or "").replace("\u244c", "").split())

    def push_src(text):
        insert_pane(left, _flat(text), ui_state["partial"])
        ui_state["partial"] = True

    def commit_src(text):
        insert_pane(left, _flat(text), ui_state["partial"])
        ui_state["partial"] = False

    def push_dst(text, final):
        text = (text or "").replace("\r", "\n")
        if text.endswith("\u258c"):
            insert_pane(right, _flat(text[:-1]), ui_state["tpart"], "live")
            ui_state["tpart"] = True
        else:
            insert_pane(right, _flat(text), ui_state["tpart"])
            ui_state["tpart"] = False

    # ---------------------------------------------------------------- 底部
    foot = tk.Frame(root, bg=T["bg"])
    foot.pack(fill="x", padx=18, pady=(6, 12))
    status = tk.Label(foot, text="就绪 · 点开始", bg=T["bg"], fg=T["dim"], font=(FONT, 9))
    status.pack(side="left")
    counters = tk.Label(foot, text="", bg=T["bg"], fg=T["dim"], font=(FONT, 9))
    counters.pack(side="right")

    def tick():
        if state["running"] and state["t0"]:
            el = int(time.time() - state["t0"])
            rec = "记录中" if state["rec"] else "未记录"
            counters.configure(text="%02d:%02d   段 %d   译 %d   %s"
                                    % (el // 60, el % 60, state["n_seg"], state["n_tr"], rec))
        root.after(200, tick)


    # ---------------------------------------------------------------- 设备
    def dev_selected():
        return dev_map.get(dev_cb.get(), ("mic", None))

    def open_input(kind, idx, cb_block):
        if idx is None:
            return None, "未选择设备", None
        if kind == "loop":
            try:
                st = LoopbackStream(idx, cb_block, core)
                return st, None, st.rate
            except Exception as e:  # noqa: BLE001
                return None, str(e), None
        holder = {"r": None}

        def cb(indata, frames, t, stat):  # noqa: ANN001, ARG001
            x = indata[:, 0].copy()
            y = holder["r"].process(x) if holder["r"] is not None else x
            cb_block(y)

        stream, err, rate = core.open_input_stream(idx, cb)
        if stream is None:
            return None, err, None
        holder["r"] = None if rate == core.SR else core.Resampler(rate, core.SR)
        return stream, None, rate

    def on_block(y):
        meter_feed(y)
        if state["pipe"] is not None and state["running"]:
            state["pipe"].push_audio(y)

    def stop_test():
        if state["test_stream"] is None:
            return
        try:
            state["test_stream"].stop()
            state["test_stream"].close()
        except Exception:  # noqa: BLE001
            pass
        state["test_stream"] = None
        btn_test.configure(text="试音 / Test", bg=T["btn"])
        btn_test._base = T["btn"]
        if not state["running"] and not state["loading"]:
            set_state("idle")

    def save_test_wav():
        if not testrec["rec"]:
            return None
        try:
            data = np.concatenate(testrec["rec"])
            path = os.path.join(core.app_dir(), "mic_test.wav")
            with wave.open(path, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(int(testrec["rate"]))
                w.writeframes((np.clip(data, -1, 1) * 32767).astype(np.int16).tobytes())
            return path
        except Exception:  # noqa: BLE001
            return None
        finally:
            testrec["rec"] = []
            testrec["n"] = 0

    def toggle_test():
        if state["test_stream"] is not None:
            stop_test()
            saved = save_test_wav()
            status.configure(text="试音结束，录音已存为 mic_test.wav" if saved else "试音结束")
            return
        if state["running"] or state["loading"]:
            status.configure(text="正在翻译中，先停止再试音")
            return
        kind, idx = dev_selected()
        if idx is None or not devices:
            status.configure(text="没有可用输入设备")
            return
        M["peak_max"] = 0.0
        stream, err, rate = open_input(kind, idx, meter_feed)
        if stream is None:
            status.configure(text="打开设备失败：%s" % err)
            set_state("error")
            return
        state["test_stream"] = stream
        testrec["rate"] = int(rate or 48000)
        testrec["rec"] = []
        testrec["n"] = 0
        btn_test.configure(text="停止试音 / Stop", bg=T["accent"])
        btn_test._base = T["accent"]
        set_state("test")
        if kind == "loop":
            status.configure(text="正在试听系统声音：播放一段视频/音乐，看电平条是否跳动")
        else:
            status.configure(text="试音中：对着麦克风说话，电平条变绿并显示「正常」即可")

    btn_test.configure(command=toggle_test)

    # ---------------------------------------------------------------- 记录
    def start_record():
        if state["rec"] is not None:
            return
        state["rec"] = Recorder(paths(), src_cb.get(), tgt_cb.get())
        btn_rec.configure(text="记录 开 / Record ON", bg=T["ok_bg"], fg=T["ok_fg"])
        btn_rec._base = T["ok_bg"]

    def stop_record():
        state["rec"] = None
        btn_rec.configure(text="记录 关 / Record OFF", bg=T["btn"], fg=T["dim"])
        btn_rec._base = T["btn"]

    def toggle_record():
        state["record"] = not state["record"]
        if state["record"]:
            start_record()
            status.configure(text="记录已打开 → recordings 文件夹")
        else:
            stop_record()
            status.configure(text="记录已关闭")

    # ---------------------------------------------------------------- 开始/停止
    def code_of(cb, default="auto"):
        return L2C.get(cb.get(), default)

    def set_enabled(running):
        btn_start.configure(state="disabled" if running else "normal",
                            text="聆听中" if running else "▶  开始",
                            bg=T["ok_bg"] if running else T["green"])
        btn_stop.configure(state="normal" if running else "disabled",
                           bg=T["red"] if running else T["btn"])
        btn_test.configure(state="disabled" if running else "normal")

    def stop():
        state["loading"] = False
        if state["stream"] is not None:
            try:
                state["stream"].stop()
                state["stream"].close()
            except Exception:  # noqa: BLE001
                pass
            state["stream"] = None
        if state["pipe"] is not None:
            try:
                state["pipe"].stop()
            except Exception:  # noqa: BLE001
                pass
            state["pipe"] = None
        state["running"] = False
        set_state("stopped")
        set_enabled(False)
        status.configure(text="已停止")

    def start():
        if state["running"] or state["loading"]:
            return
        stop_test()
        kind, idx = dev_selected()
        if idx is None or not devices:
            status.configure(text="没有可用输入设备")
            set_state("error")
            return
        state["src_kind"] = kind
        M["peak_max"] = 0.0
        eng = "streaming" if eng_cb.get().startswith("流式") else "multilingual"
        if state["record"] and state["rec"] is None:
            start_record()
        pipe = core.Pipeline(
            asr_mode=eng,
            source_lang=code_of(src_cb, "auto"),
            target_lang=code_of(tgt_cb, "en"),
            on_partial=lambda t: disp.put(("partial", t)),
            on_source=lambda t, ms: disp.put(("source", t)),
            on_target=lambda t, ms: disp.put(("target", t)),
            on_status=lambda t: disp.put(("status", t)),
        )
        state["pipe"] = pipe
        stream, err, rate = open_input(kind, idx, on_block)
        if stream is None:
            status.configure(text="打开输入失败：%s" % err)
            set_state("error")
            state["pipe"] = None
            return
        state["stream"] = stream
        state["loading"] = True
        set_state("loading")
        set_enabled(True)
        if kind == "loop":
            status.configure(text="正在抓取系统声音（%d Hz），加载引擎…播放视频即可翻译" % (rate or 0))
        else:
            status.configure(text="麦克风已打开（%d Hz），正在加载引擎…" % (rate or 0))

        def work():
            try:
                pipe.load()
                disp.put(("loaded", rate))
            except Exception as e:  # noqa: BLE001
                disp.put(("loadfail", str(e)))

        threading.Thread(target=work, daemon=True).start()

    btn_start.configure(command=start)
    btn_stop.configure(command=stop)
    set_enabled(False)


    # ---------------------------------------------------------------- 投屏
    def menu_proj():
        menu = tk.Menu(root, tearoff=0, bg=T["panel"], fg=T["text"],
                       activebackground=T["accent"], activeforeground="#ffffff",
                       font=(FONT, 10), bd=0)
        for i, (x, y, w, h) in enumerate(_monitors()):
            menu.add_command(label="显示器 %d 全屏（%dx%d）" % (i + 1, w, h),
                             command=lambda i=i: (SET.update(monitor=i), save_set(),
                                                  proj.open(i, True),
                                                  status.configure(
                                                      text="已投屏到显示器 %d · Esc 退出" % (i + 1))))
        menu.add_separator()
        menu.add_command(label="窗口模式（不占满屏）",
                         command=lambda: (proj.open(SET.get("monitor", 0), False),
                                          status.configure(text="投屏窗口模式 · Esc 关闭")))
        menu.add_command(label="关闭投屏", command=proj.close)
        try:
            menu.tk_popup(root.winfo_pointerx(), root.winfo_pointery())
        finally:
            menu.grab_release()

    def pick_color(key, title):
        cur = SET.get(key, "#ffffff")
        rgb, code = colorchooser.askcolor(color=cur, title=title)
        if code:
            SET[key] = code
            save_set()

    def settings_dialog():
        dlg = tk.Toplevel(root)
        dlg.title("投屏设置 / Screen settings")
        dlg.configure(bg=T["bg"])
        dlg.geometry("460x620")
        dlg.transient(root)
        dlg.attributes("-topmost", True)

        tk.Label(dlg, text="字幕样式", bg=T["bg"], fg=T["text"],
                 font=(FONT, 13, "bold")).pack(anchor="w", padx=20, pady=(16, 2))
        tk.Label(dlg, text="改动立即生效，并会记住", bg=T["bg"], fg=T["dim"],
                 font=(FONT, 9)).pack(anchor="w", padx=20, pady=(0, 12))

        def section(text):
            tk.Label(dlg, text=text, bg=T["bg"], fg=T["dim"],
                     font=(FONT, 9)).pack(anchor="w", padx=20, pady=(10, 2))

        # 显示器
        section("显示器")
        mons = _monitors()
        mon_cb = ttk.Combobox(dlg, values=["显示器 %d（%dx%d）" % (i + 1, m[2], m[3])
                                           for i, m in enumerate(mons)],
                              state="readonly", font=(FONT, 10))
        mon_cb.current(min(SET.get("monitor", 0), len(mons) - 1))
        mon_cb.pack(fill="x", padx=20)

        def apply_mon(*_a):
            SET["monitor"] = mon_cb.current()
            save_set()
        mon_cb.bind("<<ComboboxSelected>>", apply_mon)

        # 显示内容
        section("显示内容")
        mode_var = tk.StringVar(value=SET.get("mode", "tgt"))
        rowm = tk.Frame(dlg, bg=T["bg"])
        rowm.pack(anchor="w", padx=20)
        for val, txt in (("tgt", "仅译文"), ("both", "原文+译文"), ("src_only", "仅原文")):
            tk.Radiobutton(rowm, text=txt, value=val, variable=mode_var, bg=T["bg"],
                           fg=T["text"], selectcolor=T["panel"], activebackground=T["bg"],
                           activeforeground=T["text"], font=(FONT, 10), bd=0,
                           highlightthickness=0).pack(side="left", padx=(0, 12))

        # 背景
        section("背景")
        bg_var = tk.StringVar(value="clear" if SET.get("clear", True) else "solid")
        rowb = tk.Frame(dlg, bg=T["bg"])
        rowb.pack(anchor="w", padx=20)
        for val, txt in (("clear", "完全透明（无边框）"), ("solid", "纯色底")):
            tk.Radiobutton(rowb, text=txt, value=val, variable=bg_var, bg=T["bg"],
                           fg=T["text"], selectcolor=T["panel"], activebackground=T["bg"],
                           activeforeground=T["text"], font=(FONT, 10), bd=0,
                           highlightthickness=0).pack(side="left", padx=(0, 12))

        strip_var = tk.BooleanVar(value=SET.get("strip", True))

        def on_strip():
            SET["strip"] = bool(strip_var.get())
            save_set()
        tk.Checkbutton(dlg, text="铺满整屏（不勾选＝只占底部一条，不挡你操作电脑）",
                       variable=strip_var, command=on_strip, bg=T["bg"], fg=T["text"],
                       selectcolor=T["panel"], activebackground=T["bg"],
                       activeforeground=T["text"], font=(FONT, 10), bd=0,
                       highlightthickness=0).pack(anchor="w", padx=20, pady=(6, 0))

        def apply_bg(*_a):
            SET["clear"] = bg_var.get() == "clear"
            save_set()
        bg_var.trace_add("write", apply_bg)

        # 颜色
        section("字体颜色")
        rowc = tk.Frame(dlg, bg=T["bg"])
        rowc.pack(anchor="w", padx=20)
        for key, txt in (("color_tgt", "译文颜色"), ("color_src", "原文颜色")):
            b = tk.Button(rowc, text="%s  ■" % txt, bg=T["panel"], fg=SET.get(key, "#ffffff"),
                          bd=0, padx=12, pady=5, cursor="hand2",
                          font=(FONT, 10), activebackground=T["panel"],
                          command=lambda k=key, t=txt: (pick_color(k, t), dlg.destroy(),
                                                        settings_dialog()))
            b.pack(side="left", padx=(0, 10))
        b2 = tk.Button(rowc, text="背景色  ■", bg=T["panel"], fg=SET.get("bg", "#000000"),
                       bd=0, padx=12, pady=5, cursor="hand2", font=(FONT, 10),
                       activebackground=T["panel"],
                       command=lambda: (pick_color("bg", "背景色"),
                                        SET.update(clear=False, **{"clear": False}),
                                        save_set(), dlg.destroy(), settings_dialog()))
        b2.pack(side="left")

        # 透明度
        rowa = tk.Frame(dlg, bg=T["bg"])
        rowa.pack(fill="x", padx=20, pady=(12, 0))
        tk.Label(rowa, text="整体透明度（越低越透）", bg=T["bg"], fg=T["dim"],
                 font=(FONT, 9)).pack(side="left")
        a_var = tk.DoubleVar(value=float(SET.get("alpha", 0.92)))
        a_lbl = tk.Label(rowa, text="%d%%" % int(a_var.get() * 100), bg=T["bg"],
                         fg=T["accent"], font=(FONT, 10, "bold"))
        a_lbl.pack(side="right")

        def on_alpha(_v=None):
            SET["alpha"] = round(float(a_var.get()), 2)
            a_lbl.configure(text="%d%%" % int(SET["alpha"] * 100))
            save_set()
        tk.Scale(dlg, from_=0.2, to=1.0, resolution=0.01, orient="horizontal",
                 variable=a_var, bg=T["bg"], fg=T["text"], troughcolor=T["meter_off"],
                 activebackground=T["accent"], highlightthickness=0, bd=0, showvalue=False,
                 sliderlength=20, width=10, command=on_alpha).pack(fill="x", padx=20)

        # 字号
        rowz = tk.Frame(dlg, bg=T["bg"])
        rowz.pack(fill="x", padx=20, pady=(10, 0))
        tk.Label(rowz, text="字号", bg=T["bg"], fg=T["dim"], font=(FONT, 9)).pack(side="left")
        sz_var = tk.IntVar(value=int(SET.get("size", 34)))
        sz_lbl = tk.Label(rowz, text=str(sz_var.get()), bg=T["bg"], fg=T["accent"],
                          font=(FONT, 10, "bold"))
        sz_lbl.pack(side="right")

        def on_size(_v=None):
            SET["size"] = int(sz_var.get())
            sz_lbl.configure(text=str(SET["size"]))
            save_set()
        tk.Scale(dlg, from_=16, to=72, resolution=1, orient="horizontal", variable=sz_var,
                 bg=T["bg"], fg=T["text"], troughcolor=T["meter_off"],
                 activebackground=T["accent"], highlightthickness=0, bd=0, showvalue=False,
                 sliderlength=20, width=10, command=on_size).pack(fill="x", padx=20)

        brow = tk.Frame(dlg, bg=T["bg"])
        brow.pack(fill="x", padx=20, pady=(18, 12))
        mkbtn(brow, "应用到投屏",
              lambda: (proj.open(SET.get("monitor", 0), True),
                       status.configure(text="已投屏 · Esc 退出")),
              "accent", size=9).pack(side="left")
        mkbtn(brow, "关闭", dlg.destroy, "ghost", size=9).pack(side="right")

        def on_mode(*_a):
            SET["mode"] = mode_var.get()
            save_set()
        mode_var.trace_add("write", on_mode)

    # ---------------------------------------------------------------- 主题
    def apply_theme(name):
        old = dict(T)
        new = THEMES.get(name, THEMES["dark"])
        T.clear()
        T.update(new)
        SET["theme"] = name
        _save_set(set_path, SET)
        cmap = {}
        for k, v in old.items():
            if k in new and new[k] != v:
                cmap[v] = new[k]

        def walk(w):
            yield w
            for c in w.winfo_children():
                yield from walk(c)

        opts = ("bg", "fg", "activebackground", "activeforeground", "highlightbackground",
                "highlightcolor", "selectbackground", "selectforeground", "troughcolor",
                "insertbackground")
        for w in walk(root):
            for o in opts:
                try:
                    cur = str(w.cget(o))
                except Exception:  # noqa: BLE001
                    continue
                tgt = cmap.get(cur)
                if tgt and tgt != cur:
                    try:
                        w.configure(**{o: tgt})
                    except Exception:  # noqa: BLE001
                        pass
            if isinstance(w, tk.Button) and hasattr(w, "_kind"):
                k = w._kind
                base = {"primary": T["green"], "danger": T["red"], "accent": T["accent"],
                        "ghost": T["btn"], "ok": T["ok_bg"]}.get(k, T["btn"])
                w._base = base
                try:
                    w.configure(bg=base, activebackground=base)
                except Exception:  # noqa: BLE001
                    pass
        style_combo()
        left.tag_configure("dim", foreground=T["src_text"])
        right.tag_configure("live", foreground=T["live"])
        root.configure(bg=T["bg"])
        set_state(state["kind"])
        draw_meter()
        status.configure(bg=T["bg"], fg=T["dim"])
        counters.configure(bg=T["bg"], fg=T["dim"])
        lbl_lvl.configure(bg=T["bg"])

    # ---------------------------------------------------------------- 热切换
    def live_change(*_a):
        p = state["pipe"]
        if not state["running"] or p is None:
            return
        src, tgt = code_of(src_cb), code_of(tgt_cb)
        eng = "streaming" if eng_cb.get().startswith("流式") else "multilingual"
        ui_state["partial"] = False
        ui_state["tpart"] = False
        status.configure(text="正在切换…")
        p.set_target_lang(tgt)

        def work():
            try:
                p.set_engine(eng)
                p.set_source_lang(src)
                disp.put(("switched", "%s → %s" % (src_cb.get(), tgt_cb.get())))
            except Exception as e:  # noqa: BLE001
                disp.put(("status", "切换失败：%s" % e))

        threading.Thread(target=work, daemon=True).start()

    for cb in (src_cb, tgt_cb, eng_cb):
        cb.bind("<<ComboboxSelected>>", live_change)

    # ---------------------------------------------------------------- 事件泵
    def pump():
        try:
            while True:
                kind, payload = disp.get_nowait()
                if kind == "source":
                    state["n_seg"] += 1
                    state["last_src"] = payload
                    commit_src(payload)
                    proj.push(source=payload, final=True)
                elif kind == "partial":
                    if payload:
                        push_src(payload)
                        proj.push(source=payload)
                elif kind == "target":
                    if payload.endswith("\u258c"):
                        push_dst(payload, False)
                        proj.push(target=payload[:-1])
                    else:
                        push_dst(payload, True)
                        state["n_tr"] += 1
                        proj.push(target=payload, final=True)
                        if state["rec"] is not None:
                            state["rec"].add(state["last_src"], payload)
                elif kind == "loaded":
                    state.update(running=True, loading=False, t0=time.time(),
                                 n_seg=0, n_tr=0)
                    set_state("running")
                    if state["src_kind"] == "loop":
                        status.configure(text="正在翻译系统声音 · 播放视频/音乐即可出字幕")
                    else:
                        status.configure(text="正在聆听 · 说话即可出字幕")
                elif kind == "loadfail":
                    status.configure(text="加载失败：%s" % payload)
                    set_state("error")
                    stop()
                elif kind == "switched":
                    commit_src("———— 已切换：%s ————" % payload)
                    push_dst("———— 已切换：%s ————" % payload, True)
                    ui_state["partial"] = False
                    ui_state["tpart"] = False
                    status.configure(text="已切换：%s" % payload)
                elif kind == "status":
                    status.configure(text=payload)
        except queue.Empty:
            pass
        draw_meter()
        tick()
        if (state["running"] and state["src_kind"] == "loop"
                and time.time() - state["t0"] > 6 and M["peak_max"] < 1e-5
                and state.get("kind") == "running"):
            state["kind"] = "warn"
            status.configure(text="系统声音没有声音：换一个输出端点，或关闭音频增强，或改用 VB-CABLE")
        root.after(70, pump)

    def on_close():
        try:
            proj.close()
        except Exception:  # noqa: BLE001
            pass
        stop_test()
        stop()
        stop_record()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.bind("<Escape>", lambda e: proj.close())

    def prewarm():
        try:
            disp.put(("status", "正在后台启动翻译服务…（约 10~30 秒）"))
            srv = core.get_server(status=lambda t: disp.put(("status", t)))
            if not srv.ensure():
                disp.put(("status", "翻译服务启动失败，点开始时将重试"))
                return
            disp.put(("status", "翻译服务已就绪，正在预热…"))
            try:
                core.MTClient().warmup()
            except Exception:  # noqa: BLE001
                pass
            disp.put(("status", "引擎就绪 · 可点开始"))
        except Exception as e:  # noqa: BLE001
            disp.put(("status", "引擎准备失败：%s" % e))

    if SET.get("theme") == "light":
        apply_theme("light")

    threading.Thread(target=prewarm, daemon=True).start()
    root.after(80, pump)

    auto = os.environ.get("HYSIMUL_AUTO", "")
    if auto:
        auto_path = os.path.join(core.app_dir(), "auto_result.txt")

        def _dump():
            try:
                src = left.get("1.0", "end").strip()
                dst = right.get("1.0", "end").strip()
                st = state.get("stream")
                frames = getattr(st, "frames", None)
                with open(auto_path, "w", encoding="utf-8") as f:
                    f.write("=== 原文 ===\n%s\n\n=== 译文 ===\n%s\n\n=== 状态 ===\n%s\n"
                            "=== 电平 ===\npeak=%.4f frames=%s kind=%s\n"
                            % (src, dst, status.cget("text"), M["peak_max"], frames,
                               state.get("src_kind")))
            except Exception:  # noqa: BLE001
                pass

        def _auto():
            src_env = os.environ.get("HYSIMUL_AUTO_SRC", "")
            tgt_env = os.environ.get("HYSIMUL_AUTO_TGT", "")
            if src_env in LANGS:
                src_cb.set(LANGS[src_env])
            elif src_env:
                src_cb.set(AUTO)
            if tgt_env in LANGS:
                tgt_cb.set(LANGS[tgt_env])
            for i, name in enumerate(devices):
                if auto.lower() in name.lower():
                    dev_cb.current(i)
                    disp.put(("status", "自动选择设备：%s" % name))
                    break
            start()

        def _tick_dump():
            _dump()
            root.after(5000, _tick_dump)

        root.after(1500, _auto)
        if os.environ.get("HYSIMUL_AUTO_PROJ"):
            def _auto_proj():
                SET.update(clear=True, alpha=0.72, size=30, mode="both", strip=True)
                proj.open(SET.get("monitor", 0), True)
            root.after(14000, _auto_proj)
        root.after(6000, _tick_dump)
        quit_at = float(os.environ.get("HYSIMUL_AUTO_QUIT", "0") or 0)
        if quit_at > 0:
            root.after(int(quit_at * 1000), lambda: (_dump(), on_close()))

    shot = os.environ.get("HYSIMUL_SHOT", "")
    if shot == "dialog":
        root.after(1200, settings_dialog)
    elif shot == "proj":
        def _demo():
            SET.update(mode="tgt", size=40, clear=True, alpha=1.0)
            proj.restyle()
            proj.open(0, True)
            proj.push(source="大家早上好。今天我来讲讲人工智能在教育里的最新应用。",
                      target="Good morning everyone. Today I'll present the latest applications of AI in education.",
                      final=True)
        root.after(1200, _demo)
    elif shot == "light":
        root.after(600, lambda: apply_theme("light"))
    elif shot == "smoke":
        root.after(1500, on_close)

    root.mainloop()
    return 0

