# -*- coding: utf-8 -*-
"""EOSA 执法机构报告填写器 / EOSA Report Generator

左侧填写、右侧实时预览；日期带日历下拉与 MM/DD/YYYY 预览；嫌疑人可增删。
导出 PDF / PNG / TXT / DOCX。
"""

import calendar as calendar_mod
import hashlib
import os
import re
import sys
import tempfile
import time
import traceback
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread
from time import monotonic

import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageDraw, ImageFilter, ImageOps, ImageTk

import institution as profiles
from institution_entry import InstitutionEntry, center_over, logo_path
import report_export as rx
from release_update import (
    UpdateCancelledError,
    UpdateCheckError,
    UpdateDownloadError,
    UpdateInstallError,
    can_self_update,
    check_for_update,
    consume_update_notes,
    download_update,
    format_release_notes,
    ensure_writable_install_dir,
    install_update,
)
from report_export import resource_path

APP_NAME = "EOSA 执法机构报告填写器"
APP_NAME_EN = "EOSA REPORT GENERATOR"
APP_VERSION = "v0.3.1"

NAVY = profiles.POLICE_PALETTE.primary
BG = "#F2F5F8"
CARD = "#FFFFFF"
BORDER = "#D7DEE7"
TEXT = "#171717"
INK = "#000000"
MUTED = "#737373"
PREVIEW_BG = "#E8ECF2"
GREEN = "#2E7D5B"

FONT_CN = "方正小标宋简体"
FONT_CN_FALLBACK = ("Microsoft YaHei UI", "微软雅黑", "SimSun")
FONT_EN = "Times New Roman"

# 屏幕正文用更清晰的非衬线中文字体，标题仍用小标宋保持公文体例
UI_FONT = "Microsoft YaHei UI"
UI_FONT_FALLBACK = ("微软雅黑", "SimHei", "SimSun")

RADIUS = 8
CARD_RADIUS = 12

SCROLL_W = 16      # 自绘滚动条整宽
SCROLL_TRACK = 12  # 轨道宽（滑块同宽，严丝合缝）
FORM_WIDTH = 730


def institution_palette(widget):
    return getattr(widget.nametowidget("."), "institution_palette", profiles.POLICE_PALETTE)


def apply_surface_palette(widget, palette):
    if not isinstance(widget, (tk.Frame, tk.Canvas, tk.Label, tk.Entry, tk.Text, tk.Button, tk.Radiobutton)):
        return
    if not hasattr(widget, "_surface_colors"):
        roles = {BG: "workspace", CARD: "surface", BORDER: "outline", PREVIEW_BG: "preview", "#E9EEF4": "outline"}
        base = {option: widget.cget(option) for option in ("background", "activebackground", "highlightbackground")
                if option in widget.keys()}
        widget._surface_colors = {option: (color, roles[color]) for option, color in base.items() if color in roles}
    colors = {option: original if palette is profiles.POLICE_PALETTE else getattr(palette, role)
              for option, (original, role) in widget._surface_colors.items()}
    if colors:
        widget.configure(**colors)


def resolve_fonts(root):
    """按系统实际字体族选定中文字体，缺字体时回退。"""
    global FONT_CN, UI_FONT
    try:
        families = set(tkfont.families(root))
    except tk.TclError:
        return
    for name in ("Microsoft YaHei UI",) + UI_FONT_FALLBACK:
        if name in families:
            UI_FONT = name
            break
    for name in (FONT_CN,) + FONT_CN_FALLBACK:
        if name in families:
            FONT_CN = name
            return



# ---------------------------------------------------------------- 圆角绘制

_ROUND_CACHE = {}


def rounded_photo(width: int, height: int, radius: int = RADIUS,
                  border: str = BORDER, fill: str = CARD, thickness: int = 2):
    """生成圆角矩形（白底 + 描边）的 PhotoImage，按尺寸缓存。"""
    width, height = max(6, int(width)), max(6, int(height))
    key = (width, height, radius, border, fill, thickness)
    cached = _ROUND_CACHE.get(key)
    if cached is not None:
        return cached

    scale = 2
    img = Image.new("RGBA", (width * scale, height * scale), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    pad = thickness * scale
    draw.rounded_rectangle(
        [pad, pad, width * scale - pad, height * scale - pad],
        radius=radius * scale,
        fill=fill,
        outline=border,
        width=thickness * scale,
    )
    img = img.resize((width, height), Image.LANCZOS)
    photo = ImageTk.PhotoImage(img)
    if len(_ROUND_CACHE) > 400:
        _ROUND_CACHE.clear()
    _ROUND_CACHE[key] = photo
    return photo


_CARD_CACHE = {}


def card_photo(width, height, radius=CARD_RADIUS, *, palette=profiles.POLICE_PALETTE):
    """带柔和投影的白卡片底图；卡片右侧 4px、底部留出投影空间。"""
    width, height = max(20, int(width)), max(20, int(height))
    key = (width, height, radius, palette)
    cached = _CARD_CACHE.get(key)
    if cached is not None:
        return cached

    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    shade = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shade)
    sd.rounded_rectangle([4, 6, width - 4, height - 8], radius=radius,
                         fill=(150, 168, 190, 70))
    shade = shade.filter(ImageFilter.GaussianBlur(6))
    img = Image.alpha_composite(img, shade)

    body = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    bd = ImageDraw.Draw(body)
    bd.rounded_rectangle([4, 2, width - 4, height - 8], radius=radius,
                         fill=palette.surface, outline=palette.outline, width=2)
    img = Image.alpha_composite(img, body)

    photo = ImageTk.PhotoImage(img)
    if len(_CARD_CACHE) > 200:
        _CARD_CACHE.clear()
    _CARD_CACHE[key] = photo
    return photo


class RoundBar(tk.Canvas):
    """自绘胶囊滚动条：浅轨道 + 同宽滑块，悬停加深，可拖动可滚轮。"""

    def __init__(self, parent, command=None, width=SCROLL_W, bg=BG, track="#E6EBF2"):
        super().__init__(parent, width=width, bg=bg, highlightthickness=0, bd=0)
        self.command = command
        self.bg = bg
        self.track = track
        self._base_track = track
        self.first, self.last = 0.0, 1.0
        self.hover = False
        self.drag = None
        self._photos = []
        self.bind("<Configure>", lambda _e: self.redraw())
        self.bind("<Enter>", lambda _e: self._set_hover(True))
        self.bind("<Leave>", lambda _e: self._set_hover(False))
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._motion)
        self.bind("<ButtonRelease-1>", lambda _e: setattr(self, "drag", None))
        self.bind("<MouseWheel>", self._wheel)

    def set(self, first, last):
        self.first, self.last = float(first), float(last)
        self.redraw()

    def _apply_palette(self, palette):
        self.track = self._base_track if palette is profiles.POLICE_PALETTE else palette.selection
        self.redraw()

    def _set_hover(self, on):
        if self.hover == on:
            return
        self.hover = on
        self.redraw()

    def _wheel(self, event):
        if self.command:
            self.command("scroll", int(-1 * (event.delta / 120)), "units")
        return "break"

    def _geometry(self):
        h = max(1, self.winfo_height())
        span = max(0.0, self.last - self.first)
        thumb = max(30, int(h * span))
        thumb = min(thumb, h)
        top = int(h * self.first)
        top = max(0, min(h - thumb, top))
        return h, thumb, top

    def redraw(self):
        self.delete("all")
        self._photos = []
        w = self.winfo_width()
        h = self.winfo_height()
        if w < 6 or h < 10:
            return
        track_w = min(w, SCROLL_TRACK)
        radius = track_w // 2
        track_photo = rounded_photo(track_w, h, radius, self.track, self.track, 1)
        self._photos.append(track_photo)
        self.create_image(w // 2, h // 2, image=track_photo)

        _h, thumb_h, top = self._geometry()
        if self.last - self.first >= 0.999:
            return
        color = "#8FA3B8" if self.hover else "#A3B3C6"
        thumb = rounded_photo(track_w, thumb_h, radius, color, color, 1)
        self._photos.append(thumb)
        self.create_image(w // 2, top + thumb_h // 2, image=thumb)

    def _press(self, event):
        _h, thumb, top = self._geometry()
        if top <= event.y <= top + thumb:
            self.drag = (event.y - top, thumb)
        else:
            self.drag = (thumb // 2, thumb)
            self._to(event.y)
        return "break"

    def _motion(self, event):
        if self.drag:
            self._to(event.y)
        return "break"

    def _to(self, y):
        h, thumb, _top = self._geometry()
        offset = self.drag[0] if self.drag else thumb // 2
        pos = (y - offset) / max(1, h - thumb)
        span = self.last - self.first
        first = max(0.0, min(1.0 - span, pos * (1.0 - span)))
        if self.command:
            self.command("moveto", first)
        return "break"


def _forward_form_wheel(widget, event):
    parent = widget.master
    while parent is not None:
        if isinstance(parent, tk.Canvas) and parent.cget("yscrollcommand"):
            parent.event_generate("<MouseWheel>", delta=event.delta)
            break
        parent = parent.master
    return "break"


# ---------------------------------------------------------------- 圆角输入框

class RoundInput(tk.Frame):
    """圆角输入框（单行 / 多行），聚焦时描边变深蓝。"""

    def __init__(self, parent, kind="entry", height=38, lines=3, hint="",
                 on_change=None, bg=CARD, width=150):
        super().__init__(parent, bg=bg)
        self.kind = kind
        self.on_change = on_change
        self.hint = hint
        self._hinted = False
        self._photo = None
        self.border_color = BORDER

        lines_height = lines * 24 + 22 if kind == "text" else height
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0,
                                height=lines_height, width=width)
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.background = self.canvas.create_image(0, 0, anchor="nw")

        entry_font = (UI_FONT, 11)
        palette = institution_palette(self)
        if kind == "entry":
            self.widget = tk.Entry(
                self.canvas, font=entry_font, bg=CARD, fg=TEXT, bd=0,
                relief=tk.FLAT, highlightthickness=0, insertbackground=palette.primary,
                selectbackground=palette.interaction, selectforeground="#FFFFFF",
            )
            self.window = self.canvas.create_window(14, 19, window=self.widget, anchor="w", width=80)
        else:
            self.widget = tk.Text(
                self.canvas, font=entry_font, bg=CARD, fg=TEXT, bd=0,
                relief=tk.FLAT, highlightthickness=0, insertbackground=palette.primary,
                selectbackground=palette.interaction, selectforeground="#FFFFFF",
                wrap=tk.WORD, padx=0, pady=0, spacing1=2, spacing3=2,
            )
            self.window = self.canvas.create_window(14, 10, window=self.widget, anchor="nw", width=80)

        self.canvas.bind("<Configure>", lambda _e: self._layout())
        self.canvas.bind("<Button-1>", lambda _e: self.focus())
        self.widget.bind("<FocusIn>", self._on_focus_in)
        self.widget.bind("<FocusOut>", self._on_focus_out)
        self.widget.bind("<KeyRelease>", lambda _e: self._changed())
        if kind == "text":
            self.widget.bind("<MouseWheel>", lambda event: _forward_form_wheel(self, event))

        if hint:
            self._show_hint()

    # -- 绘制
    def _layout(self, force=False):
        w = self.canvas.winfo_width()
        h = self.canvas.winfo_height()
        if w < 8 or h < 8:
            return
        palette = institution_palette(self)
        size = (w, h, self.border_color, palette.surface)
        if not force and size == getattr(self, "_last_size", None) and self._photo is not None:
            return
        self._last_size = size
        self._photo = rounded_photo(w, h, RADIUS, self.border_color, palette.surface)
        self.canvas.itemconfigure(self.background, image=self._photo)
        if self.kind == "entry":
            self.canvas.coords(self.window, 14, h // 2)
            self.canvas.itemconfigure(self.window, width=max(30, w - 26))
        else:
            self.canvas.coords(self.window, 14, 10)
            self.canvas.itemconfigure(self.window, width=max(30, w - 26), height=max(20, h - 20))

    def _set_border(self, color):
        if self.border_color == color:
            return
        self.border_color = color
        self._layout(force=True)

    # -- 占位提示
    def _show_hint(self):
        if self.kind == "entry":
            self.widget.delete(0, tk.END)
            self.widget.insert(0, self.hint)
        else:
            self.widget.delete("1.0", tk.END)
            self.widget.insert("1.0", self.hint)
        self.widget.configure(fg=MUTED)
        self._hinted = True

    def _clear_hint(self):
        if not self._hinted:
            return
        if self.kind == "entry":
            self.widget.delete(0, tk.END)
        else:
            self.widget.delete("1.0", tk.END)
        self.widget.configure(fg=TEXT)
        self._hinted = False

    def _on_focus_in(self, _event):
        self._set_border(institution_palette(self).primary)
        if self._hinted:
            self._clear_hint()

    def _apply_palette(self, palette):
        self.widget.configure(insertbackground=palette.primary, selectbackground=palette.interaction)
        self.border_color = palette.primary if self.focus_get() == self.widget else palette.outline
        self._layout()

    def _on_focus_out(self, _event):
        self._set_border(institution_palette(self).outline)
        if self.hint and not self.get():
            self._show_hint()
        self._changed()

    def _changed(self):
        if self.on_change:
            self.on_change()

    # -- 取值 / 赋值
    def get(self) -> str:
        if self._hinted:
            return ""
        if self.kind == "entry":
            return self.widget.get().strip()
        return self.widget.get("1.0", tk.END).strip()

    def set(self, value):
        if self._hinted:
            self._clear_hint()
        text = "" if value is None else str(value)
        if self.kind == "entry":
            self.widget.delete(0, tk.END)
            self.widget.insert(0, text)
        else:
            self.widget.delete("1.0", tk.END)
            self.widget.insert("1.0", text)
        if self.hint and not text:
            self._show_hint()

    def clear(self):
        self.set("")

    def focus(self):
        self.widget.focus_set()


# ---------------------------------------------------------------- 圆角勾选框

class CheckField(tk.Frame):
    """自绘勾选框：与输入框同一套圆角描边，左侧方框 + 右侧两行说明，整块可点。"""

    BOX = 18

    def __init__(self, parent, text="", sub="", variable=None, on_change=None,
                 bg=CARD, width=150, height=38):
        super().__init__(parent, bg=bg)
        self.text = text
        self.sub = sub
        self.var = variable if variable is not None else tk.BooleanVar(value=False)
        self.on_change = on_change
        self.border_color = BORDER
        self.hover = False
        self.focused = False
        self._bg_photo = None
        self._box_photo = None
        self._last_key = None
        self._tick = None

        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0,
                                height=height, width=width, cursor="hand2")
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.bg_image = self.canvas.create_image(0, 0, anchor="nw")
        self.box_image = self.canvas.create_image(14, 0, anchor="nw")
        self.label = self.canvas.create_text(46, 0, anchor="w", text=text,
                                             font=(UI_FONT, 11), fill=MUTED)
        self.sub_label = None
        if sub:
            self.sub_label = self.canvas.create_text(46, 0, anchor="w", text=sub,
                                                     font=(UI_FONT, 11), fill=MUTED)

        self.canvas.bind("<Configure>", lambda _e: self._layout(force=True))
        self.canvas.bind("<Button-1>", self._toggle)
        self.canvas.bind("<Enter>", lambda _e: self._set_hover(True))
        self.canvas.bind("<Leave>", lambda _e: self._set_hover(False))
        # 键盘可达：Tab 能落到勾选框上，空格 / 回车切换
        self.canvas.configure(takefocus=1)
        self.canvas.bind("<space>", self._toggle)
        self.canvas.bind("<Return>", self._toggle)
        self.canvas.bind("<KP_Enter>", self._toggle)
        self.canvas.bind("<FocusIn>", lambda _e: self._set_focus(True))
        self.canvas.bind("<FocusOut>", lambda _e: self._set_focus(False))
        self.var.trace_add("write", lambda *_: self._layout(force=True))

    # -- 绘制
    def _layout(self, force=False):
        w = self.canvas.winfo_width()
        h = self.canvas.winfo_height()
        if w < 8 or h < 8:
            return
        checked = bool(self.var.get())
        lit = self.hover or self.focused
        palette = institution_palette(self)
        key = (w, h, checked, self.focused, self.hover, palette)
        if not force and key == self._last_key:
            return
        self._last_key = key

        self.border_color = (palette.primary if self.focused else
                             palette.interaction if checked or self.hover else palette.outline)
        self._bg_photo = rounded_photo(w, h, RADIUS, self.border_color, palette.surface)
        self.canvas.itemconfigure(self.bg_image, image=self._bg_photo)

        box = self.BOX
        self._box_photo = rounded_photo(
            box, box, 5,
            palette.primary if checked else ("#B9C6D4" if lit else palette.outline),
            palette.primary if checked else palette.surface, thickness=2)
        self.canvas.itemconfigure(self.box_image, image=self._box_photo)
        bx, by = 14, (h - box) // 2
        self.canvas.coords(self.box_image, bx, by)

        if self._tick is not None:
            self.canvas.delete(self._tick)
            self._tick = None
        if checked:
            self._tick = self.canvas.create_line(
                bx + 4, by + 8, bx + 7, by + 11.5, bx + 12, by + 4.5,
                fill="#FFFFFF", width=2, capstyle="round", joinstyle="round")

        if self.sub_label is not None:
            self.canvas.coords(self.label, 46, h // 2)
            box_left, _t, box_right, _b = self.canvas.bbox(self.label)
            self.canvas.coords(self.sub_label, box_right + 6, h // 2)
        else:
            self.canvas.coords(self.label, 46, h // 2)
        self.canvas.itemconfigure(self.label, fill=MUTED)

    def _apply_palette(self, _palette):
        self._layout()

    def _set_hover(self, on):
        if self.hover == on:
            return
        self.hover = on
        self._layout(force=True)

    def _set_focus(self, on):
        if self.focused == on:
            return
        self.focused = on
        self._layout(force=True)

    def _toggle(self, _event=None):
        # 先拿焦点再切值：否则鼠标点完焦点还留在别的输入框，空格会打到输入框里
        self.canvas.focus_set()
        self.var.set(not self.var.get())
        self._layout(force=True)
        if self.on_change:
            self.on_change()
        return "break"

    # -- 取值 / 赋值
    def get(self) -> bool:
        return bool(self.var.get())

    def set(self, value):
        self.var.set(bool(value))
        self._layout(force=True)


# ---------------------------------------------------------------- 圆角下拉框

class RoundCombo(tk.Frame):
    """圆角下拉框：闭合态与输入框同一套描边，展开列表也是同款白底圆角卡片。"""

    ROW_H = 34
    VISIBLE_ROWS = 7
    _open = set()          # 当前展开着面板的实例，切换窗口 / 滚动时要统一收起

    def __init__(self, parent, values, variable, on_change=None, bg=CARD, width=180, hint="",
                 clear_label=""):
        super().__init__(parent, bg=bg)
        self.values = list(values)
        self.var = variable
        self.on_change = on_change
        self.hint = hint
        self._clear_label = clear_label
        self.palette = institution_palette(self)
        self.border_color = self.palette.outline
        self._photo = None
        self._popup = None
        self._previous_grab = None
        self._focused = False
        self._anchor_after = None
        self._focus_after = None

        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0, height=38,
                                width=width, cursor="hand2")
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.background = self.canvas.create_image(0, 0, anchor="nw")

        self.text = tk.Label(self.canvas, text="", bg=self.palette.surface, fg=TEXT, anchor="w",
                             font=(UI_FONT, 10), bd=0, cursor="hand2")
        self.window = self.canvas.create_window(14, 19, window=self.text, anchor="w", width=80)
        self.arrow = self.canvas.create_text(0, 0, text="▾", fill=self.palette.primary,
                                             font=(FONT_EN, 9, "bold"))

        # 单击展开；箭头是画布图元，画布级绑定已经覆盖，不能再单独绑一次
        self.canvas.bind("<Button-1>", lambda _e: self.open())
        self.text.bind("<Button-1>", lambda _e: self.open())
        self.canvas.bind("<Configure>", lambda _e: self._layout())
        self._text_trace = self.var.trace_add("write", lambda *_: self._sync_text())

        # 键盘可达：Tab 能落到控件上，Space / 回车 / F4 / Alt+↓ 打开面板
        self.canvas.configure(takefocus=1)
        for seq in ("<space>", "<F4>", "<Alt-Down>"):
            self.canvas.bind(seq, self._key_toggle)
        for seq in ("<Return>", "<KP_Enter>"):
            self.canvas.bind(seq, self._key_confirm)
        self.canvas.bind("<FocusIn>", lambda _e: self._set_focus(True))
        self.canvas.bind("<FocusOut>", self._on_focus_out)

        # 根窗口上的按键 / 点击回调只挂一次，再分派给当前展开的实例
        RoundCombo._install(self.winfo_toplevel())
        self._sync_text()

    # -- 根窗口回调（类级别，避免每建一个下拉就往根窗口叠一层）
    @classmethod
    def _install(cls, top):
        if getattr(top, "_roundcombo_hooked", False):
            return
        top._roundcombo_hooked = True
        top.bind("<Down>", lambda _e: cls._dispatch("arrow", 1), add="+")
        top.bind("<Up>", lambda _e: cls._dispatch("arrow", -1), add="+")
        top.bind("<Return>", lambda _e: cls._dispatch("enter"), add="+")
        top.bind("<KP_Enter>", lambda _e: cls._dispatch("enter"), add="+")
        top.bind("<Escape>", lambda _e: cls._dispatch("escape"), add="+")
        top.bind("<Button-1>", cls._dispatch_click, add="+")

    @classmethod
    def _dispatch(cls, action, step=0):
        for inst in list(cls._open):
            try:
                if not inst._is_open():
                    continue
                if action == "arrow":
                    return inst._key_arrow(step)
                if action == "enter":
                    return inst._key_enter()
                return inst._key_escape()
            except tk.TclError:
                cls._open.discard(inst)
        return None

    @classmethod
    def _dispatch_click(cls, event):
        for inst in list(cls._open):
            try:
                inst._outside_click(event)
            except tk.TclError:
                cls._open.discard(inst)
        return None

    # -- 外框
    def _layout(self):
        w = self.canvas.winfo_width()
        h = self.canvas.winfo_height()
        if w < 8 or h < 8:
            return
        self._photo = rounded_photo(w, h, RADIUS, self.border_color, self.palette.surface)
        self.canvas.itemconfigure(self.background, image=self._photo)
        self.canvas.coords(self.window, 16, h // 2)
        self.canvas.itemconfigure(self.window, width=max(30, w - 44), height=24)
        self.canvas.coords(self.arrow, w - 20, h // 2)

    def _set_border(self, color):
        if self.border_color == color:
            return
        self.border_color = color
        self._layout()

    # -- 聚焦：Tab 落到控件上时描边同步加深，方便看清当前焦点
    def _set_focus(self, on):
        if self._focused == on:
            return
        self._focused = on
        self._refresh_border()

    def _refresh_border(self):
        color = self.palette.primary if (self._focused or self._is_open()) else self.palette.outline
        if color != self.border_color:
            self.border_color = color
            self._layout()

    def _apply_palette(self, palette):
        self.palette = palette
        self.configure(bg=palette.surface)
        self.canvas.configure(bg=palette.surface)
        self.text.configure(bg=palette.surface)
        self.canvas.itemconfigure(self.arrow, fill=palette.primary)
        self._refresh_border()
        self._layout()

    def _sync_text(self):
        value = str(self.var.get() or "").strip()
        self.text.configure(text=value or self.hint, fg=TEXT if value else MUTED)

    # -- 展开列表：自绘圆角卡片，和输入框同一套描边
    # 透明色取近白，边缘抗锯齿混色和白色背景几乎无差，不会出现彩色描边
    BGKEY = "#FDFDFD"

    def _card_image(self, width, height):
        scale = 4
        img = Image.new("RGB", (width * scale, height * scale), self.BGKEY)
        draw = ImageDraw.Draw(img)
        pad = 2 * scale
        draw.rounded_rectangle(
            [pad, pad, width * scale - pad - 1, height * scale - pad - 1],
            radius=RADIUS * scale, fill=self.palette.surface, outline=self.palette.outline, width=2 * scale,
        )
        img = img.resize((width, height), Image.LANCZOS)
        return ImageTk.PhotoImage(img)

    def _rows(self):
        """面板里的行：(显示文字, 取值)。取值为 None 的行表示清空。"""
        rows = [(value, value) for value in self.values]
        if self._clear_label:
            rows.insert(0, (self._clear_label, None))
        return rows

    def _popup_size(self):
        width = max(90, self.canvas.winfo_width())
        height = min(self.VISIBLE_ROWS, len(self._rows())) * self.ROW_H + 12
        return width, height

    def open(self):
        if self._is_open():
            self.close()
            return
        rows = self._rows()
        if not rows or not self.winfo_ismapped():
            return
        RoundCombo.close_all()          # 同时只留一个展开的面板
        self.canvas.focus_set()         # 鼠标点开的也要拿到焦点，↑↓ 回车才有效
        self._set_border(self.palette.primary)
        width, height = self._popup_size()

        pop = tk.Toplevel(self)
        pop.withdraw()
        pop.overrideredirect(True)
        pop.configure(bg=self.BGKEY)
        try:
            pop.attributes("-transparentcolor", self.BGKEY)
        except tk.TclError:
            pop.configure(bg=self.palette.surface)

        card = tk.Canvas(pop, bg=self.BGKEY, highlightthickness=0, bd=0,
                         width=width, height=height, cursor="hand2")
        card.pack()
        self._card_photo = self._card_image(width, height)
        card.create_image(0, 0, image=self._card_photo, anchor="nw")

        scrollable = len(rows) > self.VISIBLE_ROWS
        content_width = width - 8 - (SCROLL_W if scrollable else 0)
        viewport = tk.Canvas(card, bg=self.palette.surface, bd=0, highlightthickness=0,
                             scrollregion=(0, 0, content_width, len(rows) * self.ROW_H),
                             yscrollincrement=self.ROW_H, cursor="hand2")
        card.create_window(4, 6, window=viewport, anchor="nw", width=content_width, height=height - 12)
        if scrollable:
            scroll = RoundBar(card, command=viewport.yview, bg=self.palette.surface,
                              track=self.palette.selection)
            card.create_window(4 + content_width, 6, window=scroll, anchor="nw",
                               width=SCROLL_W, height=height - 12)
            viewport.configure(yscrollcommand=scroll.set)

        current = str(self.var.get() or "").strip()
        picked = next((i for i, (_t, val) in enumerate(rows) if (val or "") == current), 0)
        self._active = picked
        self._slots = []
        for idx, (text, value) in enumerate(rows):
            top = idx * self.ROW_H
            # 整行始终是实体矩形，未激活的行填白与卡片同色；靠颜色切换高亮，
            # 这样点到文字右侧的空白也算命中该行
            hl = viewport.create_rectangle(0, top, content_width, top + self.ROW_H,
                                           fill=self.palette.tint if idx == self._active else self.palette.surface,
                                           outline="")
            label = viewport.create_text(10, top + self.ROW_H // 2, text=text, anchor="w",
                                         font=(UI_FONT, 10), fill=self.palette.primary if idx == self._active else TEXT)
            for tag in (hl, label):
                viewport.tag_bind(tag, "<Button-1>", lambda _e, v=value: self._pick(v))
                viewport.tag_bind(tag, "<Enter>", lambda _e, i=idx: self._set_active(i))
            self._slots.append((hl, label))

        def wheel(event):
            if scrollable:
                viewport.yview_scroll(int(-event.delta / 120), "units")
                return "break"
            return _forward_form_wheel(self, event)

        pop.bind("<Escape>", lambda _e: self._key_escape())
        pop.bind("<MouseWheel>", wheel)
        pop.bind("<Button-1>", self._outside_popup)
        self._popup = pop
        self._popup_card = viewport
        RoundCombo._open.add(self)
        self._anchor = self.canvas.winfo_rootx(), self.canvas.winfo_rooty()
        self._anchor_after = self.after(220, self._watch_anchor)
        pop.deiconify()
        self._place()
        try:
            pop.attributes("-topmost", True)
        except tk.TclError:
            pass
        pop.lift()
        if scrollable and picked >= self.VISIBLE_ROWS:
            viewport.yview_moveto((picked - self.VISIBLE_ROWS + 1) / len(rows))
        self._previous_grab = self.grab_current()
        if self._previous_grab is not None:
            pop.grab_set()

    def _outside_popup(self, event):
        popup = self._popup
        if popup is not None and not (0 <= event.x_root - popup.winfo_rootx() < popup.winfo_width()
                                      and 0 <= event.y_root - popup.winfo_rooty() < popup.winfo_height()):
            self.close()

    def _place(self):
        if self._popup is None or not self._popup.winfo_exists():
            return
        width, height = self._popup_size()
        x = self.canvas.winfo_rootx() - 1
        y = self.canvas.winfo_rooty() + self.canvas.winfo_height() + 3
        if y + height > self.winfo_screenheight() - 10:
            above = self.canvas.winfo_rooty() - height - 3
            y = above if above > 10 else max(10, self.winfo_screenheight() - height - 10)
        self._popup.geometry(f"{width}x{height}+{x}+{y}")

    def _watch_anchor(self):
        """页面滚动或窗口移动后，面板不再贴着控件，直接收起。"""
        self._anchor_after = None
        if not self._is_open():
            return
        if (self.canvas.winfo_rootx(), self.canvas.winfo_rooty()) != self._anchor:
            self.close()
            return
        self._anchor_after = self.after(220, self._watch_anchor)

    def _pick(self, value):
        self.var.set(value or "")
        self.close()
        if self.on_change:
            self.on_change()

    # -- 高亮与键盘
    def _is_open(self):
        return self._popup is not None and self._popup.winfo_exists()

    def _set_active(self, index, *, reveal=False):
        if not self._is_open() or not self._slots:
            return
        self._active = max(0, min(index, len(self._slots) - 1))
        for idx, (hl, label) in enumerate(self._slots):
            on = idx == self._active
            self._popup_card.itemconfigure(hl, fill=self.palette.tint if on else self.palette.surface)
            self._popup_card.itemconfigure(label, fill=self.palette.primary if on else TEXT)
        if reveal and len(self._slots) > self.VISIBLE_ROWS:
            count = len(self._slots)
            top = round(self._popup_card.yview()[0] * count)
            target = min(self._active, max(top, self._active - self.VISIBLE_ROWS + 1))
            if target != top:
                self._popup_card.yview_moveto(target / count)

    def _owns_focus(self):
        """焦点还在本控件或它弹出的面板里，才响应键盘，避免误选到隐藏的面板。"""
        try:
            widget = self.focus_get()
        except (tk.TclError, KeyError):
            return False
        while widget is not None:
            if widget is self.canvas or widget is self.text or widget is self._popup:
                return True
            if widget is self.winfo_toplevel():
                return False
            widget = getattr(widget, "master", None)
        return False

    def _on_focus_out(self, _event=None):
        self._set_focus(False)
        if self._is_open() and self._focus_after is None:
            self._focus_after = self.after_idle(self._close_if_focus_left)

    def _close_if_focus_left(self):
        self._focus_after = None
        if not self._is_open():
            return
        try:
            widget = self.focus_get()
        except (tk.TclError, KeyError):
            return
        if widget is None:
            # 整个窗口失焦由根窗口的 FocusOut 统一处理，这里不再插手
            return
        if not self._owns_focus():
            self.close()

    def _key_arrow(self, step):
        if not self._is_open() or not self._owns_focus():
            return None
        total = len(self._rows())
        if total:
            self._set_active((self._active + step) % total, reveal=True)
        return "break"

    def _key_enter(self):
        if not self._is_open() or not self._owns_focus():
            return None
        rows = self._rows()
        if 0 <= self._active < len(rows):
            self._pick(rows[self._active][1])
        return "break"

    def _key_toggle(self, _event):
        self.open()
        return "break"

    def _key_confirm(self, _event):
        if self._is_open():
            return self._key_enter()
        self.open()
        return "break"

    def _key_escape(self):
        if not self._is_open():
            return None
        self.close()
        return "break"

    def close(self):
        RoundCombo._open.discard(self)
        if self._anchor_after is not None:
            self.after_cancel(self._anchor_after)
            self._anchor_after = None
        if self._focus_after is not None:
            self.after_cancel(self._focus_after)
            self._focus_after = None
        popup, self._popup = self._popup, None
        if popup is not None and popup.winfo_exists():
            restore_grab = self._previous_grab if popup.grab_current() == popup else None
            popup.destroy()
            if restore_grab is not None and restore_grab.winfo_viewable():
                restore_grab.grab_set()
        self._previous_grab = None
        self._refresh_border()

    def destroy(self):
        self.close()
        self.var.trace_remove("write", self._text_trace)
        super().destroy()

    @classmethod
    def close_all(cls):
        for inst in list(cls._open):
            try:
                inst.close()
            except tk.TclError:
                cls._open.discard(inst)

    def _outside_click(self, event):
        if self._popup is None or not self._popup.winfo_exists():
            return
        if ChargeField._within(event.widget, self._popup) or ChargeField._within(event.widget, self):
            return
        self.close()

    # -- 取值 / 赋值
    def get(self) -> str:
        return str(self.var.get() or "").strip()

    def set(self, value):
        self.var.set(value if value else "")


# ---------------------------------------------------------------- 颜色与悬停

def _hex_rgb(value: str):
    value = value.lstrip("#")
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))


def _mix(c1: str, c2: str, t: float) -> str:
    a, b = _hex_rgb(c1), _hex_rgb(c2)
    return "#%02x%02x%02x" % tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


def bind_hover_reveal(container, button, target="#94A2B4", steps=5, delay=18):
    """删除按钮默认与卡片同色（不可见），指针进入该行时淡入。"""
    base = container.cget("bg")
    seq = [_mix(base, target, i / steps) for i in range(steps + 1)]
    state = {"i": 0, "fade": None, "hide": None}
    button.configure(fg=seq[0], activeforeground="#B4543C")

    def cancel(key):
        job = state.get(key)
        if job:
            try:
                container.after_cancel(job)
            except tk.TclError:
                pass
            state[key] = None

    def fade_to(target_idx):
        cancel("fade")

        def tick():
            state["fade"] = None
            if state["i"] == target_idx:
                return
            state["i"] += 1 if target_idx > state["i"] else -1
            try:
                button.configure(fg=seq[state["i"]])
                state["fade"] = container.after(delay, tick)
            except tk.TclError:
                pass

        state["fade"] = container.after(0, tick)

    def on_enter(_event=None):
        cancel("hide")
        fade_to(steps)

    def on_leave(_event=None):
        cancel("hide")
        state["hide"] = container.after(70, lambda: fade_to(0))

    def bind_all(widget):
        widget.bind("<Enter>", on_enter, add="+")
        widget.bind("<Leave>", on_leave, add="+")
        for child in widget.winfo_children():
            bind_all(child)

    bind_all(container)


# ---------------------------------------------------------------- 带搜索的下拉

class SearchCombo(tk.Frame):
    """点开后面板顶部固定一个搜索框，边打边过滤，回车取首条。"""

    def __init__(self, parent, values, variable, on_change=None, placeholder="搜索…", bg=CARD):
        super().__init__(parent, bg=bg)
        self.values = list(values)
        self.var = variable
        self.on_change = on_change
        self.placeholder = placeholder
        self.border_color = BORDER
        self._photo = None
        self._popup = None
        self._rows = []
        self._filtered = list(self.values)
        self._active = 0
        self._ph = False

        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0, height=38)
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.background = self.canvas.create_image(0, 0, anchor="nw")
        self.text = self.canvas.create_text(16, 19, anchor="w", text="",
                                            font=(UI_FONT, 11), fill=TEXT)
        self.arrow = self.canvas.create_text(0, 0, text="▾", fill=institution_palette(self).primary,
                                             font=(FONT_EN, 9, "bold"))
        self.canvas.bind("<Button-1>", lambda _e: self.open())
        self.canvas.bind("<Configure>", lambda _e: self._layout())
        self.var.trace_add("write", lambda *_: self._sync_text())
        self.winfo_toplevel().bind("<Button-1>", self._outside_click, add="+")

    def _outside_click(self, event):
        if self._popup is None or not self._popup.winfo_exists():
            return
        if ChargeField._within(event.widget, self._popup) or ChargeField._within(event.widget, self):
            return
        self.close()

    # -- 外框
    def _layout(self):
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        if w < 8 or h < 8:
            return
        self._photo = rounded_photo(w, h, RADIUS, self.border_color, institution_palette(self).surface)
        self.canvas.itemconfigure(self.background, image=self._photo)
        self.canvas.coords(self.text, 16, h // 2)
        self.canvas.coords(self.arrow, w - 20, h // 2)
        self._sync_text()

    def _sync_text(self):
        w = self.canvas.winfo_width()
        budget = max(6, int((w - 44) / 13)) if w > 8 else 20
        label = self.var.get()
        if len(label) > budget:
            label = label[:budget - 1] + "…"
        self.canvas.itemconfigure(self.text, text=label)

    def _set_border(self, color):
        self.border_color = color
        self._layout()

    def _apply_palette(self, palette):
        self.canvas.itemconfigure(self.arrow, fill=palette.primary)
        self._set_border(palette.primary if self._popup is not None else palette.outline)

    # -- 面板
    def open(self):
        if self._popup is not None and self._popup.winfo_exists():
            self.close()
            return
        palette = institution_palette(self)
        self._set_border(palette.primary)
        pop = tk.Toplevel(self)
        pop.withdraw()
        pop.overrideredirect(True)
        pop.configure(bg=palette.outline, padx=1, pady=1)
        body = tk.Frame(pop, bg=palette.surface)
        body.pack(fill=tk.BOTH, expand=True)

        search_bg = "#F4F7FB" if palette is profiles.POLICE_PALETTE else palette.preview
        wrap = tk.Frame(body, bg=search_bg, padx=8, pady=5)
        wrap.pack(fill=tk.X)
        self.search = tk.Entry(wrap, font=(UI_FONT, 10), bd=0, relief=tk.FLAT, bg=search_bg,
                               fg=MUTED, insertbackground=palette.primary, highlightthickness=0)
        self.search.pack(fill=tk.X, ipady=4)
        self.search.insert(0, self.placeholder)
        self.search.selection_range(0, tk.END)
        self._ph = True
        tk.Frame(body, bg=palette.tint, height=1).pack(fill=tk.X)

        self._home = tk.Frame(body, bg=palette.surface)
        self._home.pack(fill=tk.BOTH, expand=True, pady=4)
        self._popup = pop
        self._filtered = list(self.values)
        self._active = 0
        self._fill_rows()

        self.search.bind("<Button-1>", lambda _e: self._clear_search_hint())
        self.search.bind("<KeyRelease>", self._on_type)
        self.search.bind("<Down>", lambda _e: self._nav(1))
        self.search.bind("<Up>", lambda _e: self._nav(-1))
        self.search.bind("<Return>", self._accept)
        self.search.bind("<KP_Enter>", self._accept)
        self.search.bind("<Escape>", lambda _e: self.close())
        self.search.bind("<FocusOut>", lambda _e: self.after(120, self._maybe_close))

        self._place()
        pop.deiconify()
        pop.update_idletasks()
        self.search.focus_force()

    def _place(self):
        if self._popup is None or not self._popup.winfo_exists():
            return
        width = max(320, self.canvas.winfo_width())
        for row in self._rows:
            row.winfo_children()[0].configure(wraplength=width - 16)
        self._popup.update_idletasks()
        height = self._popup.winfo_reqheight()
        x = min(self.canvas.winfo_rootx(), self.winfo_screenwidth() - width - 8)
        y = self.canvas.winfo_rooty() + self.canvas.winfo_height() + 6
        if y + height > self.winfo_screenheight() - 10:
            above = self.canvas.winfo_rooty() - height - 6
            y = above if above > 10 else max(10, self.winfo_screenheight() - height - 10)
        self._popup.geometry(f"{width}x{height}+{max(0, x)}+{y}")
        self._popup.attributes("-topmost", True)

    def _fill_rows(self):
        surface = institution_palette(self).surface
        for child in self._home.winfo_children():
            child.destroy()
        self._rows = []
        for idx, value in enumerate(self._filtered):
            row = tk.Frame(self._home, bg=surface, cursor="hand2")
            row.pack(fill=tk.X)
            label = tk.Label(row, text=value, font=(UI_FONT, 10), bg=surface, fg=TEXT,
                             anchor="w", justify=tk.LEFT, padx=6, pady=6)
            label.pack(fill=tk.X)
            row.bind("<Button-1>", lambda _e, i=idx: self._pick(i))
            row.bind("<Enter>", lambda _e, i=idx: self._hover(i))
            label.bind("<Button-1>", lambda _e, i=idx: self._pick(i))
            label.bind("<Enter>", lambda _e, i=idx: self._hover(i))
            self._rows.append(row)
        if not self._rows:
            empty = tk.Label(self._home, text="没有匹配的部门", font=(UI_FONT, 10), bg=surface,
                             fg=MUTED, anchor="w", padx=4, pady=8)
            empty.pack(fill=tk.X)
        self._style_rows()

    def _style_rows(self):
        palette = institution_palette(self)
        for idx, row in enumerate(self._rows):
            bg = palette.tint if idx == self._active else palette.surface
            row.configure(bg=bg)
            for child in row.winfo_children():
                child.configure(bg=bg)

    def _hover(self, index):
        self._active = index
        self._style_rows()

    def _nav(self, step):
        if not self._filtered:
            return "break"
        self._active = max(0, min(len(self._filtered) - 1, self._active + step))
        self._style_rows()
        return "break"

    def _clear_search_hint(self):
        if self._ph:
            self._ph = False
            self.search.delete(0, tk.END)
            self.search.configure(fg=TEXT)

    def _on_type(self, event):
        if event.keysym in ("Up", "Down", "Return", "KP_Enter", "Escape"):
            return "break"
        text = self.search.get()
        if self._ph and text == self.placeholder:
            return "break"
        self._ph = False
        self.search.configure(fg=TEXT)
        query = text.strip().casefold()
        self._filtered = [v for v in self.values if query in v.casefold()] if query else list(self.values)
        self._active = 0
        self._fill_rows()
        self._place()
        return "break"

    def _pick(self, index):
        if 0 <= index < len(self._filtered):
            self._choose(self._filtered[index])
        return "break"

    def _accept(self, _event=None):
        if self._filtered:
            self._choose(self._filtered[self._active])
        return "break"

    def _choose(self, value):
        self.var.set(value)
        if self.on_change:
            self.on_change()
        self.close()

    def _maybe_close(self):
        if self._popup is None or not self._popup.winfo_exists():
            return
        try:
            inside = self._popup.winfo_containing(self._popup.winfo_pointerx(),
                                                  self._popup.winfo_pointery())
        except tk.TclError:
            inside = None
        if ChargeField._within(inside, self._popup):
            return
        try:
            if ChargeField._within(self._popup.focus_get(), self._popup):
                return
        except tk.TclError:
            pass
        self.close()

    def close(self):
        self._set_border(institution_palette(self).outline)
        if self._popup is not None and self._popup.winfo_exists():
            self._popup.destroy()
        self._popup = None
        self._rows = []


# ---------------------------------------------------------------- 日历弹窗

class CalendarPopup(tk.Toplevel):
    """下拉式日期表：点日期回填输入框。"""

    WEEK = ("一", "二", "三", "四", "五", "六", "日")

    def __init__(self, master, initial: date, on_pick):
        super().__init__(master)
        self.palette = institution_palette(self)
        self.on_pick = on_pick
        self.selected = initial
        self.view = date(initial.year, initial.month, 1)
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(bg=self.palette.primary, padx=1, pady=1)
        self._build()
        self.bind("<Escape>", lambda _e: self._close())
        self.bind("<Button-1>", self._outside_click, add="+")
        # 键盘：←→ 改日期，↑↓ 改一周，PageUp/PageDown 换月，Home 回今天，回车选中
        for seq, step in (("<Left>", -1), ("<Right>", 1), ("<Up>", -7), ("<Down>", 7)):
            self.bind(seq, lambda _e, s=step: self._move_days(s))
        self.bind("<Prior>", lambda _e: self._shift(-1))
        self.bind("<Next>", lambda _e: self._shift(1))
        self.bind("<Home>", lambda _e: self._pick_today())
        self.bind("<Return>", lambda _e: self._pick_selected())
        self.bind("<KP_Enter>", lambda _e: self._pick_selected())
        self.after(10, self._place)
        try:
            self.grab_set()
        except tk.TclError:
            pass

    def _build(self):
        surface = self.palette.surface
        body = tk.Frame(self, bg=surface)
        body.pack()

        head = tk.Frame(body, bg=surface, padx=8, pady=6)
        head.pack(fill=tk.X)
        nav = dict(bg=surface, fg=self.palette.primary, font=(UI_FONT, 10, "bold"), bd=0, relief=tk.FLAT,
                   activebackground=self.palette.tint, cursor="hand2", padx=6)
        tk.Button(head, text="‹", command=lambda: self._shift(-1), **nav).pack(side=tk.LEFT)
        self.title_var = tk.StringVar()
        tk.Label(head, textvariable=self.title_var, bg=surface, fg=self.palette.primary,
                 font=(UI_FONT, 10, "bold"), width=12).pack(side=tk.LEFT, expand=True)
        tk.Button(head, text="›", command=lambda: self._shift(1), **nav).pack(side=tk.RIGHT)

        grid = tk.Frame(body, bg=surface, padx=8)
        grid.pack(pady=(0, 6))
        for col, name in enumerate(self.WEEK):
            tk.Label(grid, text=name, bg=surface, fg=MUTED, font=(UI_FONT, 9), width=3).grid(
                row=0, column=col, pady=(0, 2)
            )
        self.cells = []
        for row in range(6):
            for col in range(7):
                lbl = tk.Label(grid, text="", bg=surface, fg=TEXT, font=(UI_FONT, 10),
                               width=3, pady=3, cursor="hand2")
                lbl.grid(row=row + 1, column=col)
                lbl.bind("<Button-1>", lambda _e, r=row, c=col: self._pick(r, c))
                lbl.bind("<Enter>", lambda _e, w=lbl: self._hover(w, True))
                lbl.bind("<Leave>", lambda _e, w=lbl: self._hover(w, False))
                self.cells.append(lbl)

        foot = tk.Frame(body, bg=surface, padx=8)
        foot.pack(fill=tk.X, pady=(0, 8))
        today_btn = tk.Label(foot, text="今天", bg=self.palette.tint, fg=self.palette.primary,
                             font=(UI_FONT, 9, "bold"), padx=10, pady=3, cursor="hand2")
        today_btn.pack(side=tk.LEFT)
        today_btn.bind("<Button-1>", lambda _e: self._pick_today())
        today_btn.bind("<Enter>", lambda _e: today_btn.configure(bg="#DCE4EE"))
        today_btn.bind("<Leave>", lambda _e: today_btn.configure(bg=self.palette.tint))
        tk.Label(foot, text=date.today().strftime("%Y/%m/%d"), bg=surface, fg=MUTED,
                 font=(FONT_EN, 9)).pack(side=tk.RIGHT)

        self._refresh()

    def _pick_today(self):
        self.on_pick(date.today())
        self._close()

    def _refresh(self):
        self.title_var.set(f"{self.view.year} 年 {self.view.month} 月")
        first_weekday = calendar_mod.monthrange(self.view.year, self.view.month)[0]  # 周一=0
        days = calendar_mod.monthrange(self.view.year, self.view.month)[1]
        today = date.today()
        for idx, cell in enumerate(self.cells):
            day_num = idx - first_weekday + 1
            if 1 <= day_num <= days:
                cell.configure(text=str(day_num), fg=TEXT, bg=self.palette.surface)
                cell.day = day_num
                if (self.selected and self.selected.year == self.view.year
                        and self.selected.month == self.view.month
                        and self.selected.day == day_num):
                    cell.configure(bg=self.palette.primary, fg="#FFFFFF")
                elif (today.year == self.view.year and today.month == self.view.month
                      and today.day == day_num):
                    cell.configure(fg=self.palette.accent)
            else:
                cell.configure(text="", bg=self.palette.surface, fg=self.palette.surface)
                cell.day = None

    def _hover(self, widget, on):
        if widget.day and widget.cget("bg") != self.palette.primary:
            widget.configure(bg=self.palette.tint if on else self.palette.surface)

    def _shift(self, delta):
        year, month = self.view.year, self.view.month + delta
        if month < 1:
            year, month = year - 1, 12
        elif month > 12:
            year, month = year + 1, 1
        if not date.min.year <= year <= date.max.year:
            return
        self.view = date(year, month, 1)
        # 选中日跟着翻页走，日号超出当月天数时夹到月末，避免回车提交上一个月的日期
        day = min(self.selected.day, calendar_mod.monthrange(year, month)[1])
        self.selected = date(year, month, day)
        self._refresh()

    def _pick(self, row, col):
        cell = self.cells[row * 7 + col]
        if getattr(cell, "day", None):
            self.on_pick(date(self.view.year, self.view.month, cell.day))
        self._close()

    def _move_days(self, delta):
        try:
            target = self.selected + timedelta(days=delta)
        except OverflowError:
            return "break"
        self.selected = target
        if (target.year, target.month) != (self.view.year, self.view.month):
            self.view = date(target.year, target.month, 1)
        self._refresh()
        return "break"

    def _pick_selected(self):
        if self.selected:
            self.on_pick(self.selected)
        self._close()
        return "break"

    def _place(self):
        self.update_idletasks()
        w = max(self.winfo_width(), self.winfo_reqwidth())
        h = max(self.winfo_height(), self.winfo_reqheight())
        x = self.master.winfo_rootx()
        y = self.master.winfo_rooty() + self.master.winfo_height() + 4
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        if x + w > sw - 8:
            x = max(8, sw - w - 8)
        if y + h > sh - 8:
            above = self.master.winfo_rooty() - h - 4
            y = above if above > 8 else max(8, sh - h - 8)
        self.geometry(f"+{x}+{y}")
        try:
            self.focus_force()
        except tk.TclError:
            self.focus_set()

    def _outside_click(self, event):
        x, y = event.x_root, event.y_root
        left, top = self.winfo_rootx(), self.winfo_rooty()
        if not (left <= x <= left + self.winfo_width() and top <= y <= top + self.winfo_height()):
            self._close()

    def _close(self):
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()


def parse_date(text: str):
    text = str(text or "").strip()
    if not text:
        return None
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%Y/%m/%d", "%m-%d-%Y", "%m.%d.%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def normalize_time(text: str) -> str:
    raw = str(text or "").strip().replace(".", ":")
    if not raw:
        return ""
    if ":" in raw:
        try:
            hour, minute = raw.split(":")[:2]
            hour, minute = int(hour), int(minute)
            if 0 <= hour < 24 and 0 <= minute < 60:
                return f"{hour:02d}:{minute:02d}"
        except ValueError:
            return raw
    elif raw.isdigit() and len(raw) in (3, 4):
        raw = raw.zfill(4)
        hour, minute = int(raw[:2]), int(raw[2:])
        if 0 <= hour < 24 and 0 <= minute < 60:
            return f"{hour:02d}:{minute:02d}"
    return raw


# ---------------------------------------------------------------- 日期字段

class DateField(tk.Frame):
    """日期 + 时间输入：日历下拉选择，底部显示 MM/DD/YYYY 预览。"""

    def __init__(self, parent, label, with_time=True, on_change=None, bg=CARD):
        super().__init__(parent, bg=bg)
        self.on_change = on_change
        self.with_time = with_time

        tk.Label(self, text=label, font=(UI_FONT, 9), bg=bg, fg=INK, anchor="w").pack(fill=tk.X, pady=(0, 6))

        row = tk.Frame(self, bg=bg)
        row.pack(fill=tk.X)

        self.date_input = RoundInput(row, hint="MM/DD/YYYY", on_change=self._on_date_changed, width=150)
        self.date_input.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.cal_btn = tk.Button(
            row, bg=CARD, bd=0, relief=tk.FLAT, cursor="hand2", padx=4, pady=2,
            command=self.open_calendar,
        )
        self.cal_btn.pack(side=tk.LEFT, padx=(8, 0))
        self._apply_palette(institution_palette(self))

        if with_time:
            self.time_input = RoundInput(row, hint="HH:MM", on_change=self._notify, width=86)
            self.time_input.pack(side=tk.LEFT, padx=(8, 0))

        self.caption = tk.Label(self, text="MM/DD/YYYY   ——", font=(UI_FONT, 9), bg=bg, fg=MUTED, anchor="w")
        self.caption.pack(fill=tk.X, pady=(4, 0))
        self.sync_caption()

    def _apply_palette(self, palette):
        self.cal_btn.configure(image=get_calendar_icon(self, palette), activebackground=palette.tint)

    # -- 日历
    def open_calendar(self):
        current = parse_date(self.date_input.get()) or date.today()
        CalendarPopup(self.cal_btn, current, self._picked)

    def _picked(self, value: date):
        self.date_input.set(value.strftime("%m/%d/%Y"))
        self.sync_caption()
        self._notify()

    # -- 同步
    def _on_date_changed(self):
        parsed = parse_date(self.date_input.get())
        if parsed:
            text = self.date_input.get()
            if text != parsed.strftime("%m/%d/%Y"):
                self.date_input.set(parsed.strftime("%m/%d/%Y"))
        self.sync_caption()
        self._notify()

    def sync_caption(self):
        parsed = parse_date(self.date_input.get())
        shown = parsed.strftime("%m/%d/%Y") if parsed else "——"
        color = MUTED if parsed or not self.date_input.get() else "#B4543C"
        self.caption.configure(text=f"MM/DD/YYYY   {shown}", fg=color)

    def _notify(self):
        self.sync_caption()
        if self.on_change:
            self.on_change()

    # -- 取值
    def get(self) -> str:
        parsed = parse_date(self.date_input.get())
        date_text = parsed.strftime("%m/%d/%Y") if parsed else self.date_input.get()
        if not self.with_time:
            return date_text
        return f"{date_text} {normalize_time(self.time_input.get())}".strip()

    def set(self, date_value: date, time_text: str = ""):
        if date_value:
            self.date_input.set(date_value.strftime("%m/%d/%Y"))
        if self.with_time and time_text:
            self.time_input.set(time_text)
        self.sync_caption()

    def clear(self):
        self.date_input.clear()
        if self.with_time:
            self.time_input.clear()
        self.sync_caption()


def get_calendar_icon(widget, palette):
    """画一个小日历图标（避免依赖系统表情字体）。"""
    root = widget.nametowidget(".")
    if not hasattr(root, "calendar_icons"):
        root.calendar_icons = {}
    if palette in root.calendar_icons:
        return root.calendar_icons[palette]
    size, scale = 20, 4
    img = Image.new("RGBA", (size * scale, size * scale), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    s = scale
    d.rounded_rectangle([2 * s, 4 * s, 18 * s, 18 * s], radius=2 * s, outline=palette.primary, width=int(1.6 * s))
    d.line([2 * s, 8 * s, 18 * s, 8 * s], fill=palette.primary, width=int(1.6 * s))
    d.line([6 * s, 2 * s, 6 * s, 6 * s], fill=palette.primary, width=int(1.8 * s))
    d.line([14 * s, 2 * s, 14 * s, 6 * s], fill=palette.primary, width=int(1.8 * s))
    for cx in (6, 10, 14):
        for cy in (11, 14.5):
            d.ellipse([cx * s - s, cy * s - s, cx * s + s, cy * s + s], fill=palette.accent)
    img = img.resize((size, size), Image.LANCZOS)
    icon = ImageTk.PhotoImage(img, master=root)
    root.calendar_icons[palette] = icon
    return icon


# ---------------------------------------------------------------- 罪名多选标签

class ChargeField(tk.Frame):
    """罪名输入：可搜索法条库、选中变成胶囊、可单条删除，也支持自由输入。"""

    def __init__(self, parent, on_change=None, width=320, library=None):
        super().__init__(parent, bg=CARD)
        self.on_change = on_change
        self.library = rx.load_penal_code() if library is None else library
        self.tags = []
        self._items = []
        self._photos = []
        self._popup = None
        self._rows = []
        self._pool = []
        self._syncing = False
        self._sync_job = None
        self._last_total = -1
        self._matches = []
        self._active = 0
        self._focused = False
        self.border_color = BORDER
        self._font = tkfont.Font(family=UI_FONT, size=10)

        self.canvas = tk.Canvas(self, bg=CARD, highlightthickness=0, bd=0, height=56, width=width)
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.background = self.canvas.create_image(0, 0, anchor="nw")

        palette = institution_palette(self)
        self.entry = tk.Entry(
            self.canvas, font=(UI_FONT, 10), bg=CARD, fg=TEXT, bd=0, relief=tk.FLAT,
            highlightthickness=0, insertbackground=palette.primary,
            selectbackground=palette.interaction, selectforeground="#FFFFFF",
        )
        self.window = self.canvas.create_window(14, 18, window=self.entry, anchor="w", width=120)
        self._ph_text = "罪名 / 状态 Charges · 点击展开全部条款"
        self._ph = False
        self._show_placeholder()

        self.canvas.bind("<Configure>", lambda _e: self._redraw())
        self.canvas.bind("<Button-1>", self._on_click)
        self.entry.bind("<Button-1>", self._on_click, add="+")
        self.entry.bind("<FocusIn>", self._on_focus_in)
        self.entry.bind("<FocusOut>", self._on_focus_out)
        self.entry.bind("<KeyRelease>", self._on_key)
        self.entry.bind("<Down>", lambda _e: self._nav(1))
        self.entry.bind("<Up>", lambda _e: self._nav(-1))
        self.entry.bind("<Return>", self._accept)
        self.entry.bind("<KP_Enter>", self._accept)
        self.entry.bind("<Escape>", lambda _e: self._hide_popup())
        self.entry.bind("<BackSpace>", self._backspace)
        self._redraw()

    # -- 点空白处关闭
    @staticmethod
    def _within(widget, ancestor):
        node = widget
        while node is not None:
            if node is ancestor:
                return True
            node = getattr(node, "master", None)
        return False

    def _outside_click(self, event):
        if not self._matches:
            return
        if self._popup is None or not self._popup.winfo_exists():
            return
        if self._within(event.widget, self._popup) or self._within(event.widget, self):
            return
        self._hide_popup()

    # -- 绘制
    def _redraw(self):
        palette = institution_palette(self)
        for item in self._items:
            try:
                self.canvas.delete(item)
            except tk.TclError:
                pass
        self._items = []
        self._photos = []

        width = self.canvas.winfo_width()
        if width < 40:
            width = int(self.canvas.cget("width"))

        chip_h, gap, line_h = 28, 8, 34
        pad_l, pad_r = 10, 20          # 左内边距 / × 与右边缘的合计留白
        avail = width - 24
        colw = (avail - gap) // 2      # 单个胶囊的宽度上限：保证一行能放两个
        two_col = colw >= 80
        x, y = 12, 10
        for idx, tag in enumerate(self.tags):
            text = tag.get("zh") or tag.get("en") or ""
            natural = self._font.measure(text) + pad_l + pad_r
            if two_col and natural > colw and natural <= avail:
                cw = natural           # 长条目独占一行，不截断
            elif two_col:
                cw = colw
            else:
                cw = natural
            if cw > avail:             # 兜底：极端窄时省略
                cut = text
                while len(cut) > 4 and self._font.measure(cut + "…") + pad_l + pad_r > avail:
                    cut = cut[:-1]
                text = cut + "…"
                cw = avail
            if x + cw > width - 12 and x > 12:
                x, y = 12, y + line_h
            self._photos.append(rounded_photo(cw, chip_h, 14, BORDER, palette.tint, 1))
            self._items.append(self.canvas.create_image(x, y, anchor="nw", image=self._photos[-1]))
            self._items.append(self.canvas.create_text(
                x + pad_l, y + chip_h // 2, text=text, anchor="w",
                font=(UI_FONT, 10), fill=palette.primary,
            ))
            close = self.canvas.create_text(
                x + cw - 13, y + chip_h // 2, text="×",
                font=(UI_FONT, 11, "bold"), fill=MUTED,
            )
            self.canvas.tag_bind(close, "<Button-1>", lambda _e, i=idx: self.remove_at(i))
            self._items.append(close)
            x += cw + gap

        # 输入框（跟在上一个胶囊后面，放不下就换行）
        need = 130
        if not self.tags:
            need = max(120, width - 34)
        if x + need > width - 12 and x > 12:
            x, y = 12, y + line_h
        self.canvas.coords(self.window, x, y + 6)
        self.canvas.itemconfigure(
            self.window,
            width=max(90, min(need, max(90, width - x - 16))),
            height=chip_h - 6,
        )

        self.canvas.itemconfigure(self.window, state="normal")
        if not self.tags and not self._focused:
            self._show_placeholder()

        height = y + chip_h + 12
        if int(self.canvas.cget("height")) != height:
            self.canvas.configure(height=height)
        self._bg = rounded_photo(max(width, 20), height, RADIUS, self.border_color, palette.surface)
        self.canvas.itemconfigure(self.background, image=self._bg)

    def _set_border(self, color):
        if color != self.border_color:
            self.border_color = color
            self._redraw()

    def _apply_palette(self, palette):
        self.entry.configure(insertbackground=palette.primary, selectbackground=palette.interaction)
        self.border_color = palette.primary if self._focused else palette.outline
        self._redraw()

    # -- 焦点 / 输入
    def _show_placeholder(self):
        if self._ph or self.tags or self._focused:
            return
        self._ph = True
        self.entry.configure(fg=MUTED)
        self.entry.delete(0, tk.END)
        self.entry.insert(0, self._ph_text)

    def _clear_placeholder(self):
        if self._ph:
            self._ph = False
            self.entry.configure(fg=TEXT)
            self.entry.delete(0, tk.END)

    def _on_click(self, _event=None):
        """点进输入框就展开全部条款；已聚焦时再点也重新展开。"""
        self.entry.focus_set()
        if self._focused:
            self._matches = self._filter(self.entry.get().strip())
            self._active = 0
            self._show_popup()

    def _on_focus_in(self, _event=None):
        self._focused = True
        self._clear_placeholder()
        self._set_border(institution_palette(self).primary)
        self._redraw()
        self._matches = self._filter("")
        self._active = 0
        self._show_popup()

    def _on_focus_out(self, _event=None):
        self._focused = False
        self._set_border(institution_palette(self).outline)
        self.after(160, self._maybe_hide)
        self._redraw()

    def _maybe_hide(self):
        popup = self._popup
        if self._focused or popup is None or not popup.winfo_ismapped():
            return
        pointer = popup.winfo_containing(*popup.winfo_pointerxy())
        if not self._within(pointer, popup) and not self._within(popup.focus_get(), popup):
            self._hide_popup()

    def _on_key(self, event):
        if self._ph:
            self._clear_placeholder()
        if event.keysym in ("Up", "Down", "Return", "KP_Enter", "Escape"):
            return
        self._redraw()
        query = "" if self._ph else self.entry.get().strip()
        matches = self._filter(query)
        if matches:
            self._matches = matches
            self._active = 0
            self._show_popup()
        else:
            self._hide_popup()

    def _backspace(self, _event):
        if self._ph:
            self._clear_placeholder()
            return "break"
        if not self.entry.get() and self.tags:
            self.remove_at(len(self.tags) - 1)
            return "break"

    def _filter(self, query):
        q = query.casefold()
        if not q:
            return list(self.library)
        hits = []
        for entry in self.library:
            blob = f"{entry.get('zh', '')} {entry.get('en', '')} {rx.charge_citation(entry)}".casefold()
            if q in blob:
                hits.append(entry)
        return hits

    # -- 候选列表
    ROW_H = 30
    VISIBLE = 8
    GAP = 56          # 与输入框的距离，给输入法候选条留位置

    def _wheel(self, event):
        self._list.yview_scroll(int(-1 * (event.delta / 120)), "units")
        return "break"

    def _ensure_visible(self):
        total = len(self._matches)
        if total <= self.VISIBLE:
            return
        top = self._list.yview()[0]
        first = int(round(top * total))
        if self._active < first:
            self._list.yview_moveto(self._active / total)
        elif self._active >= first + self.VISIBLE:
            self._list.yview_moveto(max(0.0, (self._active - self.VISIBLE + 1) / total))

    def _show_popup(self):
        if not self._matches:
            self._hide_popup()
            return
        if self._popup is None or not self._popup.winfo_exists():
            palette = institution_palette(self)
            self._popup = tk.Toplevel(self)
            self._popup.withdraw()          # 先藏起来，定位完成后再显示，避免在屏幕左上角闪一下
            self._popup.overrideredirect(True)
            self._popup.configure(bg=palette.outline, padx=1, pady=1)
            body = tk.Frame(self._popup, bg=palette.surface)
            body.pack(fill=tk.BOTH, expand=True)
            body.rowconfigure(0, weight=1)
            body.columnconfigure(0, weight=1)
            self._body = body
            self._list = tk.Canvas(body, bg=palette.surface, highlightthickness=0, bd=0)
            self._list.grid(row=0, column=0, sticky="nsew")
            self._sbar = RoundBar(body, command=self._list.yview, width=SCROLL_W, bg=palette.surface,
                                  track="#E6EBF2" if palette is profiles.POLICE_PALETTE else palette.selection)
            self._list.configure(yscrollcommand=self._sbar.set)
            self._home = tk.Frame(self._list, bg=palette.surface)
            self._home.pack_propagate(False)
            self._win = self._list.create_window((0, 0), window=self._home, anchor="nw")
            self._list.configure(yscrollcommand=self._on_list_scroll)
            self._list.bind("<Configure>",
                            lambda e: self._list.itemconfigure(self._win, width=e.width))
            self._list.bind("<MouseWheel>", self._wheel)
            self._home.bind("<MouseWheel>", self._wheel)

        self._list.yview_moveto(0)
        self._sync_rows()
        self._home.update_idletasks()
        self._place_popup()
        self._popup.deiconify()
        self._ensure_visible()
        self._sync_rows()
        self.after(40, self._reposition)

    # -- 列表行：只保留可见的十来行复用，避免每次展开重建 89 个控件（约 450ms）
    def _on_list_scroll(self, first, last):
        # 滚动回调里只更新滑块，行复用放到空闲时做，避免回调里改 scrollregion 造成 Tcl 递归
        self._sbar.set(first, last)
        if self._sync_job is None:
            self._sync_job = self.after_idle(self._sync_rows_idle)

    def _sync_rows_idle(self):
        self._sync_job = None
        self._sync_rows()

    def _make_row(self):
        row = tk.Frame(self._home, bg=CARD, cursor="hand2")
        row.pack_propagate(False)
        title = tk.Label(row, font=(UI_FONT, 11), bg=CARD, fg=TEXT, anchor="w", padx=12)
        code = tk.Label(row, font=(UI_FONT, 9), bg=CARD, fg=MUTED, anchor="e", padx=12)
        code.pack(side=tk.RIGHT, fill=tk.Y)
        title.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        row._title, row._code, row._index = title, code, -1
        row.bind("<Button-1>", lambda _e, w=row: self._pick(w._index))
        row.bind("<Enter>", lambda _e, w=row: self._hover(w._index))
        row.bind("<MouseWheel>", self._wheel)
        for child in (title, code):
            child.bind("<Button-1>", lambda _e, w=row: self._pick(w._index))
            child.bind("<Enter>", lambda _e, w=row: self._hover(w._index))
            child.bind("<MouseWheel>", self._wheel)
        return row

    def _sync_rows(self):
        if self._syncing:
            return
        total = len(self._matches)
        if not total or self._popup is None or not self._popup.winfo_exists():
            return
        self._syncing = True
        try:
            if self._last_total != total:
                self._last_total = total
                self._home.configure(height=total * self.ROW_H)
                self._list.configure(
                    scrollregion=(0, 0, max(1, self._list.winfo_width()), total * self.ROW_H))
            try:
                top = self._list.yview()[0]
            except tk.TclError:
                top = 0.0
            want = min(self.VISIBLE + 2, total)
            start = max(0, min(total - want, int(top * total)))
            while len(self._pool) < want:
                self._pool.append(self._make_row())
            for k, row in enumerate(self._pool):
                idx = start + k
                if idx >= total:
                    row.place_forget()
                    continue
                entry = self._matches[idx]
                row._index = idx
                row._title.configure(text=entry.get("zh") or entry.get("en") or "")
                row._code.configure(text=rx.charge_citation(entry))
                row.place(x=0, y=idx * self.ROW_H, relwidth=1.0, height=self.ROW_H)
            self._rows = self._pool[:want]
            self._style_rows()
        finally:
            self._syncing = False

    def _reposition(self):
        if self._popup is not None and self._popup.winfo_exists() and self._matches:
            self._place_popup()

    def _place_popup(self):
        if not self.winfo_ismapped():
            self.after(30, self._place_popup)
            return
        self.update_idletasks()
        width = max(300, self.canvas.winfo_width())
        rows = len(self._matches)
        height = min(rows, self.VISIBLE) * self.ROW_H + 8
        if rows > self.VISIBLE:
            self._sbar.grid(row=0, column=1, sticky="ns")
            width += 12
        else:
            self._sbar.grid_remove()
        x = self.canvas.winfo_rootx()
        top = self.canvas.winfo_rooty()
        bottom = top + self.canvas.winfo_height()
        y = bottom + self.GAP
        if y + height > self.winfo_screenheight() - 10:
            above = top - height - 8
            if above > 10:
                y = above
            else:
                y = max(10, self.winfo_screenheight() - height - 10)
        self._popup.geometry(f"{width}x{height}+{x}+{y}")
        self._popup.lift()
        self._popup.attributes("-topmost", True)

    def _style_rows(self):
        palette = institution_palette(self)
        for row in self._rows:
            bg = palette.tint if getattr(row, "_index", -1) == self._active else palette.surface
            row.configure(bg=bg)
            row._title.configure(bg=bg)
            row._code.configure(bg=bg)

    def _hover(self, index):
        self._active = index
        self._style_rows()
        return "break"

    def _nav(self, step):
        if not self._matches:
            return "break"
        self._active = max(0, min(len(self._matches) - 1, self._active + step))
        self._style_rows()
        self._ensure_visible()
        return "break"

    def _pick(self, index):
        if 0 <= index < len(self._matches):
            self.add(self._matches[index])
        return "break"

    def _accept(self, _event=None):
        if self._ph:
            return "break"
        if self._matches and self._popup is not None and self._popup.winfo_exists():
            self._pick(self._active)
            return "break"
        text = "" if self._ph else self.entry.get().strip()
        if text:
            for entry in self.library:
                if text in (entry.get("zh"), entry.get("en"), entry.get("code"),
                            rx.charge_citation(entry), rx.charge_label(entry)):
                    self.add(entry)
                    return "break"
            self.add({"zh": text, "en": "", "code": ""})
        return "break"

    def _hide_popup(self):
        self._matches = []
        if self._popup is not None and self._popup.winfo_exists():
            self._popup.withdraw()

    # -- 数据
    def add(self, entry):
        label = rx.charge_label(entry)
        if any(rx.charge_label(tag) == label for tag in self.tags):
            self._ph = False
            self.entry.configure(fg=TEXT)
            self.entry.delete(0, tk.END)
            self._hide_popup()
            return
        self.tags.append(dict(entry))
        self._ph = False
        self.entry.configure(fg=TEXT)
        self.entry.delete(0, tk.END)
        if not self._focused:
            self._show_placeholder()
        self._hide_popup()
        self._redraw()
        if self.on_change:
            self.on_change()

    def remove_at(self, index):
        if 0 <= index < len(self.tags):
            self.tags.pop(index)
            self._redraw()
            if self.on_change:
                self.on_change()

    def get(self) -> str:
        return "；".join(rx.charge_label(tag) for tag in self.tags)

    def payload(self) -> list:
        return [rx.charge_label(tag) for tag in self.tags]

    def set(self, value):
        self.tags = []
        if isinstance(value, str):
            parts = [part.strip() for part in re.split(r"[；;\n，,]", value) if part.strip()]
        else:
            parts = [str(x).strip() for x in (value or []) if str(x).strip()]
        for part in parts:
            hit = None
            for entry in self.library:
                if part in (entry.get("zh"), entry.get("en"), entry.get("code"),
                            rx.charge_citation(entry), rx.charge_label(entry)):
                    hit = entry
                    break
            self.tags.append(dict(hit) if hit else {"zh": part, "en": "", "code": ""})
        self._ph = False
        self.entry.configure(fg=TEXT)
        self.entry.delete(0, tk.END)
        self._redraw()
        if not self._focused:
            self._show_placeholder()

    def clear(self):
        self.tags = []
        self._ph = False
        self.entry.configure(fg=TEXT)
        self.entry.delete(0, tk.END)
        self._redraw()

    def focus(self):
        self.entry.focus_set()


# ---------------------------------------------------------------- 嫌疑人编辑

class SuspectRow(tk.Frame):
    def __init__(self, parent, index, on_change, on_remove, library=None):
        super().__init__(parent, bg=CARD)
        self.on_change = on_change
        self.index_var = tk.StringVar(value=f"#{index}")
        self._stacked = False
        self.columnconfigure(1, weight=3)
        self.columnconfigure(4, weight=4)

        self.index_label = tk.Label(self, textvariable=self.index_var, font=(UI_FONT, 10, "bold"),
                                    bg=CARD, fg=MUTED, width=3, anchor="w")
        self.index_label.grid(row=0, column=0, sticky="w", padx=(0, 6))

        self.name = RoundInput(self, hint="姓名 Name", on_change=on_change, width=82)
        self.name.grid(row=0, column=1, sticky="ew", padx=(0, 8))

        self.sex_var = tk.StringVar(value="")
        self.sex = RoundCombo(self, rx.SEX_CHOICES.values(), self.sex_var, on_change=on_change,
                              width=106, hint="性别", clear_label="清空 clear")
        self.sex.grid(row=0, column=2, sticky="ew", padx=(0, 8))

        dob_box = tk.Frame(self, bg=CARD)
        dob_box.grid(row=0, column=3, sticky="ew", padx=(0, 8))
        self.dob = RoundInput(dob_box, hint="MM/DD/YYYY", on_change=on_change, width=128)
        self.dob.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.cal_btn = tk.Button(
            dob_box, bg=CARD, bd=0, relief=tk.FLAT, cursor="hand2", padx=2, pady=0,
            command=self.open_calendar,
        )
        self.cal_btn.pack(side=tk.LEFT, padx=(4, 0))
        self._apply_palette(institution_palette(self))
        self.dob.widget.bind("<FocusOut>", self._dob_changed, add="+")

        self.charges = ChargeField(self, on_change=on_change, width=160, library=library)
        self.charges.grid(row=0, column=4, sticky="ew", padx=(0, 8))

        self.remove_btn = tk.Button(
            self, text="×", font=(UI_FONT, 11), bg=CARD, fg=MUTED, bd=0, relief=tk.FLAT,
            activebackground="#FBEEEE", activeforeground="#B4543C", cursor="hand2",
            padx=6, command=lambda: on_remove(self),
        )
        self.remove_btn.grid(row=0, column=5, sticky="e")
        bind_hover_reveal(self, self.remove_btn)
        self.bind("<Configure>", self._reflow)

    def _apply_palette(self, palette):
        self.cal_btn.configure(image=get_calendar_icon(self, palette), activebackground=palette.tint)

    def _reflow(self, event):
        dob_box = self.dob.master
        fields = (self.index_label, self.name, self.sex, dob_box, self.charges, self.remove_btn)
        wide_width = sum(field.winfo_reqwidth() for field in fields) + 6 + 4 * 8
        stacked = event.width < wide_width
        if stacked == self._stacked:
            return
        self._stacked = stacked
        self.columnconfigure(1, weight=0 if stacked else 3)
        self.columnconfigure(2, weight=1 if stacked else 0)
        self.columnconfigure(4, weight=0 if stacked else 4)
        if stacked:
            self.name.grid_configure(columnspan=2)
            self.sex.grid_configure(column=3, columnspan=2)
            dob_box.grid_configure(row=1, column=1, pady=(6, 0))
            self.charges.grid_configure(row=1, column=2, columnspan=3, pady=(6, 0))
        else:
            self.name.grid_configure(columnspan=1)
            self.sex.grid_configure(column=2, columnspan=1)
            dob_box.grid_configure(row=0, column=3, pady=0)
            self.charges.grid_configure(row=0, column=4, columnspan=1, pady=0)

    def open_calendar(self):
        current = parse_date(self.dob.get()) or date.today()
        CalendarPopup(self.cal_btn, current, self._picked)

    def _picked(self, value):
        self.dob.set(value.strftime("%m/%d/%Y"))
        if self.on_change:
            self.on_change()

    def _dob_changed(self, _event=None):
        parsed = parse_date(self.dob.get())
        if parsed and parsed.strftime("%m/%d/%Y") != self.dob.get():
            self.dob.set(parsed.strftime("%m/%d/%Y"))

    def set_index(self, index):
        self.index_var.set(f"#{index}")

    def data(self):
        name = self.name.get()
        sex = self.sex_var.get().strip()
        dob = self.dob.get()
        charges = self.charges.get()
        parsed = parse_date(dob)
        if parsed:
            dob = parsed.strftime("%m/%d/%Y")
        if name or sex or dob or charges:
            return {
                "name": name,
                "sex": sex,
                "dob": dob,
                "charges": charges,
                "charges_list": self.charges.payload(),
            }
        return None

    def fill(self, name="", dob="", charges="", sex=""):
        self.name.set(name)
        self.sex_var.set(rx.SEX_CHOICES.get(rx.sex_key(sex), ""))
        self.dob.set(dob)
        self.charges.set(charges)


class AddRowButton(tk.Button):
    def __init__(self, parent, text, command):
        super().__init__(parent, text=text, command=command, font=(UI_FONT, 10, "bold"),
                         bd=0, relief=tk.FLAT, cursor="hand2", padx=12, pady=4)
        self._apply_palette(institution_palette(self))

    def _apply_palette(self, palette):
        active = "#DCE6F0" if palette is profiles.POLICE_PALETTE else palette.selection
        self.configure(bg=palette.tint, fg=palette.primary, activebackground=active)


class SuspectsEditor(tk.Frame):
    def __init__(self, parent, on_change, library=None):
        self.library = library
        super().__init__(parent, bg=CARD)
        self.on_change = on_change
        self.rows = []

        bar = tk.Frame(self, bg=CARD)
        bar.pack(fill=tk.X, pady=(0, 8))
        tk.Label(bar, text="可添加多名嫌疑人，右侧预览与导出文档同步", font=(UI_FONT, 9),
                 bg=CARD, fg=MUTED).pack(side=tk.LEFT)

        self.add_btn = AddRowButton(bar, "＋ 添加嫌疑人", self.add_row)
        self.add_btn.pack(side=tk.RIGHT)

        self.container = tk.Frame(self, bg=CARD)
        self.container.pack(fill=tk.X)

    def add_row(self, focus=True):
        if len(self.rows) >= 10:
            messagebox.showinfo("提示", "最多添加 10 名嫌疑人。")
            return None
        row = SuspectRow(self.container, len(self.rows) + 1, self.on_change, self.remove_row, self.library)
        row.pack(fill=tk.X, pady=(0, 10))
        self.rows.append(row)
        if focus:
            row.name.focus()
        self.on_change()
        return row

    def remove_row(self, row):
        if row in self.rows:
            self.rows.remove(row)
            row.destroy()
            for idx, item in enumerate(self.rows, 1):
                item.set_index(idx)
            if not self.rows:
                self.add_row(focus=False)
            self.on_change()

    def data(self):
        out = []
        for row in self.rows:
            item = row.data()
            if item:
                out.append(item)
        return out

    def fill(self, items):
        for row in list(self.rows):
            row.destroy()
        self.rows = []
        for idx, item in enumerate(items or [], 1):
            row = SuspectRow(self.container, idx, self.on_change, self.remove_row, self.library)
            row.pack(fill=tk.X, pady=(0, 10))
            row.fill(item.get("name", ""), item.get("dob", ""), item.get("charges", ""),
                     item.get("sex", ""))
            self.rows.append(row)
        if not self.rows:
            self.add_row(focus=False)

    def clear(self):
        for row in list(self.rows):
            row.destroy()
        self.rows = []
        self.add_row(focus=False)


# ---------------------------------------------------------------- 人员编辑

class PersonRow(tk.Frame):
    """一名涉案警员：姓名 + 性别 + 警号。"""

    def __init__(self, parent, on_change, on_remove):
        super().__init__(parent, bg=CARD)
        self.on_change = on_change
        self.columnconfigure(0, weight=1, uniform="per")
        self.columnconfigure(1, weight=0, minsize=106)
        self.columnconfigure(2, weight=0, minsize=150)

        self.name = RoundInput(self, hint="姓名 Name", on_change=on_change, width=150)
        self.name.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        self.sex_var = tk.StringVar(value="")
        self.sex = RoundCombo(self, rx.SEX_CHOICES.values(), self.sex_var, on_change=on_change,
                              width=106, hint="性别", clear_label="清空 clear")
        self.sex.grid(row=0, column=1, sticky="ew", padx=(0, 8))

        self.serial = RoundInput(self, hint="警员编号 Serial#", on_change=on_change, width=140)
        self.serial.grid(row=0, column=2, sticky="ew", padx=(0, 8))

        self.remove_btn = tk.Button(
            self, text="×", font=(UI_FONT, 11), bg=CARD, fg=MUTED, bd=0, relief=tk.FLAT,
            activebackground="#FBEEEE", activeforeground="#B4543C", cursor="hand2",
            padx=6, command=lambda: on_remove(self),
        )
        self.remove_btn.grid(row=0, column=3, sticky="e")
        bind_hover_reveal(self, self.remove_btn)

    def data(self):
        name = self.name.get()
        sex = self.sex_var.get().strip()
        serial = self.serial.get()
        if name or sex or serial:
            return {"name": name, "sex": sex, "serial": serial}
        return None

    def fill(self, name="", serial="", sex=""):
        self.name.set(name)
        self.sex_var.set(rx.SEX_CHOICES.get(rx.sex_key(sex), ""))
        self.serial.set(serial)


class PersonEditor(tk.Frame):
    """涉案警员列表，可增删。"""

    def __init__(self, parent, on_change, limit=8):
        super().__init__(parent, bg=CARD)
        self.on_change = on_change
        self.limit = limit
        self.rows = []

        bar = tk.Frame(self, bg=CARD)
        bar.pack(fill=tk.X, pady=(0, 8))
        tk.Label(bar, text="可添加多名涉案警员，右侧预览与导出同步", font=(UI_FONT, 9),
                 bg=CARD, fg=MUTED).pack(side=tk.LEFT)

        AddRowButton(bar, "＋ 添加警员", self.add_row).pack(side=tk.RIGHT)

        self.container = tk.Frame(self, bg=CARD)
        self.container.pack(fill=tk.X)

    def add_row(self, focus=True):
        if len(self.rows) >= self.limit:
            messagebox.showinfo("提示", f"最多添加 {self.limit} 名涉案警员。")
            return None
        row = PersonRow(self.container, self.on_change, self.remove_row)
        row.pack(fill=tk.X, pady=(0, 10))
        self.rows.append(row)
        if focus:
            row.name.focus()
        self.on_change()
        return row

    def remove_row(self, row):
        if row in self.rows:
            self.rows.remove(row)
            row.destroy()
            if not self.rows:
                self.add_row(focus=False)
            self.on_change()

    def data(self):
        return [item for item in (row.data() for row in self.rows) if item]

    def fill(self, items):
        for row in list(self.rows):
            row.destroy()
        self.rows = []
        for item in items or []:
            row = PersonRow(self.container, self.on_change, self.remove_row)
            row.pack(fill=tk.X, pady=(0, 10))
            row.fill(item.get("name", ""), item.get("serial", ""), item.get("sex", ""))
            self.rows.append(row)
        if not self.rows:
            self.add_row(focus=False)

    def clear(self):
        self.fill([])


# ---------------------------------------------------------------- 当事人编辑

PARTY_ROLES = ["目击者 Witness", "报案人 Reporting Party", "受害人 Victim"]


class PartyRow(tk.Frame):
    """当事人：身份（目击者 / 报案人 / 受害人）+ 姓名 + 性别。"""

    def __init__(self, parent, on_change, on_remove):
        super().__init__(parent, bg=CARD)
        self.on_change = on_change
        self.columnconfigure(0, weight=0, minsize=196)
        self.columnconfigure(1, weight=1, uniform="par")
        self.columnconfigure(2, weight=0, minsize=106)

        self.role_var = tk.StringVar(value=PARTY_ROLES[0])
        self.role = RoundCombo(self, PARTY_ROLES, self.role_var, on_change=on_change, width=190)
        self.role.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        self.name = RoundInput(self, hint="姓名 Name", on_change=on_change, width=130)
        self.name.grid(row=0, column=1, sticky="ew", padx=(0, 8))

        self.sex_var = tk.StringVar(value="")
        self.sex = RoundCombo(self, rx.SEX_CHOICES.values(), self.sex_var, on_change=on_change,
                              width=106, hint="性别", clear_label="清空 clear")
        self.sex.grid(row=0, column=2, sticky="ew", padx=(0, 8))

        self.remove_btn = tk.Button(
            self, text="×", font=(UI_FONT, 11), bg=CARD, fg=MUTED, bd=0, relief=tk.FLAT,
            activebackground="#FBEEEE", activeforeground="#B4543C", cursor="hand2",
            padx=6, command=lambda: on_remove(self),
        )
        self.remove_btn.grid(row=0, column=3, sticky="e")
        bind_hover_reveal(self, self.remove_btn)

    def data(self):
        name = self.name.get()
        sex = self.sex_var.get().strip()
        if name:
            return {"role": self.role_var.get(), "name": name, "sex": sex}
        return None

    def fill(self, role="", name="", sex=""):
        if role in PARTY_ROLES:
            self.role_var.set(role)
        self.name.set(name)
        self.sex_var.set(rx.SEX_CHOICES.get(rx.sex_key(sex), ""))


class PartyEditor(tk.Frame):
    """目击者 / 报案人 / 受害人 列表，可增删。"""

    def __init__(self, parent, on_change, limit=10):
        super().__init__(parent, bg=CARD)
        self.on_change = on_change
        self.limit = limit
        self.rows = []

        bar = tk.Frame(self, bg=CARD)
        bar.pack(fill=tk.X, pady=(0, 8))
        tk.Label(bar, text="可选择身份并添加多人，右侧预览与导出同步", font=(UI_FONT, 9),
                 bg=CARD, fg=MUTED).pack(side=tk.LEFT)

        AddRowButton(bar, "＋ 添加人员", self.add_row).pack(side=tk.RIGHT)

        self.container = tk.Frame(self, bg=CARD)
        self.container.pack(fill=tk.X)

    def add_row(self, focus=True):
        if len(self.rows) >= self.limit:
            messagebox.showinfo("提示", f"最多添加 {self.limit} 名当事人。")
            return None
        row = PartyRow(self.container, self.on_change, self.remove_row)
        row.pack(fill=tk.X, pady=(0, 10))
        self.rows.append(row)
        if focus:
            row.name.focus()
        self.on_change()
        return row

    def remove_row(self, row):
        if row in self.rows:
            self.rows.remove(row)
            row.destroy()
            if not self.rows:
                self.add_row(focus=False)
            self.on_change()

    def data(self):
        return [item for item in (row.data() for row in self.rows) if item]

    def fill(self, items):
        for row in list(self.rows):
            row.destroy()
        self.rows = []
        for item in items or []:
            row = PartyRow(self.container, self.on_change, self.remove_row)
            row.pack(fill=tk.X, pady=(0, 10))
            row.fill(item.get("role", ""), item.get("name", ""), item.get("sex", ""))
            self.rows.append(row)
        if not self.rows:
            self.add_row(focus=False)

    def clear(self):
        self.fill([])


# ---------------------------------------------------------------- 预览面板

class PreviewPanel(tk.Frame):
    MIN_ZOOM = 1.0
    MAX_ZOOM = 2.4
    MAX_RENDER_WIDTH = 2400
    MAX_RENDER_PIXELS = 4_000_000
    PAGE_TOP = 20
    HINT = "与 PDF / PNG 导出同版式 · 滚轮缩放 · 按住左键拖拽"

    def __init__(self, parent, get_data, logo_path):
        super().__init__(parent, bg=PREVIEW_BG)
        self.get_data = get_data
        self.logo_path = logo_path
        self._photo = None
        self._job = None
        self._last_width = 0
        self._zoom = 1.0
        self._zoom_anchor = None
        self._render_failed = False
        self._drag_point = None
        self._drag_active = False
        self._last_press = 0.0
        self._last_press_pos = None
        self._page_x = 10

        bar = tk.Frame(self, bg=PREVIEW_BG, padx=18, pady=12)
        bar.pack(fill=tk.X)
        tk.Label(bar, text="实时预览", font=(FONT_CN, 13, "bold"), bg=PREVIEW_BG, fg=INK).pack(side=tk.LEFT)
        tk.Label(bar, text="LIVE PREVIEW", font=(FONT_EN, 9), bg=PREVIEW_BG, fg=MUTED).pack(side=tk.LEFT, padx=(10, 0))
        self._hint = tk.Label(bar, text=self.HINT,
                              font=(UI_FONT, 9), bg=PREVIEW_BG, fg=MUTED)
        self._hint.pack(side=tk.RIGHT)

        holder = tk.Frame(self, bg=PREVIEW_BG)
        holder.pack(fill=tk.BOTH, expand=True, padx=(18, 0), pady=(0, 16))

        self.canvas = tk.Canvas(holder, bg=PREVIEW_BG, highlightthickness=0, bd=0)
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.scroll = RoundBar(holder, command=self.canvas.yview, width=SCROLL_W,
                               bg=PREVIEW_BG, track="#DCE4EE")
        self.scroll.pack(side=tk.RIGHT, fill=tk.Y, padx=(6, 8))
        self.canvas.configure(yscrollcommand=self.scroll.set)

        self.canvas.bind("<Configure>", self._on_resize)
        self.canvas.bind("<MouseWheel>", self._wheel)
        self.canvas.bind("<Control-MouseWheel>", self._zoom_wheel)
        self.canvas.bind("<Shift-MouseWheel>", self._pan)
        self.canvas.bind("<ButtonPress-1>", self._drag_start)
        self.canvas.bind("<B1-Motion>", self._drag_move)
        self.canvas.bind("<ButtonRelease-1>", self._drag_end)
        # 绑在顶层窗口：点过预览后焦点在根窗口，绑在 canvas 上收不到这个键
        self.winfo_toplevel().bind("<Control-Key-0>", self._reset_shortcut, add="+")

    def _reset_shortcut(self, _event=None):
        self.reset_zoom()

    def scroll_by(self, step):
        self.canvas.yview_scroll(int(step), "units")

    # -- 滚轮缩放、左键拖拽平移（看图工具的习惯操作）
    def _wheel(self, event):
        if self.winfo_toplevel().focus_displayof() is None:
            return "break"
        return self._zoom_at(event, 0.1 if event.delta > 0 else -0.1)

    def _zoom_wheel(self, event):
        return self._zoom_at(event, 0.1 if event.delta > 0 else -0.1)

    def _zoom_at(self, event, step):
        # 先算限幅后的目标值：没真的变就别留锚点，否则下一次重绘会把视口拽回旧位置
        target = max(self.MIN_ZOOM, min(self.MAX_ZOOM, round(self._zoom + step, 2)))
        if abs(target - self._zoom) < 0.01:
            return "break"
        # 记住光标下的页面位置，重绘后还落回同一处，缩放不会乱跳
        self._zoom_anchor = (event.x, event.y, self._point_fraction(event.x, event.y))
        return self._set_zoom(target)

    def _point_fraction(self, x, y):
        w = self._photo.width() if self._photo is not None else 1
        h = self._photo.height() if self._photo is not None else 1
        cx = self.canvas.canvasx(x) - self._page_x
        cy = self.canvas.canvasy(y) - self.PAGE_TOP
        return (min(1.0, max(0.0, cx / max(1, w))), min(1.0, max(0.0, cy / max(1, h))))

    def _pan(self, event):
        """Shift+滚轮左右平移（拖拽之外的备选）。"""
        units = -int(event.delta / 120)
        if units:
            self._flush_zoom_render()
            self.canvas.xview_scroll(units, "units")
        return "break"

    def _flush_zoom_render(self):
        """有待处理的缩放重绘就先立刻画完，否则它稍后按旧锚点把紧跟其后的平移拉回去。"""
        if self._job is None or self._zoom_anchor is None:
            return
        try:
            self.after_cancel(self._job)
        except tk.TclError:
            pass
        self.render()

    # 单击本身什么都不做，等指针挪出阈值才开始拖，免得抢掉“点空白处收面板”的默认行为
    def _drag_start(self, event):
        now = time.monotonic()
        px, py = self._last_press_pos if self._last_press_pos else (None, None)
        near = px is not None and abs(event.x - px) <= 6 and abs(event.y - py) <= 6
        if near and now - self._last_press < 0.35:
            # 双击复位；照旧让事件继续冒泡，点空白处收起面板的逻辑不受影响
            self._last_press = 0.0
            self._last_press_pos = None
            self._drag_point = None
            self._drag_active = False
            self.reset_zoom()
            return
        self._last_press = now
        self._last_press_pos = (event.x, event.y)
        self._drag_point = (event.x, event.y)
        self._drag_active = False

    def _drag_move(self, event):
        if self._drag_point is None:
            return "break"
        ox, oy = self._drag_point
        if not self._drag_active:
            if abs(event.x - ox) < 4 and abs(event.y - oy) < 4:
                return "break"
            self._drag_active = True
            try:
                self.canvas.configure(cursor="fleur")
            except tk.TclError:
                self.canvas.configure(cursor="hand2")
        self._flush_zoom_render()
        self.canvas.scan_mark(ox, oy)
        self.canvas.scan_dragto(event.x, event.y, gain=1)
        self._drag_point = (event.x, event.y)
        return "break"

    def _drag_end(self, _event):
        if self._drag_active:
            self.canvas.configure(cursor="")
            # 真拖过就不算双击的第一下，避免连续拖拽被误判成复位
            self._last_press = 0.0
            self._last_press_pos = None
        self._drag_active = False
        self._drag_point = None
        return "break"

    def _set_zoom(self, value):
        value = max(self.MIN_ZOOM, min(self.MAX_ZOOM, round(float(value), 2)))
        if abs(value - self._zoom) < 0.01 and not self._render_failed:
            return "break"
        self._zoom = value
        self.schedule(40)
        return "break"

    def reset_zoom(self):
        self._zoom_anchor = None
        return self._set_zoom(self.MIN_ZOOM)

    def _on_resize(self, event):
        if abs(event.width - self._last_width) < 12:
            return
        self._last_width = event.width
        self.schedule(150)

    def schedule(self, delay=320):
        if self._job is not None:
            try:
                self.after_cancel(self._job)
            except tk.TclError:
                pass
        self._job = self.after(delay, self.render)

    def render(self):
        self._job = None
        anchor = self._zoom_anchor
        self._zoom_anchor = None
        fit = self.canvas.winfo_width() - 40
        if fit < 320:
            return
        target_width = int(fit * self._zoom)
        try:
            img = rx.preview_image(self.get_data(), self.logo_path,
                                   min(self.MAX_RENDER_WIDTH, target_width),
                                   max_pixels=self.MAX_RENDER_PIXELS)
            photo = ImageTk.PhotoImage(img)
        except Exception:
            traceback.print_exc()
            self._render_failed = True
            hint = "预览刷新失败（当前显示旧画面）" if self._photo is not None else "预览加载失败"
            self._hint.configure(text=hint)
            return
        canvas = self.canvas
        canvas.delete("all")
        total_w = canvas.winfo_width()
        top = self.PAGE_TOP
        x = max(10, (total_w - img.width) // 2)
        self._page_x = x
        canvas.create_rectangle(x + 6, top + 6, x + img.width + 6, top + img.height + 6,
                                fill="#D3DAE3", outline="")
        canvas.create_image(x, top, anchor="nw", image=photo)
        self._photo = photo
        # 放大后页面比画布宽，滚动区跟着放宽，拖拽才拖得动
        region_w = max(total_w, img.width + 30)
        region_h = img.height + top + 26
        canvas.configure(scrollregion=(0, 0, region_w, region_h))
        # 缩放前光标下的那一点，重绘后仍留在光标下
        if anchor is not None:
            ax, ay, (fx, fy) = anchor
            canvas.xview_moveto(max(0.0, min(1.0, (x + fx * img.width - ax) / region_w)))
            canvas.yview_moveto(max(0.0, min(1.0, (top + fy * img.height - ay) / region_h)))
        self._render_failed = False
        hint = self.HINT
        if img.width < target_width:
            hint = f"预览 {img.width / fit:.0%}（已达尺寸上限）"
        elif self._zoom > self.MIN_ZOOM:
            hint += f" · {self._zoom:.0%}"
        self._hint.configure(text=hint)


# ---------------------------------------------------------------- 开场动画

OPENING_LOAD_TIMEOUT = 10
OPENING_BG = "#172229"
# 只用程序内置的 EOSA 动画，忽略 EXE 旁的自定义资源。
OPENING_PATH = Path(__file__).resolve().parent / "assets" / "opening_animation.png"


def play_opening_animation(root, on_complete):
    results = SimpleQueue()
    cancelled = Event()
    cover = None
    timer = None
    photo = None

    def load_frames():
        try:
            with Image.open(OPENING_PATH) as image:
                first = int(image.info.get("default_image", False))
                frame_count = getattr(image, "n_frames", 1)
                if frame_count - first < 2:
                    raise ValueError("开屏动画至少需要两帧")
                frames = []
                for index in range(first, frame_count):
                    if cancelled.is_set():
                        return
                    image.seek(index)
                    frame = image.convert("RGBA")
                    duration = max(1, round(image.info.get("duration", 0)))
                    frames.append((frame, duration))
        except Exception:
            traceback.print_exc()
            frames = None
        if not cancelled.is_set() and monotonic() <= deadline:
            results.put(frames)

    def cleanup(_event):
        cancelled.set()
        if timer is not None:
            cover.after_cancel(timer)

    def finish():
        try:
            if cover is not None:
                cover.destroy()
        finally:
            on_complete()

    def advance(frames):
        nonlocal photo, timer
        timer = None
        next_frame = next(frames, None)
        if next_frame is not None:
            frame, duration = next_frame
            try:
                if photo is None:
                    photo = ImageTk.PhotoImage(frame, master=root)
                    animation.configure(image=photo)
                else:
                    photo.paste(frame)
                timer = cover.after(duration, advance, frames)
                return
            except Exception:
                traceback.print_exc()
        finish()

    def wait_for_frames():
        nonlocal timer
        timer = None
        frames = None
        try:
            if not results.empty():
                frames = results.get_nowait()
            else:
                remaining = deadline - monotonic()
                if remaining > 0:
                    delay = min(50, max(1, round(remaining * 1000)))
                    timer = cover.after(delay, wait_for_frames)
                    return
        except Exception:
            traceback.print_exc()
        if frames is None:
            finish()
        else:
            advance(iter(frames))

    try:
        cover = tk.Frame(root, bg=OPENING_BG)
        cover.bind("<Destroy>", cleanup)
        animation = tk.Label(cover, bg=OPENING_BG, borderwidth=0, highlightthickness=0)
        animation.place(relx=0.5, rely=0.5, anchor="center")
        cover.place(relwidth=1, relheight=1)
        deadline = monotonic() + OPENING_LOAD_TIMEOUT
        Thread(target=load_frames, daemon=True).start()
        timer = cover.after(0, wait_for_frames)
    except Exception:
        traceback.print_exc()
        finish()


# ---------------------------------------------------------------- 主程序

def _window_bounds(root):
    """Return usable desktop and outer window bounds in screen coordinates."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        work, frame = wintypes.RECT(), wintypes.RECT()
        get_ancestor = user32.GetAncestor
        get_ancestor.restype = wintypes.HWND
        hwnd = get_ancestor(wintypes.HWND(root.winfo_id()), 2)  # GA_ROOT: Tk's wrapper
        if (hwnd and user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(work), 0)  # SPI_GETWORKAREA
                and user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(frame))):
            return ((work.left, work.top, work.right, work.bottom),
                    (frame.left, frame.top, frame.right, frame.bottom))
        raise ctypes.WinError()

    x, y = root.winfo_x(), root.winfo_y()
    return ((0, 0, root.winfo_screenwidth(), root.winfo_screenheight()),
            (x, y, x + root.winfo_width(), y + root.winfo_height()))


def _center_main_window(root):
    def apply(bounds, border_w=0, border_h=0):
        left, top, right, bottom = bounds
        available_w = right - left - border_w
        available_h = bottom - top - border_h
        width, height = min(1500, available_w), min(940, available_h)
        x = left + (available_w - width) // 2
        y = top + (available_h - height) // 2
        root.minsize(min(1220, width), min(760, height))
        root.geometry(f"{width}x{height}+{x}+{y}")

    apply((0, 0, root.winfo_screenwidth(), root.winfo_screenheight()))
    if sys.platform != "win32":
        return

    # The native wrapper exists only after mapping. Never recenter on restore.
    def fit_frame():
        try:
            work, (x, y, right, bottom) = _window_bounds(root)
        except OSError:
            return  # Keep the screen-based placement if Win32 is unavailable.
        apply(work, right - x - root.winfo_width(), bottom - y - root.winfo_height())

    if root.winfo_ismapped():
        root.after_idle(fit_frame)
        return

    def on_map(event):
        if event.widget is root:
            root.unbind("<Map>", binding)
            root.after_idle(fit_frame)

    binding = root.bind("<Map>", on_map, add="+")


def _startup_notes(args):
    flag = "--post-update-notes"
    if "--smoke-test" in args or flag not in args:
        return None
    index = args.index(flag) + 1
    return consume_update_notes(Path(args[index]), APP_VERSION) if index < len(args) else None


def _show_release_notes(entry, previous, notes):
    if not entry.winfo_exists():
        return
    root = entry.winfo_toplevel()
    dialog = tk.Toplevel(root)
    dialog.withdraw()
    dialog.transient(root)
    dialog.title(f"更新日志 · {APP_VERSION}")
    dialog.configure(bg=CARD)
    dialog.resizable(False, False)
    title = f"已更新至 {APP_VERSION}" + (f"（原 {previous}）" if previous else "")
    tk.Label(dialog, text=title, bg=CARD, fg=root.institution_palette.primary,
             font=(FONT_CN, 16, "bold"), anchor="w").pack(fill="x", padx=24, pady=(20, 14))

    def close(_event=None):
        dialog.grab_release()
        dialog.destroy()
        if entry.winfo_exists():
            entry.enter_button.focus_set()
        return "break"

    button = ttk.Button(dialog, text="我知道了", style="Institution.Enter.TButton", command=close)
    button.pack(side="bottom", fill="x", padx=24, pady=16)
    panel = tk.Frame(dialog, bg=BG)
    panel.pack(fill="both", expand=True, padx=24)
    body = tk.Text(panel, wrap="word", relief="flat", bg=BG, fg=TEXT, font=(UI_FONT, 11),
                   padx=14, pady=10, spacing3=4, highlightthickness=0, cursor="arrow", takefocus=False)
    bar = ttk.Scrollbar(panel, command=body.yview, style="LSPD.Vertical.TScrollbar")
    bar.pack(side="right", fill="y")
    body.configure(yscrollcommand=bar.set)
    body.pack(fill="both", expand=True)
    body.tag_configure("heading", font=(UI_FONT, 13, "bold"), foreground=root.institution_palette.primary,
                       spacing1=6)
    body.tag_configure("bold", font=(UI_FONT, 11, "bold"))
    for text, tag in format_release_notes(notes):
        body.insert("end", text, (tag,))
    body.configure(state="disabled")
    dialog.protocol("WM_DELETE_WINDOW", close)
    dialog.bind("<Escape>", close)
    dialog.bind("<Return>", close)

    try:
        (left, top, right, bottom), (x1, y1, x2, y2) = _window_bounds(root)
    except OSError:
        left = top = 0
        right, bottom = root.winfo_screenwidth(), root.winfo_screenheight()
        x1, y1 = root.winfo_rootx(), root.winfo_rooty()
        x2, y2 = x1 + root.winfo_width(), y1 + root.winfo_height()
    # Reserve the owner's non-client area for the native dialog frame.
    dw, dh = x2 - x1 - root.winfo_width(), y2 - y1 - root.winfo_height()
    width, height = min(600, right - left - dw - 32), min(480, bottom - top - dh - 32)
    x = max(left, min(right - width - dw, (x1 + x2 - width - dw) // 2))
    y = max(top, min(bottom - height - dh, (y1 + y2 - height - dh) // 2))
    dialog.geometry(f"{width}x{height}+{x}+{y}")
    dialog.deiconify()
    dialog.update_idletasks()
    dialog.grab_set()
    button.focus_set()


class ReportApp:
    def __init__(self, root: tk.Tk, *, animate_startup=False, check_updates_on_startup=False,
                 catalog=None, post_update_notes=None):
        self.root = root
        self._post_update_notes = post_update_notes
        self.catalog = catalog if catalog is not None else profiles.PublishedCatalog()
        self._check_updates_on_startup = check_updates_on_startup
        self._updating = False
        self.fields = {}
        self.last_dir = os.path.join(os.path.expanduser("~"), "Desktop")
        available = self.catalog.load()
        if not available:
            raise ValueError("机构清单没有可用的配置。")
        self.profile = available.get(profiles.DEFAULT.short) or next(iter(available.values()))
        self.root.institution_palette = self.profile.palette
        self.department = self.profile.departments[0]
        self.logo_path = logo_path(self.profile, self.catalog)
        self.library = rx.load_penal_code(self.catalog.common_library)
        self.library_fallback = False

        self.root.title(f"{APP_NAME}  |  {APP_NAME_EN}")
        _center_main_window(self.root)
        self.root.configure(bg=BG)
        self.app_icon_path = resource_path(os.path.join("assets", "eosa-app.ico"))
        self._set_icon()
        self._init_style()
        if animate_startup:
            play_opening_animation(root, self._show_entry)
        else:
            self._show_form()

    def _show_entry(self):
        switching = hasattr(self, "preview")
        parent = self.root
        if switching:
            parent = tk.Toplevel(self.root)
            parent.withdraw()
            parent.title("切换机构与部门")
            parent.transient(self.root)
            parent.configure(bg=self.profile.palette.workspace)

        def enter(profile, department):
            if not self._apply_profile(profile, department, parent):
                return
            if switching:
                parent.destroy()
            else:
                entry.destroy()

        department = self.dept_var.get() if switching else self.department
        entry = InstitutionEntry(parent, self.profile, department, enter, parent.destroy if switching else None,
                                 combo_class=RoundCombo, catalog=self.catalog)
        if switching:
            entry.pack(padx=20, pady=20)
            parent.resizable(False, False)
            parent.bind("<Escape>", lambda _event: parent.destroy(), add="+")
            center_over(parent, self.root)
            parent.deiconify()
            parent.grab_set()
        else:
            entry.place(relx=0.5, rely=0.5, anchor="center")
            if self._post_update_notes is not None:
                self.root.after_idle(_show_release_notes, entry, *self._post_update_notes)
                self._post_update_notes = None

    def _apply_profile(self, profile, department, parent=None):
        parent = parent or self.root
        if self.catalog.load().get(profile.short) != profile or department not in profile.departments:
            messagebox.showwarning("机构或部门不可用", "请选择发布清单中的机构和部门。", parent=parent)
            return False
        library_path = self.catalog.asset(profile.library) if profile.library else None
        dedicated = rx.load_penal_code(library_path) if library_path else None
        fallback = bool(profile.library and not dedicated)
        if fallback and not messagebox.askokcancel(
                "专属法条库不可用", f"{profile.short} 的专属法条库缺失或无有效条目。是否临时使用公共库？", parent=parent):
            return False
        library = dedicated or rx.load_penal_code(self.catalog.common_library)
        if hasattr(self, "suspects") and (library != self.library or fallback != self.library_fallback
                                          or profile.library != self.profile.library):
            retained = [f"#{index}  {row.charges.get()}" for index, row in enumerate(self.suspects.rows, 1)
                        if row.charges.tags]
            if retained and not messagebox.askokcancel(
                    "复核跨库罪名", "以下条目来自切换前的草稿，不会自动替换。请核对是否适用于新法条库：\n\n"
                    + "\n".join(retained) + "\n\n确认适用并保留？取消可返回修改。", parent=parent):
                return False
        old_prefix = self.profile.prefix
        case = self.fields.get("case_no")
        number = case.get() if case else ""
        replace_prefix = False
        if old_prefix != profile.prefix and number.startswith(old_prefix + "-"):
            replace_prefix = messagebox.askyesno(
                "更新案件编号", f"是否将编号前缀 {old_prefix} 改为 {profile.prefix}？其余部分将保留。", parent=parent)

        self.logo_path = logo_path(profile, self.catalog)
        self.profile = profile
        self.department = department
        self.library = library
        self.library_fallback = fallback
        previous_palette = self.root.institution_palette
        self.root.institution_palette = profile.palette
        if not hasattr(self, "preview"):
            self._show_form()
            return True
        self._refresh_header()
        if previous_palette != profile.palette:
            self._sync_palette()
        self.preview.logo_path = self.logo_path
        self.dept_combo.close()
        self.dept_combo.values = list(profile.departments)
        self.dept_var.set(department)
        self.suspects.library = self.library
        for row in self.suspects.rows:
            row.charges._hide_popup()
            row.charges.library = self.library
        self.case_label.set(f"案件编号 {profile.prefix}#")
        case.hint = f"{profile.prefix}-2026-0001"
        if not number:
            case.clear()
        elif replace_prefix:
            case.set(profile.prefix + number[len(old_prefix):])
        self.status_var.set(f"当前机构：{profile.short} · {department}")
        self.preview.schedule(0)
        return True

    def _show_form(self):
        self._build()
        self.preview.schedule(400)
        if self._check_updates_on_startup:
            self.root.after_idle(lambda: self._check_for_updates(automatic=True))

    def _check_for_updates(self, *, automatic=False):
        if self._updating or self.update_button.instate(["disabled"]):
            return
        self.update_button.configure(state=tk.DISABLED, text="检查中…", cursor="")
        results = SimpleQueue()

        def fetch():
            try:
                results.put(check_for_update(APP_VERSION))
            except UpdateCheckError as exc:
                results.put(exc)

        def finish():
            if not self.root.winfo_exists():
                return
            try:
                update = results.get_nowait()
            except Empty:
                self.root.after(100, finish)
                return

            self.update_button.configure(state=tk.NORMAL, text="检查更新", cursor="hand2")
            if isinstance(update, UpdateCheckError):
                if not automatic:
                    messagebox.showwarning("检查更新", "暂时无法检查更新，请稍后再试。", parent=self.root)
            elif update is None:
                if not automatic:
                    messagebox.showinfo(
                        "检查更新", f"当前版本 {APP_VERSION}，暂无可下载的更新。", parent=self.root,
                    )
            else:
                self.update_button.configure(
                    text=f"新版 {update.version} · 更新",
                    command=lambda u=update: self._start_in_app_update(u),
                )
                if not automatic and messagebox.askyesno(
                    "发现新版本",
                    f"发现新版本 {update.version}（当前 {APP_VERSION}）。\n\n是否立即在软件内下载并安装更新？",
                    parent=self.root,
                ):
                    self._start_in_app_update(update)

        Thread(target=fetch, daemon=True).start()
        self.root.after(100, finish)

    def _start_in_app_update(self, update):
        if self._updating:
            return
        self_update = can_self_update()
        if self_update:
            try:
                ensure_writable_install_dir()
            except UpdateInstallError as exc:
                messagebox.showwarning("无法自动更新", str(exc), parent=self.root)
                return
            dest_dir = Path(tempfile.mkdtemp(prefix="eosa-report-update-"))
        else:
            downloads = Path.home() / "Downloads"
            dest_dir = downloads if downloads.is_dir() else Path.cwd()

        self._updating = True
        self.update_button.configure(state=tk.DISABLED, text="下载更新中…", cursor="")

        dialog = tk.Toplevel(self.root)
        dialog.title(f"下载更新 {update.version}")
        dialog.configure(bg=CARD)
        dialog.resizable(False, False)
        dialog.transient(self.root)
        dialog.grab_set()

        body = tk.Frame(dialog, bg=CARD, padx=24, pady=20)
        body.pack(fill=tk.BOTH, expand=True)
        tk.Label(
            body, text=f"正在下载新版本 {update.version}",
            font=(FONT_CN, 13, "bold"), bg=CARD, fg=INK, anchor="w",
        ).pack(fill=tk.X)
        status_var = tk.StringVar(value="正在连接更新服务器…")
        tk.Label(
            body, textvariable=status_var,
            font=(UI_FONT, 10), bg=CARD, fg=MUTED, anchor="w",
        ).pack(fill=tk.X, pady=(8, 12))

        bar = ttk.Progressbar(body, length=380, mode="indeterminate")
        bar.pack(fill=tk.X)
        bar.start(12)
        determinate = False

        cancel_event = Event()
        events = SimpleQueue()

        def request_cancel():
            cancel_event.set()
            cancel_btn.configure(state=tk.DISABLED, text="正在取消…")
            status_var.set("正在取消下载…")

        footer = tk.Frame(body, bg=CARD)
        footer.pack(fill=tk.X, pady=(16, 0))
        cancel_btn = ttk.Button(footer, text="取消", style="Update.TButton", command=request_cancel)
        cancel_btn.pack(side=tk.RIGHT)
        dialog.protocol("WM_DELETE_WINDOW", request_cancel)

        dialog.update_idletasks()
        dw, dh = dialog.winfo_reqwidth(), dialog.winfo_reqheight()
        rx_pos = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - dw) // 2)
        ry_pos = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - dh) // 2)
        dialog.geometry(f"+{rx_pos}+{ry_pos}")

        def worker():
            try:
                staged = download_update(
                    update,
                    dest_dir,
                    current_version=APP_VERSION,
                    progress_cb=lambda done, total: events.put(("progress", done, total)),
                    cancel_event=cancel_event,
                )
            except UpdateCancelledError:
                events.put(("cancelled", None))
            except UpdateDownloadError as exc:
                events.put(("error", str(exc)))
            else:
                events.put(("done", staged))

        def cleanup_temp_dir():
            if not self_update:
                return
            try:
                for child in dest_dir.iterdir():
                    child.unlink(missing_ok=True)
                dest_dir.rmdir()
            except OSError:
                pass

        def close_dialog():
            try:
                bar.stop()
            except tk.TclError:
                pass
            try:
                if dialog.winfo_exists():
                    dialog.grab_release()
                    dialog.destroy()
            except tk.TclError:
                pass

        def restore_button(label):
            self._updating = False
            self.update_button.configure(
                state=tk.NORMAL,
                text=label,
                cursor="hand2",
                command=lambda u=update: self._start_in_app_update(u),
            )

        def poll():
            nonlocal determinate
            if not self.root.winfo_exists():
                cancel_event.set()
                return
            latest_progress = None
            terminal = None
            while True:
                try:
                    item = events.get_nowait()
                except Empty:
                    break
                if item[0] == "progress":
                    latest_progress = item
                else:
                    terminal = item

            if latest_progress is not None and terminal is None:
                _, done, total = latest_progress
                done_mb = done / (1024 * 1024)
                if total and total > 0:
                    if not determinate:
                        bar.stop()
                        bar.configure(mode="determinate", maximum=100)
                        determinate = True
                    pct = min(100, int(done * 100 / total))
                    bar["value"] = pct
                    total_mb = total / (1024 * 1024)
                    status_var.set(f"已下载 {done_mb:.1f} MB / {total_mb:.1f} MB（{pct}%）")
                else:
                    status_var.set(f"已下载 {done_mb:.1f} MB…")

            if terminal is None:
                self.root.after(80, poll)
                return

            kind, payload = terminal
            if kind == "cancelled":
                close_dialog()
                cleanup_temp_dir()
                restore_button(f"新版 {update.version} · 更新")
                return
            if kind == "error":
                close_dialog()
                cleanup_temp_dir()
                restore_button(f"新版 {update.version} · 重试更新")
                messagebox.showwarning("更新失败", payload, parent=self.root)
                return

            if self_update:
                status_var.set("下载完成，正在安装并重启…")
                cancel_btn.configure(state=tk.DISABLED)
                try:
                    dialog.update_idletasks()
                except tk.TclError:
                    pass
                try:
                    install_update(payload, update=update, previous_version=APP_VERSION)
                except UpdateInstallError as exc:
                    close_dialog()
                    cleanup_temp_dir()
                    restore_button(f"新版 {update.version} · 重试更新")
                    messagebox.showwarning("安装失败", str(exc), parent=self.root)
                    return
                close_dialog()
                self.root.destroy()
            else:
                close_dialog()
                restore_button(f"新版 {update.version} · 更新")
                messagebox.showinfo(
                    "更新已下载",
                    f"新版本 {update.version} 已在软件内下载完成：\n{payload}\n\n"
                    "当前为源码运行模式，无法自动覆盖程序，请手动运行或替换。",
                    parent=self.root,
                )

        Thread(target=worker, daemon=True).start()
        self.root.after(80, poll)

    # ------------------------------------------------------------ 外观
    ICON_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]

    def _set_icon(self):
        """从打包的应用图标设置任务栏、主窗口和子窗口。"""
        ico = self.app_icon_path
        if not os.path.isfile(ico):
            ico = resource_path(os.path.join("assets", "app.ico"))
        if not os.path.isfile(ico):
            ico = self._build_icon_ico()
        if not ico:
            return
        try:
            self.root.iconbitmap(ico)              # 当前窗口
            self.root.iconbitmap(default=ico)      # 之后弹出的 Toplevel 也沿用
        except tk.TclError:
            pass

    def _build_icon_ico(self):
        """assets/*.ico 被 .gitignore 忽略，新克隆的仓库里没有，运行时从 logo 现场生成。"""
        src = self._first_logo()
        if not src:
            return None
        try:
            source = Path(src).read_bytes()
            digest = hashlib.sha256(source).hexdigest()
            cache_dir = Path(tempfile.gettempdir())
            target = cache_dir / f"lapd_report_app-{digest}.ico"
            if target.is_file():
                return str(target)

            with Image.open(BytesIO(source)) as image:
                art = image.convert("RGBA")
            box = art.getbbox()
            if box:
                art = art.crop(box)
            side = self.ICON_SIZES[-1][0]
            art = ImageOps.contain(art, (side, side), Image.Resampling.LANCZOS)
            canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
            canvas.paste(art, ((side - art.width) // 2, (side - art.height) // 2))
            with tempfile.TemporaryDirectory(dir=cache_dir) as temp_dir:
                staged = Path(temp_dir) / target.name
                canvas.save(staged, format="ICO", sizes=self.ICON_SIZES)
                os.replace(staged, target)
        except (OSError, ValueError, KeyError):
            return None
        return str(target)

    def _first_logo(self):
        for name in ("seal_256.png", "seal_128.png", "seal.png", "lspd-brand.png"):
            path = resource_path(os.path.join("assets", name))
            if os.path.isfile(path):
                return path
        return None

    def _init_style(self):
        style = ttk.Style(self.root)
        palette = self.profile.palette
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Enter.TButton", font=(UI_FONT, 11, "bold"), background=palette.primary,
                        foreground=CARD, padding=(16, 10), borderwidth=0, focuscolor=CARD)
        style.map("Enter.TButton", background=[("pressed", palette.primary), ("active", palette.interaction)])
        style.configure(
            "Update.TButton",
            font=(UI_FONT, 10), padding=(14, 5), width=-12,
            foreground=TEXT, background=CARD, bordercolor=BORDER,
            lightcolor=BORDER, darkcolor=BORDER, borderwidth=1,
            relief=tk.SOLID, focuscolor=palette.primary,
        )
        style.map(
            "Update.TButton",
            background=[("disabled", BG), ("pressed", PREVIEW_BG), ("active", BG)],
            foreground=[("disabled", MUTED)],
            bordercolor=[("focus", "!disabled", palette.primary)],
        )
        style.configure("Institution.Card.TFrame", background=CARD, bordercolor=BORDER,
                        lightcolor=BORDER, darkcolor=BORDER, borderwidth=1, relief=tk.SOLID)
        style.configure("Institution.Badge.TFrame", background=BG)
        style.configure("Institution.Navy.TFrame", background=palette.primary)
        style.configure("Institution.Gold.TFrame", background=palette.accent)
        style.configure("Institution.TLabel", font=(UI_FONT, 10), background=CARD, foreground=TEXT)
        style.configure("Institution.Title.TLabel", font=(FONT_CN, 19, "bold"), background=CARD, foreground=palette.primary)
        style.configure("Institution.Subtitle.TLabel", font=(FONT_EN, 11), background=CARD, foreground=MUTED)
        style.configure("Institution.Status.TLabel", font=(UI_FONT, 10), background=CARD, foreground=MUTED)
        style.configure("Institution.Notice.TLabel", font=(UI_FONT, 10), background=CARD, foreground="#994500")
        style.configure("Institution.Badge.TLabel", font=(UI_FONT, 14, "bold"), background=BG, foreground=palette.primary)
        style.configure("Institution.TEntry", font=(UI_FONT, 11), padding=(10, 6), fieldbackground=CARD,
                        foreground=TEXT, background=CARD, bordercolor=BORDER,
                        lightcolor=CARD, darkcolor=CARD, selectbackground=PREVIEW_BG, selectforeground=TEXT)
        style.configure(
            "LSPD.Vertical.TScrollbar",
            background="#C8D2DD", troughcolor=PREVIEW_BG, bordercolor=PREVIEW_BG,
            arrowcolor=MUTED, width=10,
        )

    # ------------------------------------------------------------ 结构
    def _build(self):
        self._build_header()
        self._build_footer()
        self._build_main()
        self._sync_palette()
        self.root.bind("<Control-s>", lambda _e: self.export_report())
        self.root.bind("<Control-S>", lambda _e: self.export_report())

    def _build_header(self):
        header = tk.Frame(self.root, bg=CARD)
        header.pack(fill=tk.X, side=tk.TOP)
        inner = tk.Frame(header, bg=CARD, padx=20, pady=8)
        inner.pack(fill=tk.X)

        self.badge = tk.Label(inner, bg=CARD, bd=0)
        self.badge.pack(side=tk.LEFT)
        titles = tk.Frame(inner, bg=CARD)
        self.title_cn = tk.Label(titles, font=(FONT_CN, 19, "bold"), bg=CARD, fg=INK)
        self.title_cn.pack(anchor="w")
        self.title_en = tk.Label(titles, font=(FONT_EN, 9), bg=CARD, fg=MUTED)
        self.title_en.pack(anchor="w", pady=(3, 0))

        right = tk.Frame(inner, bg=CARD)
        right.pack(side=tk.RIGHT)
        self.version_label = tk.Label(right, font=(FONT_EN, 10), bg=CARD, fg=self.profile.palette.primary)
        self.version_label.pack(anchor="e")
        self._refresh_header()
        formats = tk.Label(right, text="PDF / PNG / TXT / DOCX", font=(UI_FONT, 9), bg=CARD, fg=MUTED)
        formats.pack(anchor="e", pady=(2, 0))
        credits = tk.Label(right, text="OwenSalah-sk / OwenTydon", font=(FONT_EN, 8), bg=CARD, fg=MUTED)
        credits.pack(anchor="e", pady=(3, 0))
        self.header_frames = (header, inner, titles, right)
        self.header_details = (self.title_en, formats, credits)

        self.update_button = ttk.Button(
            inner, text="检查更新", style="Update.TButton",
            cursor="hand2", command=self._check_for_updates,
        )
        self.update_button.pack(side=tk.RIGHT, padx=(0, 12))
        ttk.Button(inner, text="切换机构 / 部门", style="Update.TButton",
                   command=self._show_entry).pack(side=tk.RIGHT, padx=(0, 12))
        titles.pack(side=tk.LEFT)

        self.header_rule = tk.Frame(self.root, height=2)
        self.header_rule.pack(fill=tk.X)
        self.header_accent = tk.Frame(self.root, height=1)
        self.header_accent.pack(fill=tk.X)

    def _refresh_header(self):
        english = f"{self.profile.name_en.upper()} · REPORT GENERATOR"
        self.root.title(f"{APP_NAME}  |  {self.profile.name_cn}")
        self.title_cn.configure(text=APP_NAME)
        self.title_en.configure(text=english)
        warning = " · 专属库不可用，临时使用公共库" if self.library_fallback else ""
        self.version_label.configure(text=f"{self.profile.short} · {APP_VERSION}{warning}")
        self.logo_image = None
        badge_path = self.logo_path
        if badge_path:
            with Image.open(badge_path) as image:
                self.logo_image = ImageTk.PhotoImage(image.convert("RGBA").resize((46, 46), Image.LANCZOS))
        palette = self.profile.palette
        badge_bg = palette.surface if self.logo_image or palette is profiles.POLICE_PALETTE else palette.primary
        self.badge.configure(image=self.logo_image or "", bg=badge_bg)
        self.badge.pack_configure(padx=(0, 12 if self.logo_image else 0))

    def _build_main(self):
        main = tk.Frame(self.root, bg=BG)
        main.pack(fill=tk.BOTH, expand=True)

        left = tk.Frame(main, bg=BG, width=FORM_WIDTH)
        left.pack(side=tk.LEFT, fill=tk.Y)
        left.pack_propagate(False)
        self.left = left

        wrap = tk.Frame(left, bg=BG)
        wrap.pack(fill=tk.BOTH, expand=True)
        self.canvas = tk.Canvas(wrap, bg=BG, highlightthickness=0, bd=0)
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll = RoundBar(wrap, command=self.canvas.yview, width=SCROLL_W, bg=BG, track="#DEE5EE")
        scroll.pack(side=tk.RIGHT, fill=tk.Y, padx=(2, 6))
        self.form_scroll = scroll
        self.canvas.configure(yscrollcommand=scroll.set)

        self.form = tk.Frame(self.canvas, bg=BG, padx=18, pady=14)
        window = self.canvas.create_window((0, 0), window=self.form, anchor="nw")
        self.form.bind("<Configure>",
                       lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(window, width=e.width))
        self.canvas.bind("<MouseWheel>", self._on_wheel)

        splitter = tk.Canvas(main, bg=PREVIEW_BG, width=18, highlightthickness=0,
                             cursor="sb_h_double_arrow")
        splitter.pack(side=tk.LEFT, fill=tk.Y)
        self.splitter = splitter
        grip = splitter.create_line(0, 0, 0, 0, fill="#8291A4", width=2, capstyle=tk.ROUND)
        splitter.bind("<Configure>", lambda e: splitter.coords(
            grip, e.width // 2, e.height // 2 - 15, e.width // 2, e.height // 2 + 15))
        splitter.bind("<Button-1>", self._split_start)
        splitter.bind("<B1-Motion>", self._split_drag)
        splitter.bind("<Double-Button-1>", self._split_reset)
        main.bind("<Configure>", lambda _e: self._size_form(int(left.cget("width"))))

        right = tk.Frame(main, bg=PREVIEW_BG)
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.preview = PreviewPanel(right, self.collect, self.logo_path)
        self.preview.pack(fill=tk.BOTH, expand=True)

        self._build_form(self.form)
        self._bind_wheel(self.form)
        self.root.bind("<Button-1>", self._form_click, add="+")
        self.root.bind("<MouseWheel>", self._wheel_anywhere, add="+")
        self.root.bind("<FocusOut>", self._on_root_focus_out, add="+")
        self.root.bind("<Map>", self._theme_new_widget, add="+")
        self.root.after(120, self._start_focus)

    def _on_root_focus_out(self, event):
        """整个窗口失焦（切到别的程序）时把展开的下拉收起；焦点在控件间移动不算。"""
        if event.widget is not self.root:
            return
        try:
            still = self.root.focus_get()
        except (tk.TclError, KeyError):
            still = None
        if still is not None:
            return
        RoundCombo.close_all()

    def _split_start(self, event):
        self._drag_origin = event.x_root - self.left.winfo_width()

    def _split_drag(self, event):
        self._size_form(event.x_root - self._drag_origin)

    def _split_reset(self, event):
        self._size_form(FORM_WIDTH)
        self._drag_origin = event.x_root - FORM_WIDTH

    def _size_form(self, width):
        available = self.splitter.master.winfo_width() - self.splitter.winfo_reqwidth() - 420
        width = max(520, min(width, available))
        if width != int(self.left.cget("width")):
            self.left.configure(width=width)

    def _form_click(self, event):
        clicked = event.widget
        for row in self.suspects.rows:
            row.charges._outside_click(event)
        if isinstance(clicked, (tk.Entry, tk.Text, ttk.Entry)):
            return
        # 沿祖先链判断：下拉框里的文字 Label 挂在 Canvas 上，只看 master 会漏
        widget = clicked
        while widget is not None:
            if isinstance(widget, (RoundInput, RoundCombo, SearchCombo, ChargeField)):
                return
            widget = getattr(widget, "master", None)
        self.root.focus_set()

    def _on_wheel(self, event):
        # 窗口未激活时不响应滚轮，避免鼠标悬停时被其它窗口的滚动带走
        if self.root.focus_displayof() is None:
            return "break"
        RoundCombo.close_all()      # 展开的下拉不该跟着页面浮在原处
        self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        return "break"

    def _wheel_anywhere(self, event):
        """点在哪一侧的空白处，滚轮就滚那一侧。"""
        if self.root.focus_displayof() is None:
            return
        # 多行文本的滚轮已由 RoundInput 转发。
        if isinstance(event.widget, tk.Text):
            return
        RoundCombo.close_all()
        try:
            edge = self.splitter.winfo_rootx() + self.splitter.winfo_width() // 2
        except (AttributeError, tk.TclError):
            return
        step = int(-1 * (event.delta / 120))
        if event.x_root < edge:
            self.canvas.yview_scroll(step, "units")
        else:
            self.preview.scroll_by(step)
        return "break"

    def _bind_wheel(self, widget):
        for child in widget.winfo_children():
            if isinstance(child, (tk.Text, tk.Entry)):
                continue
            child.bind("<MouseWheel>", self._on_wheel)
            self._bind_wheel(child)

    # ------------------------------------------------------------ 表单
    def _section(self, index, zh, en):
        # 分组之间只留一条极淡的分隔线，组内靠留白
        if getattr(self, "_section_count", 0):
            tk.Frame(self.form, bg="#E9EEF4", height=1).pack(fill=tk.X, pady=(20, 0))
        self._section_count = getattr(self, "_section_count", 0) + 1
        row = tk.Frame(self.form, bg=BG)
        row.pack(fill=tk.X, pady=(10, 8))
        tk.Label(row, text=index, font=(FONT_EN, 12, "bold"), bg=BG, fg=INK).pack(side=tk.LEFT)
        tk.Label(row, text=zh, font=(FONT_CN, 13, "bold"), bg=BG, fg=INK).pack(side=tk.LEFT, padx=(10, 0))
        tk.Label(row, text=en, font=(FONT_EN, 9), bg=BG, fg=MUTED).pack(side=tk.LEFT, padx=(12, 0))

    def _round_card(self, radius=CARD_RADIUS, padx=16, pady=14):
        """12px 圆角卡片：底图用圆角矩形，内容放在 canvas 上的窗口里。"""
        holder = tk.Frame(self.form, bg=BG)
        holder.pack(fill=tk.X)
        canvas = tk.Canvas(holder, bg=BG, highlightthickness=0, bd=0, height=10)
        canvas.pack(fill=tk.X)
        body = tk.Frame(canvas, bg=CARD, padx=padx, pady=pady)
        win = canvas.create_window(6, 4, window=body, anchor="nw")
        bg_item = canvas.create_image(0, 0, anchor="nw")
        state = {"size": None, "watch": None}

        def redraw(_event=None):
            w = canvas.winfo_width()
            h = body.winfo_reqheight()
            if w < 20 or h < 20:
                return
            palette = self.profile.palette
            if state["size"] != (w, h, palette):
                state["size"] = (w, h, palette)
                state["photo"] = card_photo(w, h + 16, radius, palette=palette)
                canvas.itemconfigure(bg_item, image=state["photo"])
                canvas.configure(height=h + 16)
                canvas.tag_lower(bg_item)
            canvas.itemconfigure(win, width=w - 12)

        body.bind("<Configure>", redraw)
        canvas.bind("<Configure>", redraw)
        canvas._apply_palette = lambda _palette: redraw()

        def watch():
            if not canvas.winfo_exists():
                return
            redraw()
            state["watch"] = canvas.after(200, watch)

        def stop_watching(event):
            if event.widget == canvas and state["watch"] is not None:
                canvas.after_cancel(state["watch"])

        canvas.bind("<Destroy>", stop_watching, add="+")
        state["watch"] = canvas.after(60, watch)
        return body

    def _card(self):
        body = self._round_card()
        body.columnconfigure(0, weight=1, uniform="col")
        body.columnconfigure(1, weight=1, uniform="col")
        return body

    def _holder(self, body, row, col, label, span=1, pad_right=14):
        holder = tk.Frame(body, bg=CARD)
        holder.grid(row=row, column=col, columnspan=span, sticky="ew", padx=(0, pad_right), pady=(0, 18))
        if label:
            options = {"textvariable": label} if isinstance(label, tk.StringVar) else {"text": label}
            tk.Label(holder, **options, font=(UI_FONT, 9), bg=CARD, fg=INK,
                     anchor="w").pack(fill=tk.X, pady=(0, 6))
        return holder

    def _entry(self, body, row, col, label, key, span=1, hint="", pad_right=14):
        holder = self._holder(body, row, col, label, span=span, pad_right=pad_right)
        widget = RoundInput(holder, hint=hint, on_change=self.schedule_preview)
        widget.pack(fill=tk.X)
        self.fields[key] = widget
        return widget

    def _date(self, body, row, col, label, with_time=True, pad_right=14):
        holder = self._holder(body, row, col, "", pad_right=pad_right)
        field = DateField(holder, label, with_time=with_time, on_change=self.schedule_preview)
        field.pack(fill=tk.X)
        return field

    def _text(self, body, row, label, key, lines):
        holder = tk.Frame(body, bg=CARD)
        holder.grid(row=row, column=0, columnspan=2, sticky="ew", pady=(0, 18))
        tk.Label(holder, text=label, font=(UI_FONT, 9), bg=CARD, fg=INK, anchor="w").pack(fill=tk.X, pady=(0, 6))
        widget = RoundInput(holder, kind="text", lines=lines, on_change=self.schedule_preview)
        widget.pack(fill=tk.X)
        self.fields[key] = widget
        return widget

    def _build_form(self, parent):
        # 01 案件信息
        self._section("01", "案件信息", "CASE INFORMATION")
        body = self._card()
        self.case_label = tk.StringVar(value=f"案件编号 {self.profile.prefix}#")
        self._entry(body, 0, 0, self.case_label, "case_no", hint=f"{self.profile.prefix}-2026-0001")
        self._entry(body, 0, 1, "案件类别 Crime Type", "crime_type", hint="Burglary / Residential", pad_right=0)

        self.incident = self._date(body, 1, 0, "事发时间 Occurrence")
        self.report_dt = self._date(body, 1, 1, "报告时间 Report Time", pad_right=0)

        self._entry(body, 2, 0, "事发地点 Location", "location", hint="1240 W 3rd Street, Los Santos")
        self._entry(body, 2, 1, "辖区 / 分区 Area", "area", hint="Rampart Area", pad_right=0)

        # 02 部门与人员
        self._section("02", "所属部门与警员", "DEPARTMENT & OFFICERS")
        body = self._card()

        holder = tk.Frame(body, bg=CARD)
        holder.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 18))
        tk.Label(holder, text="所属部门 Department", font=(UI_FONT, 9), bg=CARD, fg=INK, anchor="w").pack(fill=tk.X, pady=(0, 6))
        self.dept_var = tk.StringVar(value=self.department)
        self.dept_combo = SearchCombo(holder, self.profile.departments, self.dept_var, on_change=self.schedule_preview,
                                      placeholder="搜索所属部门")
        self.dept_combo.pack(fill=tk.X)

        people = tk.Frame(body, bg=CARD)
        people.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(2, 0))
        tk.Label(people, text="涉案警员 Officers", font=(UI_FONT, 9), bg=CARD, fg=INK,
                 anchor="w").pack(fill=tk.X, pady=(0, 6))
        self.officers = PersonEditor(people, self.schedule_preview)
        self.officers.pack(fill=tk.X)
        self.officers.add_row(focus=False)

        # 03 涉案嫌疑人
        self._section("03", "涉案嫌疑人", "SUSPECTS")
        pad = self._round_card()
        self.suspects = SuspectsEditor(pad, self.schedule_preview, self.library)
        self.suspects.pack(fill=tk.X)
        self.suspects.add_row(focus=False)

        # 04 目击者 / 报案人 / 受害人
        self._section("04", "目击者 / 报案人、受害人", "WITNESSES · REPORTING PARTY · VICTIM")
        pad = self._round_card()
        self.parties = PartyEditor(pad, self.schedule_preview)
        self.parties.pack(fill=tk.X)
        self.parties.add_row(focus=False)

        # 05 案情详情
        self._section("05", "案情详情", "INCIDENT DETAIL")
        pad = self._round_card()
        pad.columnconfigure(0, weight=1)
        pad.columnconfigure(1, weight=1)

        self._text(pad, 0, "涉案财物 / 车辆 Property / Vehicle", "property_info", 2)
        self._text(pad, 1, "案情经过 Narrative", "narrative", 6)
        self._text(pad, 2, "处置 / 后续建议 Disposition", "disposition", 3)

        # 06 水印（可选）
        self._section("06", "水印", "WATERMARK")
        body = self._card()
        self._entry(body, 0, 0, "水印文字 Watermark Text", "watermark",
                    hint="留空则不加，例如：内部资料")
        self.badge_wm_var = tk.BooleanVar(value=rx.BADGE_WATERMARK)
        holder = self._holder(body, 0, 1, "图片水印 Image Watermark", pad_right=0)
        self.badge_wm = CheckField(
            holder, text="添加徽章底图水印", sub="· 20% 不透明度",
            variable=self.badge_wm_var, on_change=self.schedule_preview)
        self.badge_wm.pack(fill=tk.X)
        tk.Label(body, text="文字水印斜向平铺 15%；图片水印为居中徽章 20%。两项同步作用于预览与导出。",
                 font=(UI_FONT, 9), bg=CARD, fg=MUTED, anchor="w", justify="left",
                 wraplength=600).grid(row=1, column=0, columnspan=2, sticky="ew")

        today = date.today()
        now = datetime.now()
        self.report_dt.set(today, now.strftime("%H:%M"))
        self.incident.set(today, now.strftime("%H:%M"))

    def _build_footer(self):
        footer = tk.Frame(self.root, bg=CARD)
        footer.pack(fill=tk.X, side=tk.BOTTOM)
        tk.Frame(footer, bg=BORDER, height=1).pack(fill=tk.X, side=tk.TOP)

        inner = tk.Frame(footer, bg=CARD, padx=20, pady=10)
        inner.pack(fill=tk.X)

        left = tk.Frame(inner, bg=CARD)
        left.pack(side=tk.LEFT)
        tk.Label(left, text="导出格式", font=(UI_FONT, 10), bg=CARD, fg=MUTED).pack(side=tk.LEFT, padx=(0, 10))

        self.fmt_var = tk.StringVar(value="PDF")
        self.fmt_buttons = []
        for fmt in ("PDF", "PNG", "TXT", "DOCX"):
            btn = tk.Radiobutton(
                left, text=fmt, value=fmt, variable=self.fmt_var, indicatoron=0,
                font=(UI_FONT, 10, "bold"), bd=0, relief=tk.FLAT, highlightthickness=1,
                cursor="hand2", padx=12, pady=5, command=self._sync_format_styles,
            )
            btn.pack(side=tk.LEFT, padx=(0, 6))
            self.fmt_buttons.append((btn, fmt))
            btn.bind("<Enter>", lambda _e, f=fmt: self._hover_fmt(f, True))
            btn.bind("<Leave>", lambda _e, f=fmt: self._hover_fmt(f, False))

        right = tk.Frame(inner, bg=CARD)
        right.pack(side=tk.RIGHT)

        self.export_btn = tk.Button(
            right, text="导出报告", font=(UI_FONT, 11, "bold"), fg="#FFFFFF",
            activeforeground="#FFFFFF", relief=tk.FLAT, bd=0,
            padx=22, pady=7, cursor="hand2", command=self.export_report, width=8,
            disabledforeground="#FFFFFF",
        )
        self.export_btn.pack(side=tk.RIGHT)
        self.export_btn.bind("<Enter>", lambda _e: self.export_btn.configure(bg=self.profile.palette.interaction)
                             if str(self.export_btn["state"]) == "normal" else None)
        self.export_btn.bind("<Leave>", lambda _e: self.export_btn.configure(bg=self.profile.palette.primary)
                             if str(self.export_btn["state"]) == "normal" else None)

        for text, cmd in (("清空", self.clear_form), ("示例", self.fill_sample)):
            btn = tk.Button(
                right, text=text, font=(UI_FONT, 10), bg=CARD, fg=TEXT, activebackground=BG,
                relief=tk.FLAT, bd=0, highlightthickness=1, highlightbackground=BORDER,
                padx=14, pady=5, cursor="hand2", command=cmd,
            )
            btn.pack(side=tk.RIGHT, padx=(0, 10))

        self.status_var = tk.StringVar(value="左侧填写，右侧实时预览；Ctrl+S 可直接导出。")
        tk.Label(footer, textvariable=self.status_var, font=(UI_FONT, 9), bg=CARD, fg=MUTED,
                 anchor="w", padx=20).pack(fill=tk.X, pady=(0, 6))

    # ------------------------------------------------------------ 样式联动
    def _theme_new_widget(self, event):
        if not hasattr(event.widget, "_surface_colors"):
            apply_surface_palette(event.widget, self.profile.palette)

    def _sync_palette(self):
        palette = self.profile.palette
        self.root.configure(bg=palette.workspace)
        self.preview._hint.configure(bg=palette.preview)
        self.header_rule.configure(bg=palette.primary)
        self.header_accent.configure(bg=palette.accent)
        self.export_btn.configure(bg=palette.interaction if self.export_btn["state"] == tk.DISABLED
                                  else palette.primary, activebackground=palette.interaction)
        style = ttk.Style(self.root)
        style.configure("Update.TButton", focuscolor=palette.primary, background=palette.surface,
                        bordercolor=palette.outline, lightcolor=palette.outline, darkcolor=palette.outline)
        style.map("Update.TButton", bordercolor=[("focus", "!disabled", palette.primary)],
                  background=[("disabled", palette.workspace), ("pressed", palette.preview), ("active", palette.workspace)])

        def refresh_children(parent):
            for widget in parent.winfo_children():
                if isinstance(widget, (tk.Toplevel, InstitutionEntry)):
                    continue
                apply_surface_palette(widget, palette)
                apply_palette = getattr(widget, "_apply_palette", None)
                if apply_palette is not None:
                    apply_palette(palette)
                refresh_children(widget)

        refresh_children(self.root)
        self._sync_format_styles()
        original = palette is profiles.POLICE_PALETTE
        header_bg = CARD if original else palette.primary
        for frame in self.header_frames:
            frame.configure(bg=header_bg)
        self.badge.configure(bg=palette.surface if self.logo_image else header_bg)
        self.title_cn.configure(bg=header_bg, fg=INK if original else CARD)
        self.version_label.configure(bg=header_bg, fg=palette.primary if original else palette.accent)
        for label in self.header_details:
            label.configure(bg=header_bg, fg=MUTED if original else palette.selection)

    def _hover_fmt(self, fmt, on):
        if self.fmt_var.get() == fmt:
            return
        for btn, value in self.fmt_buttons:
            if value == fmt:
                btn.configure(bg=self.profile.palette.tint if on else self.profile.palette.surface)

    def _sync_format_styles(self):
        palette = self.profile.palette
        for btn, value in self.fmt_buttons:
            if value == self.fmt_var.get():
                btn.configure(bg=palette.primary, fg="#FFFFFF", selectcolor=palette.primary,
                              activebackground=palette.primary, activeforeground="#FFFFFF",
                              highlightbackground=palette.primary, highlightcolor=palette.primary)
            else:
                btn.configure(bg=palette.surface, fg=MUTED, selectcolor=palette.surface, activebackground=palette.tint,
                              activeforeground=TEXT, highlightbackground=palette.outline, highlightcolor=palette.primary)

    # ------------------------------------------------------------ 数据
    def _start_focus(self):
        """打开时回到表单顶部，并把光标放到案件编号。"""
        self.canvas.yview_moveto(0)
        widget = self.fields.get("case_no")
        if widget is not None:
            widget.focus()

    def schedule_preview(self):
        if hasattr(self, "preview"):
            self.preview.schedule()

    def collect(self) -> dict:
        data = {key: widget.get() for key, widget in self.fields.items()}
        if hasattr(self, "incident"):
            data["incident_dt"] = self.incident.get()
            data["report_dt"] = self.report_dt.get()
        data["institution"] = self.profile
        data["department"] = self.dept_var.get().strip() if hasattr(self, "dept_var") else self.department
        data["suspects"] = self.suspects.data() if hasattr(self, "suspects") else []
        data["badge_watermark"] = (bool(self.badge_wm_var.get())
                                   if hasattr(self, "badge_wm_var") else rx.BADGE_WATERMARK)

        officers = self.officers.data() if hasattr(self, "officers") else []
        data["officers"] = officers

        officer_names, officer_serials = [], []
        for officer in officers:
            name, serial = officer["name"], officer["serial"]
            if not name and not serial:
                continue
            name = name or rx.EMPTY
            sex = rx.sex_short(officer["sex"])
            officer_names.append(f"{name}（{sex}）" if sex else name)
            officer_serials.append(serial or rx.EMPTY)
        data["officer_name"] = "；".join(officer_names)
        data["officer_serial"] = "；".join(officer_serials)
        data["officer_signer"] = next((officer["name"] for officer in officers if officer["name"]), "")

        parties = self.parties.data() if hasattr(self, "parties") else []
        data["parties"] = parties
        vics, wits = [], []
        for party in parties:
            role = party.get("role", "")
            role_zh = role.split(" ")[0] if role else ""
            sex = rx.sex_short(party.get("sex"))
            if role_zh == "目击者":
                wits.append(f"{party['name']}（{sex}）" if sex else party["name"])
            else:
                tags = "·".join(x for x in (role_zh, sex) if x)
                vics.append(f"{party['name']}（{tags}）" if tags else party["name"])
        data["victim"] = "；".join(vics)
        data["witness"] = "；".join(wits)
        data["generated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        return data

    def clear_form(self):
        for widget in self.fields.values():
            widget.clear()
        if hasattr(self, "badge_wm_var"):
            self.badge_wm_var.set(False)
        self.dept_var.set(self.department)
        now = datetime.now()
        self.report_dt.set(date.today(), now.strftime("%H:%M"))
        self.incident.clear()
        if hasattr(self, "suspects"):
            self.suspects.clear()
        if hasattr(self, "officers"):
            self.officers.clear()
        if hasattr(self, "parties"):
            self.parties.clear()
        self.status_var.set("表单已清空。")
        self.schedule_preview()

    def fill_sample(self):
        sample = {
            "case_no": f"{self.profile.prefix}-2026-0001",
            "crime_type": "Burglary / Residential",
            "location": "1240 W 3rd Street, Los Santos, San Andreas",
            "area": "Rampart Area",
            "officer_name": "M. Alvarez",
            "officer_serial": "41267",
            "victim": "J. Coleman (resident)",
            "witness": "L. Park",
            "property_info": "1 x silver laptop (approx. $1,200); rear door glass broken; "
                             "2008 Honda Civic, plate 8KJP219, parked in driveway.",
            "narrative": "At approximately 2240 hours, officers responded to a reported "
                         "residential burglary. The reporting party stated that she returned home "
                         "to find the rear sliding door shattered and several items missing. "
                         "A canvass of the immediate area was conducted; no suspects were located. "
                         f"Physical evidence was collected and booked under {self.profile.prefix}-2026-0001.",
            "disposition": "Report taken. Detectives notified. Follow-up canvass scheduled; "
                           "security footage requested from the neighbor at 1236 W 3rd Street.",
        }
        for key, value in sample.items():
            if key in self.fields:
                self.fields[key].set(value)
        self.officers.fill([
            {"name": "M. Alvarez", "serial": "41267", "sex": "男 male"},
            {"name": "D. Reyes", "serial": "41822", "sex": "女 female"},
        ])
        self.parties.fill([
            {"role": "报案人 Reporting Party", "name": "J. Coleman (resident)", "sex": "女 female"},
            {"role": "受害人 Victim", "name": "J. Coleman (resident)", "sex": "女 female"},
            {"role": "目击者 Witness", "name": "L. Park", "sex": "男 male"},
        ])
        self.dept_var.set(self.profile.departments[2] if self.profile == profiles.DEFAULT else self.department)
        now = datetime.now()
        self.incident.set(date(2026, 12, 10), "22:40")
        self.report_dt.set(date.today(), now.strftime("%H:%M"))
        self.suspects.fill([
            {"name": "Marcus Reed", "sex": "男 male", "dob": "03/14/1998",
             "charges": "入室盗窃罪 · 刑法典 (2)04；拒捕罪 · 刑法典 (4)09"},
            {"name": "Unknown male, 20s", "sex": "男 male", "dob": "",
             "charges": "收受赃物罪 · 刑法典 (2)11"},
        ])
        self.status_var.set("已填入示例数据，右侧可实时查看版式效果。")
        self.schedule_preview()

    # ------------------------------------------------------------ 导出
    SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def _set_busy(self, busy):
        """导出期间锁住按钮宽度，文字换成转圈，旁边的按钮不动。"""
        job = getattr(self, "_spin_job", None)
        if job:
            try:
                self.export_btn.after_cancel(job)
            except tk.TclError:
                pass
            self._spin_job = None
        if not busy:
            self.export_btn.configure(state=tk.NORMAL, text="导出报告", bg=self.profile.palette.primary)
            return

        self.export_btn.configure(state=tk.DISABLED, bg=self.profile.palette.interaction)
        self._spin = 0

        def tick():
            self._spin = (self._spin + 1) % len(self.SPINNER)
            try:
                self.export_btn.configure(text=f"导出中 {self.SPINNER[self._spin]}")
                self._spin_job = self.export_btn.after(90, tick)
            except tk.TclError:
                self._spin_job = None

        tick()

    def export_report(self):
        fmt = self.fmt_var.get().upper()
        data = self.collect()

        if not data.get("case_no"):
            self.fields["case_no"].focus()
            if not messagebox.askyesno("缺少案件编号", f"尚未填写案件编号（{self.profile.prefix}#）。\n仍要继续导出吗？"):
                return
        if fmt not in rx.EXPORTERS:
            messagebox.showerror("导出失败", f"不支持的格式：{fmt}")
            return

        ext = rx.EXPORTERS[fmt][0]
        path = filedialog.asksaveasfilename(
            title=f"导出 {fmt} 格式报告",
            initialdir=self.last_dir,
            initialfile=rx.default_filename(data, fmt),
            defaultextension=ext,
            filetypes=[(f"{fmt} 文件", f"*{ext}"), ("所有文件", "*.*")],
        )
        if not path:
            return
        if not os.path.splitext(path)[1]:
            path += ext
        self.last_dir = os.path.dirname(path) or self.last_dir

        self._set_busy(True)
        self.status_var.set(f"正在导出 {fmt} …")
        self.root.update_idletasks()
        try:
            rx.export_report(fmt, path, data, self.logo_path)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._set_busy(False)
            messagebox.showerror("导出失败", f"{exc}")
            self.status_var.set("导出失败，请检查文件是否被占用。")
            return
        self._set_busy(False)

        size_kb = max(1, os.path.getsize(path) // 1024)
        self.status_var.set(f"已导出 {fmt}：{path}（{size_kb} KB）")
        if messagebox.askyesno("导出完成", f"{fmt} 报告已保存：\n{path}\n\n是否立即打开？"):
            try:
                os.startfile(path)
            except Exception:
                pass


def _smoke_test(app):
    root = app.root
    passed = False
    log_path = os.environ.get("LAPD_SMOKE_LOG")
    notes = []

    def log(msg):
        notes.append(msg)
        if log_path:
            try:
                Path(log_path).write_text("\n".join(notes) + "\n", encoding="utf-8")
            except OSError:
                pass

    def on_callback_exception(exc_type, exc_value, exc_tb):
        log("CALLBACK EXCEPTION:\n" + "".join(traceback.format_exception(exc_type, exc_value, exc_tb)))
        root.quit()

    def verify_form(attempt=0):
        nonlocal passed
        root.update_idletasks()
        case = app.fields.get("case_no")
        if case is None:
            if attempt < 30:
                root.after(100, verify_form, attempt + 1)
                return
            log("FAIL: app.fields['case_no'] missing")
            root.quit()
            return
        case.set("DR-2026-0001")
        checks = {
            "case_viewable": bool(case.widget.winfo_viewable()),
            "case_value": app.collect()["case_no"] == "DR-2026-0001",
            "preview_viewable": bool(app.preview.winfo_viewable()),
            "update_viewable": bool(app.update_button.winfo_viewable()),
            "update_enabled": bool(app.update_button.instate(["!disabled"])),
            "update_command": bool(app.update_button.cget("command")),
        }
        if not all(checks.values()) and attempt < 30:
            root.after(100, verify_form, attempt + 1)
            return
        passed = all(checks.values())
        log(f"VERIFY attempt={attempt} checks={checks}")
        root.quit()

    def confirm_entry():
        for child in root.winfo_children():
            if isinstance(child, InstitutionEntry) and child.enter_button.winfo_viewable():
                child.enter_button.invoke()
                root.after(100, verify_form)
                return
        root.after(100, confirm_entry)

    root.report_callback_exception = on_callback_exception
    root.after(25000, lambda: (log("FAIL: smoke test timed out"), root.quit()))
    root.after_idle(confirm_entry)
    root.mainloop()
    root.destroy()
    return 0 if passed else 1


def main():
    root = tk.Tk()
    root.withdraw()
    try:
        root.tk.call("tk", "scaling", 1.2)
    except tk.TclError:
        pass
    resolve_fonts(root)
    smoke_test = "--smoke-test" in sys.argv
    try:
        app = ReportApp(root, animate_startup=True, check_updates_on_startup=not smoke_test,
                        post_update_notes=_startup_notes(sys.argv[1:]))
    except (OSError, ValueError) as error:
        messagebox.showerror("无法打开报告填写器", str(error), parent=root)
        root.destroy()
        raise SystemExit(1) from error
    root.deiconify()
    try:
        if smoke_test:
            raise SystemExit(_smoke_test(app))
        root.mainloop()
    finally:
        app.catalog.close()


if __name__ == "__main__":
    main()






























