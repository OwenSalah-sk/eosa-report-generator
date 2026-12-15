import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageOps, ImageTk

import institution as profiles


def center_over(window, owner):
    """在显示前，用窗口管理器坐标将弹窗居中到父窗口。"""
    window.update_idletasks()
    x = owner.winfo_x() + (owner.winfo_width() - window.winfo_reqwidth()) // 2
    y = owner.winfo_y() + (owner.winfo_height() - window.winfo_reqheight()) // 2
    window.geometry(f"+{x}+{y}")


def logo_path(profile, catalog):
    if profile.logo == "builtin":
        path = profiles.BUNDLED_ASSETS / "lspd-brand.png"
    elif profile.logo:
        path = catalog.asset(profile.logo)
    else:
        return ""
    if path is None:
        return ""
    try:
        with Image.open(path) as image:
            image.load()
    except (OSError, ValueError, Image.DecompressionBombError):
        return ""
    return str(path)


class InstitutionEntry(ttk.Frame):
    def __init__(self, parent, current, department, enter, cancel=None, *, combo_class, catalog):
        super().__init__(parent, style="Institution.Card.TFrame", padding=1)
        self.enter = enter
        self.catalog = catalog
        self.photo = None
        self.profiles = catalog.load()
        ttk.Frame(self, style="Institution.Navy.TFrame", height=3).pack(fill="x")
        ttk.Frame(self, style="Institution.Gold.TFrame", height=1).pack(fill="x")
        body = ttk.Frame(self, style="Institution.Card.TFrame", padding=(30, 25), borderwidth=0)
        body.pack(fill="both", expand=True)

        badge_tile = ttk.Frame(body, style="Institution.Badge.TFrame", width=88, height=88)
        badge_tile.pack(pady=(0, 12))
        badge_tile.pack_propagate(False)
        self.badge = ttk.Label(badge_tile, style="Institution.Badge.TLabel", anchor="center")
        self.badge.pack(fill="both", expand=True)
        ttk.Label(body, text="选择机构与部门", style="Institution.Title.TLabel").pack()
        self.english = ttk.Label(body, style="Institution.Subtitle.TLabel", wraplength=390, justify="center")
        self.english.pack(pady=(6, 24))

        ttk.Label(body, text="机构 / Institution", style="Institution.TLabel").pack(anchor="w")
        self.agency = combo_class(body, (), tk.StringVar(master=self), on_change=self.refresh, width=330)
        self.agency.pack(fill="x", pady=(5, 14))
        ttk.Label(body, text="默认显示部门 / Default Department", style="Institution.TLabel").pack(anchor="w")
        self.department = combo_class(body, (), tk.StringVar(master=self), width=330)
        self.department.pack(fill="x", pady=(5, 14))
        if cancel:
            ttk.Button(body, text="取消", style="Institution.Update.TButton", cursor="hand2",
                       command=cancel).pack(anchor="e")
        self.enter_button = ttk.Button(body, text="进入报告填写器 →", command=self.submit,
                                       style="Institution.Enter.TButton", cursor="hand2")
        self.enter_button.pack(fill="x", pady=(16, 0))
        self.select(self.profiles.get(current.short), department)

    def selected(self):
        return self.profiles[self.agency.get().partition("  ·  ")[0]]

    def select(self, profile, department):
        if profile is None:
            profile = next(iter(self.profiles.values()))
        self.agency.values = [f"{item.short}  ·  {item.name_cn}" for item in self.profiles.values()]
        self.agency.set(f"{profile.short}  ·  {profile.name_cn}")
        self.refresh(department)

    def refresh(self, department=None):
        profile = self.selected()
        self._apply_palette(profile.palette)
        self.department.values = list(profile.departments)
        self.department.set(department if department in profile.departments else profile.departments[0])
        self.english.configure(text=profile.name_en.upper())
        path = logo_path(profile, self.catalog)
        photo = None
        if path:
            try:
                with Image.open(path) as image:
                    badge = ImageOps.contain(image.convert("RGBA"), (68, 68), Image.LANCZOS)
                    photo = ImageTk.PhotoImage(badge, master=self)
            except (OSError, ValueError, Image.DecompressionBombError):
                pass
        self.badge.configure(image=photo or "", text=profile.short)
        self.photo = photo

    def _apply_palette(self, palette):
        self.winfo_toplevel().configure(bg=palette.workspace)
        style = ttk.Style(self)
        style.configure("Institution.Navy.TFrame", background=palette.primary)
        style.configure("Institution.Gold.TFrame", background=palette.accent)
        style.configure("Institution.Title.TLabel", foreground=palette.primary)
        style.configure("Institution.Badge.TLabel", background=palette.workspace, foreground=palette.primary)
        style.configure("Institution.Badge.TFrame", background=palette.workspace)
        style.configure("Institution.Card.TFrame", background=palette.surface, bordercolor=palette.outline,
                        lightcolor=palette.outline, darkcolor=palette.outline)
        for name in ("Institution.TLabel", "Institution.Title.TLabel", "Institution.Subtitle.TLabel"):
            style.configure(name, background=palette.surface)
        style.configure("Institution.Enter.TButton", background=palette.primary)
        style.map("Institution.Enter.TButton", background=[("pressed", palette.primary),
                                                          ("active", palette.interaction)])
        style.configure("Institution.Update.TButton", background=palette.surface, focuscolor=palette.primary,
                        lightcolor=palette.outline, darkcolor=palette.outline, bordercolor=palette.outline)
        style.map("Institution.Update.TButton", background=[("pressed", palette.selection),
                                                           ("active", palette.workspace)],
                  bordercolor=[("focus", palette.primary)])
        for combo in (self.agency, self.department):
            combo._apply_palette(palette)

    def submit(self):
        self.enter(self.selected(), self.department.get())
