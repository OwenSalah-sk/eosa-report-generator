"""Event-driven spring controls for the desktop report editor."""
import ctypes
import math
import os
import sys
import tkinter as tk
from functools import lru_cache
from time import monotonic
from tkinter import font

from PIL import Image, ImageDraw, ImageTk

from institution import POLICE_PALETTE

FOLLOW = (900, 50)
SETTLE = (280, 22)
LEAD = (620, 36)
TRAIL = (190, 19)
POP = (520, 16)
SOFT = (260, 24)


def prefers_reduced_motion():
    override = os.getenv("EOSA_REDUCED_MOTION")
    if override is not None:
        return override.lower() in ("1", "true", "yes", "on")
    if sys.platform == "win32":
        enabled = ctypes.c_int()
        if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):
            return not enabled.value
    return False


class Spring:
    def __init__(self, value=0., preset=SOFT):
        self.value = self.target = value
        self.velocity = 0.
        self.preset = preset

    def snap(self):
        self.value = self.target
        self.velocity = 0.

    def step(self, dt):
        k, damping = self.preset
        dt = min(dt, .1)
        count = max(1, math.ceil(dt * 120))
        h = dt / count
        for _ in range(count):
            self.velocity += (k * (self.target - self.value) - damping * self.velocity) * h
            self.value += self.velocity * h
        if max(abs(self.target - self.value), abs(self.velocity)) < .001:
            self.snap()
            return False
        return True


def mix(a, b, t):
    t = max(0., min(1., t))
    result = []
    for i in (1, 3, 5):
        x, y = int(a[i:i+2], 16), int(b[i:i+2], 16)
        result.append(round(x + (y - x) * t))
    return "#%02X%02X%02X" % tuple(result)


@lru_cache(maxsize=256)
def _plate(width, height, radius, fill, edge, thickness, surface):
    image = Image.new("RGB", (width * 3, height * 3), surface)
    ImageDraw.Draw(image).rounded_rectangle((0, 0, width * 3 - 1, height * 3 - 1),
                                           radius * 3, fill, edge, width=thickness * 3)
    return image.resize((width, height), Image.Resampling.LANCZOS)


class _Control(tk.Canvas):
    def __init__(self, parent, width, height, palette):
        self.palette = palette or getattr(parent._root(), "institution_palette", POLICE_PALETTE)
        self.reduced = prefers_reduced_motion()
        self.springs = []
        self.job = self.reset_job = None
        self.focused = False
        self.mode = "idle"
        self.photos = []
        super().__init__(parent, width=width, height=height, bd=0, highlightthickness=0,
                         bg=self.palette.surface, cursor="hand2", takefocus=True)
        self.bind("<Configure>", lambda e: self.draw())
        self.bind("<FocusIn>", lambda e: self._focus(True))
        self.bind("<FocusOut>", lambda e: self._focus(False))
        self.bind("<Destroy>", self._cleanup)

    def _focus(self, on):
        self.focused = on
        self.draw()

    def _cleanup(self, event):
        for job in (self.job, self.reset_job):
            if job:
                self.after_cancel(job)
        self.job = self.reset_job = None

    def animate(self):
        if self.reduced:
            for spring in self.springs:
                spring.snap()
            self.draw()
        elif not self.job:
            self.last = monotonic()
            self._tick()

    def _tick(self):
        now = monotonic()
        moving = False
        for spring in self.springs:
            moving |= spring.step(now - self.last)
        self.last = now
        self.draw()
        self.job = self.after(16, self._tick) if moving or self.mode == "loading" else None

    def plate(self, x, y, w, h, r, fill, border=None, stroke=1, surface=None):
        photo = ImageTk.PhotoImage(_plate(max(1, round(w)), max(1, round(h)), r, fill,
                                         border or fill, stroke, surface or super().cget("bg")), master=self)
        self.photos.append(photo)
        self.create_image(round(x), round(y), image=photo, anchor="nw")

    def draw(self):
        w, h = self.winfo_width(), self.winfo_height()
        if min(w, h) > 4:
            self.delete("all")
            self.photos.clear()
            self.paint(w, h)


class MotionButton(_Control):
    def __init__(self, parent, text="", command=None, *, width=112, height=36, radius=8,
                 variant="secondary", magnetic=False, palette=None, dark=False, image=None,
                 prefix="", font_spec=("Microsoft YaHei UI", 10), feedback=False, reveal=False):
        super().__init__(parent, width, height, palette)
        self.text, self.command, self.image = text, command, image
        self.variant, self.magnetic, self.radius = variant, magnetic, radius
        self.prefix, self.feedback = prefix, feedback
        self.status_text = ""
        self.armed = False
        self.enabled = True
        self.label_font = font.Font(root=self, font=font_spec)
        self.hover, self.press = Spring(), Spring(1, SETTLE)
        self.dx, self.dy = Spring(0, FOLLOW), Spring(0, FOLLOW)
        self.icon, self.visible = Spring(0, POP), Spring(0 if reveal else 1)
        self.springs = [self.hover, self.press, self.dx, self.dy, self.icon, self.visible]
        self.set_palette(self.palette, dark)
        self.bind("<Enter>", lambda e: self._hover(True))
        self.bind("<Leave>", lambda e: self._hover(False))
        self.bind("<ButtonPress-1>", self._down)
        self.bind("<ButtonRelease-1>", self._up)
        self.bind("<Motion>", self._move)
        for key in ("space", "Return"):
            self.bind("<" + key + ">", self._key)
        if reveal:
            parent.bind("<Enter>", lambda e: self._reveal(1), add="+")
            parent.bind("<Leave>", lambda e: self._reveal(0), add="+")

    def _reveal(self, value):
        self.visible.target = value
        self.animate()

    def set_palette(self, palette, dark=False):
        self.palette, self.dark = palette, dark
        base = palette.primary if dark else palette.surface
        super().configure(bg=base)
        self.bg, self.fg = {
            "primary": (palette.primary, "#FFFFFF"),
            "secondary": (mix(base, "#FFFFFF", .09), "#FFFFFF") if dark else (base, palette.primary),
            "ghost": (base, palette.primary),
            "tinted": (palette.tint, palette.primary),
        }[self.variant]
        self.draw()

    def _apply_palette(self, palette):
        self.set_palette(palette, self.dark)

    def cget(self, key):
        values = {"text": self.text, "command": self.command, "state": "normal" if self.enabled else "disabled",
                  "background": self.bg, "bg": self.bg, "fg": self.fg, "foreground": self.fg}
        return values[key] if key in values else super().cget(key)

    __getitem__ = cget

    def instate(self, statespec):
        active = {"normal" if self.enabled else "disabled"}
        if self.focused:
            active.add("focus")
        return all((s.lstrip("!") in active) != s.startswith("!") for s in statespec)

    def configure(self, **kw):
        if "state" in kw:
            self.enabled = kw.pop("state") != tk.DISABLED
            kw["takefocus"] = self.enabled
            if not self.enabled:
                self._hover(False)
        for key in ("text", "command", "image", "background", "foreground", "bg", "fg"):
            if key in kw:
                setattr(self, {"background": "bg", "foreground": "fg"}.get(key, key), kw.pop(key))
        if kw:
            super().configure(**kw)
        self.draw()

    config = configure

    def set_mode(self, mode, text=""):
        if self.reset_job:
            self.after_cancel(self.reset_job)
            self.reset_job = None
        self.mode, self.status_text = mode, text
        self.icon.preset = SOFT if mode == "idle" else POP
        self.icon.target = int(mode in ("success", "notice"))
        if mode == "success":
            self.reset_job = self.after(1400, self.set_mode, "idle")
        self.animate()
        self.draw()

    def invoke(self):
        if self.enabled and self.command:
            if self.feedback:
                self.set_mode("success")
            return self.command()

    def _key(self, event):
        if self.enabled:
            self.press.value = .97
            self.animate()
            self.invoke()
        return "break"

    def _hover(self, inside):
        self.hover.target = int(inside and self.enabled)
        if not inside:
            self.dx.target = self.dy.target = 0
            self.press.target = 1
        self.animate()

    def _move(self, e):
        if self.magnetic and self.enabled:
            self.dx.target = max(-2, min(2, 4 * e.x / self.winfo_width() - 2))
            self.dy.target = max(-2, min(2, 4 * e.y / self.winfo_height() - 2))
            self.animate()

    def _down(self, event):
        if self.enabled:
            self.armed = True
            self.focus_set()
            self.press.target = .97
            self.animate()

    def _up(self, e):
        if not self.armed:
            return
        self.armed = False
        self.press.target = 1
        self.animate()
        if 0 <= e.x < self.winfo_width() and 0 <= e.y < self.winfo_height():
            self.invoke()

    def paint(self, w, h):
        p = self.palette
        primary = self.variant == "primary"
        base = p.primary if self.dark else p.surface
        hover = p.interaction if primary else mix(self.bg, self.fg, .12 if self.dark else .08)
        fill = mix(self.bg, hover, self.hover.value)
        edge = mix(base, "#FFFFFF", .38) if self.dark else p.outline
        edge = mix(edge, self.fg, .45 * self.hover.value) if self.variant == "secondary" else fill
        fg = self.fg if self.enabled or self.mode == "loading" else mix(self.fg, fill, .4)
        fg = mix(fill, fg, 1 if self.focused else self.visible.value)
        x, y = w / 2 + self.dx.value, h / 2 + self.dy.value
        pad = 3 if self.magnetic else 1
        bw = (w - pad * 2) * self.press.value
        bh = (h - pad * 2) * self.press.value
        if self.focused:
            edge = "#FFFFFF" if self.dark else p.primary
            if primary:
                self.plate(0, 0, w, h, self.radius + 2, base, edge, 2)
                bw, bh = (w - 8) * self.press.value, (h - 8) * self.press.value
                edge = fill
        if fill != base or edge != base:
            self.plate(x - bw / 2, y - bh / 2, bw, bh, self.radius, fill, edge, 2 if self.focused else 1)
        if self.image:
            self.create_image(x, y, image=self.image)
            return
        label = self.status_text or self.prefix + self.text
        loading = self.mode == "loading"
        icon = 1 if loading else max(0, self.icon.value)
        offset = 11 * min(icon, 1)
        length = self.label_font.measure(label)
        if icon > .03:
            cx = x - length / 2 - 5
            r = 7 * icon
            if loading:
                self.create_arc(cx-r, y-r, cx+r, y+r, start=45 if self.reduced else monotonic()*-300 % 360,
                                extent=260, style="arc", outline=fg, width=2)
            else:
                color = "#22C55E" if self.mode != "notice" else fg
                self.create_oval(cx-r, y-r, cx+r, y+r, fill=color, outline="")
                if self.mode == "success":
                    self.create_line(cx-r*.55, y, cx-r*.12, y+r*.4, cx+r*.55, y-r*.4, fill="white", width=2)
        self.create_text(x + offset, y, font=self.label_font, text=label, fill=fg)


class SegmentedSwitch(_Control):
    def __init__(self, parent, values, variable, command=None, palette=None):
        super().__init__(parent, 66 * len(values) + 6, 36, palette)
        self.values, self.variable, self.command = tuple(values), variable, command
        self.index = self.values.index(variable.get())
        self.left, self.right = Spring(self.index), Spring(self.index + 1)
        self.colors = [Spring(int(i == self.index)) for i in range(len(values))]
        self.springs = [self.left, self.right, *self.colors]
        self.trace = variable.trace_add("write", self._changed)
        self.bind("<Button-1>", self._click)
        for key, delta in (("Left", -1), ("Right", 1), ("space", 1), ("Return", 1)):
            self.bind("<" + key + ">", lambda e, d=delta: self.select(self.index + d))

    def _cleanup(self, event):
        self.variable.trace_remove("write", self.trace)
        super()._cleanup(event)

    def _apply_palette(self, palette):
        self.palette = palette
        self.configure(bg=palette.surface)
        self.draw()

    def select(self, index):
        self.variable.set(self.values[index % len(self.values)])
        return "break"

    def _click(self, event):
        self.focus_set()
        n = len(self.values)
        self.select(max(0, min(n-1, int((event.x-3)*n/(self.winfo_width()-6)))))

    def _changed(self, *_):
        value = self.variable.get()
        if value not in self.values or self.index == self.values.index(value):
            return
        index = self.values.index(value)
        self.left.preset, self.right.preset = (TRAIL, LEAD) if index > self.index else (LEAD, TRAIL)
        self.index = self.left.target = index
        self.right.target = index + 1
        for i, color in enumerate(self.colors):
            color.target = int(i == index)
        self.animate()
        if self.command:
            self.command(value)

    def paint(self, w, h):
        p = self.palette
        step = (w-6)/len(self.values)
        self.plate(0, 0, w, h, 10, "#EEEEEA", p.primary if self.focused else p.outline,
                   2 if self.focused else 1)
        left = max(0, min(self.left.value, len(self.values)-1))
        right = min(len(self.values), max(left+.6, self.right.value))
        self.plate(3+step*left, 3, step*(right-left), h-6, 7, p.primary, surface="#EEEEEA")
        for i, value in enumerate(self.values):
            self.create_text(3+(i+.5)*step, h/2, text=value, font=("Arial", 10, "bold"),
                             fill=mix("#454548", "#FFFFFF", self.colors[i].value))
