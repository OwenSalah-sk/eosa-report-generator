import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageTk

import institution as profiles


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
    def __init__(self, parent, current, department, enter, cancel=None, *, catalog):
        super().__init__(parent, padding=28)
        self.enter = enter
        self.catalog = catalog
        self.photo = None
        self.profiles = catalog.load()
        self.badge = ttk.Label(self, anchor="center", font=("Arial", 22, "bold"))
        self.badge.pack(pady=(0, 12))
        ttk.Label(self, text="选择机构与部门", font=("TkDefaultFont", 18, "bold")).pack()
        self.english = ttk.Label(self, wraplength=460, justify="center")
        self.english.pack(pady=(6, 16))
        ttk.Label(self, text="机构 / Institution").pack(anchor="w")
        self.agency = ttk.Combobox(self, state="readonly", width=48)
        self.agency.pack(fill="x", pady=(4, 10))
        self.agency.bind("<<ComboboxSelected>>", lambda event: self.refresh())
        ttk.Label(self, text="所属部门 / Department").pack(anchor="w")
        self.department = ttk.Combobox(self, state="readonly")
        self.department.pack(fill="x", pady=(4, 16))
        actions = ttk.Frame(self)
        actions.pack(fill="x")
        if cancel:
            ttk.Button(actions, text="取消", command=cancel).pack(side="right")
        self.enter_button = ttk.Button(self, text="进入报告填写器 →", command=self.submit, style="Enter.TButton")
        self.enter_button.pack(fill="x", pady=(18, 0))
        self.select(self.profiles.get(current.short), department)

    def selected(self):
        return list(self.profiles.values())[self.agency.current()]

    def select(self, profile, department):
        if profile is None:
            profile = next(iter(self.profiles.values()))
        self.agency.configure(values=[f"{item.short}  ·  {item.name_cn}" for item in self.profiles.values()])
        self.agency.current(list(self.profiles).index(profile.short))
        self.refresh(department)

    def refresh(self, department=None):
        profile = self.selected()
        self.department.configure(values=profile.departments)
        self.department.set(department if department in profile.departments else profile.departments[0])
        self.english.configure(text=profile.name_en.upper())
        path = logo_path(profile, self.catalog)
        if path:
            with Image.open(path) as image:
                self.photo = ImageTk.PhotoImage(image.convert("RGBA").resize((84, 84), Image.LANCZOS))
        self.badge.configure(image=self.photo if path else "", text=profile.short)

    def submit(self):
        self.enter(self.selected(), self.department.get())
