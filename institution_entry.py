import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

import institution as profiles
import report_export as rx


def logo_path(profile, *, interface=False):
    if profile.logo == "builtin":
        candidates = [rx.resource_path(f"assets/{name}") for name in ("seal.png", "lspd-brand.png")]
        if interface:
            candidates.insert(0, rx.resource_path("assets/seal_128.png"))
    elif profile.logo:
        candidates = [str(profiles.PROFILE_DIR / profile.logo)]
    else:
        return ""
    for path in candidates:
        try:
            with Image.open(path) as image:
                image.load()
            return path
        except (OSError, ValueError, Image.DecompressionBombError):
            continue
    return ""


class InstitutionEntry(ttk.Frame):
    def __init__(self, parent, current, department, enter, cancel=None):
        super().__init__(parent, padding=28)
        self.enter = enter
        self.damaged = {}
        self.profiles = profiles.load_profiles(damaged=self.damaged)
        self.profiles.setdefault(current.short, current)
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
        self.recovery_notice = ttk.Label(self, wraplength=440, foreground="#994500")
        actions = ttk.Frame(self)
        actions.pack(fill="x")
        ttk.Button(actions, text="＋ 新建机构", command=lambda: self.edit(None)).pack(side="left")
        ttk.Button(actions, text="编辑机构 / Logo", command=lambda: self.edit(self.selected())).pack(side="left")
        if cancel:
            ttk.Button(actions, text="取消", command=cancel).pack(side="right")
        self.enter_button = ttk.Button(self, text="进入报告填写器 →", command=self.submit, style="Enter.TButton")
        self.enter_button.pack(fill="x", pady=(18, 0))
        self.select(current, department)

    def selected(self):
        return list(self.profiles.values())[self.agency.current()]

    def select(self, profile, department):
        if self.damaged:
            names = "、".join(self.damaged)
            self.recovery_notice.configure(text=f"配置损坏：{names}。可用原简称新建机构，或编辑列表中已有的机构，保存时备份并重建。")
            self.recovery_notice.pack(fill="x", before=self.enter_button, pady=(8, 0))
        else:
            self.recovery_notice.pack_forget()
        self.agency.configure(values=[f"{item.short}  ·  {item.name_cn}" for item in self.profiles.values()])
        self.agency.current(list(self.profiles).index(profile.short))
        self.refresh(department)

    def refresh(self, department=None):
        profile = self.selected()
        self.department.configure(values=profile.departments)
        self.department.set(department if department in profile.departments else profile.departments[0])
        self.english.configure(text=profile.name_en.upper())
        path = logo_path(profile, interface=True)
        if path:
            with Image.open(path) as image:
                self.photo = ImageTk.PhotoImage(image.convert("RGBA").resize((84, 84), Image.LANCZOS))
        self.badge.configure(image=self.photo if path else "", text=profile.short)

    def submit(self):
        selected = self.selected()
        department = self.department.get()
        damaged = {}
        latest = profiles.load_profiles(damaged=damaged)
        current = latest.get(selected.short)
        try:
            if current != selected or damaged.get(selected.short) != self.damaged.get(selected.short):
                raise profiles.ProfileConflict(f"{selected.short} 的配置已更改或不可用。")
            self.enter(current, department)
        except profiles.ProfileConflict as error:
            damaged = {}
            latest = profiles.load_profiles(damaged=damaged)
            current = latest.get(selected.short)
            self.profiles = latest
            self.damaged = damaged
            self.select(current or latest[profiles.DEFAULT.short], department if current else None)
            messagebox.showwarning("请重新确认机构", f"{error}已刷新列表，请重新确认机构和部门。",
                                   parent=self.winfo_toplevel())

    def edit(self, original):
        dialog = tk.Toplevel(self)
        dialog.title("编辑机构" if original else "新建机构")
        dialog.transient(self.winfo_toplevel())
        dialog.grab_set()
        form = ttk.Frame(dialog, padding=20)
        form.pack(fill="both", expand=True)
        fields = {}
        for key, title in (("short", "简称"), ("name_cn", "中文名称"), ("name_en", "英文名称"),
                           ("prefix", "案件编号前缀，如 DR / IR")):
            ttk.Label(form, text=title).pack(anchor="w")
            field = ttk.Entry(form, width=52)
            field.pack(fill="x", pady=(3, 8))
            if original:
                field.insert(0, getattr(original, key))
                if key == "short":
                    field.configure(state="readonly")
            fields[key] = field
        ttk.Label(form, text="部门列表（每行一个，首行为默认部门）").pack(anchor="w")
        departments = tk.Text(form, height=6, width=52, wrap="none")
        departments.pack(fill="x", pady=(3, 10))
        if original:
            departments.insert("1.0", "\n".join(original.departments))
        assets = {key: getattr(original, key, "") for key in ("logo", "library")}
        pending = {}

        def asset_row(key, label, patterns, reset):
            row = ttk.Frame(form)
            row.pack(fill="x", pady=3)
            status = tk.StringVar(value="已配置" if assets[key] else reset)

            def choose():
                path = filedialog.askopenfilename(parent=dialog, filetypes=[(label, patterns)])
                if not path:
                    return
                try:
                    if key == "logo":
                        filename, content = profiles.prepare_logo(path)
                    else:
                        filename, content = profiles.prepare_library(rx.load_penal_code(path, for_import=True))
                except (OSError, ValueError, Image.DecompressionBombError) as error:
                    messagebox.showerror("导入失败", str(error), parent=dialog)
                    return
                pending.pop(assets[key], None)
                assets[key] = filename
                pending[filename] = content
                status.set("待保存")

            def clear():
                pending.pop(assets[key], None)
                assets[key] = ""
                status.set(reset)

            ttk.Button(row, text=label, command=choose).pack(side="left")
            ttk.Label(row, textvariable=status).pack(side="left", padx=8)
            ttk.Button(row, text=reset, command=clear).pack(side="right")

        asset_row("logo", "上传 Logo", "*.png *.jpg *.jpeg *.webp", "不使用 Logo")
        asset_row("library", "导入法条库", "*.json", "使用公共库")

        def save():
            values = {key: field.get().strip() for key, field in fields.items()}
            values["short"] = values["short"].upper()
            values["prefix"] = values["prefix"].upper()
            lines = departments.get("1.0", "end").splitlines()
            names = tuple(dict.fromkeys(line.strip() for line in lines if line.strip()))
            try:
                profile = profiles.Institution(**values, departments=names, **assets)
                damaged = self.damaged.get(profile.short)
                if damaged is not None and not messagebox.askyesno(
                        "备份并重建机构", f"{profile.short} 配置损坏。是否将原文件备份为 .bak，并使用当前填写的内容重建？\n"
                        f"备份目录：{profiles.PROFILE_DIR}", parent=dialog):
                    return
                profiles.save_profile(profile, original, recover=damaged, pending=pending)
            except profiles.ProfileConflict as error:
                self.damaged.clear()
                self.profiles = profiles.load_profiles(damaged=self.damaged)
                self.select(self.profiles.get(profile.short, self.profiles[profiles.DEFAULT.short]), None)
                messagebox.showerror("保存冲突", str(error), parent=dialog)
                return
            except (OSError, ValueError) as error:
                messagebox.showerror("无法保存机构", str(error), parent=dialog)
                return
            self.damaged.pop(profile.short, None)
            self.profiles[profile.short] = profile
            self.select(profile, self.department.get() if original else None)
            dialog.destroy()

        def restore_grab(event):
            if event.widget == dialog and isinstance(self.winfo_toplevel(), tk.Toplevel):
                self.winfo_toplevel().grab_set()

        dialog.bind("<Destroy>", restore_grab)
        ttk.Button(form, text="保存机构", command=save).pack(fill="x", pady=(14, 0))
