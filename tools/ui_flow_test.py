# -*- coding: utf-8 -*-
"""开发自检：表单→数据→日历→嫌疑人→四格式导出（不参与打包）。"""

import os
import sys
import tempfile
import tkinter as tk
from dataclasses import replace
from datetime import date
from pathlib import Path
from unittest.mock import patch

from docx import Document
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import lapd_report_app as app  # noqa: E402
import report_export as rx  # noqa: E402
import institution as profiles

ok = []
bad = []


def check(name, cond, detail=""):
    (ok if cond else bad).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("  " + detail if detail else ""))


def walk(widget):
    for child in widget.winfo_children():
        yield child
        yield from walk(child)


root = tk.Tk()
root.tk.call("tk", "scaling", 1.2)
ui = app.ReportApp(root)
root.update()

# 1. 常规字段
ui.fields["case_no"].set("DR-2026-7788")
ui.fields["crime_type"].set("Robbery / Street")
ui.fields["narrative"].set("Line one.\nLine two.")
root.update()
data = ui.collect()
check("collect case_no", data["case_no"] == "DR-2026-7788", data["case_no"])
check("collect narrative multiline", "Line two." in data["narrative"])

# 2. 日期：非法值不伪造
ui.incident.date_input.set("13/45/2026")
ui.incident.sync_caption()
check("invalid date caption", "——" in ui.incident.caption.cget("text"),
      ui.incident.caption.cget("text"))
ui.incident.date_input.set("2026-07-04")
ui.incident._on_date_changed()
check("iso date normalized", ui.incident.date_input.get() == "07/04/2026",
      ui.incident.date_input.get())
ui.incident.time_input.set("940")
check("time normalized", ui.incident.get().endswith("09:40"), ui.incident.get())

# 3. 日历：点 25 号
ui.incident.open_calendar()
for _ in range(5):
    root.update()
popup = next((w for w in walk(root) if isinstance(w, app.CalendarPopup)), None)
check("calendar popup opened", popup is not None)
if popup:
    expect = f"{popup.view.month:02d}/25/{popup.view.year}"
    cell = next(c for c in popup.cells if c.cget("text") == "25")
    cell.event_generate("<Button-1>", x=3, y=3)
    root.update()
    check("calendar pick writes date", ui.incident.date_input.get() == expect,
          ui.incident.date_input.get())
    check("calendar closed after pick",
          not any(isinstance(w, app.CalendarPopup) for w in walk(root)))

# 3b. 日历「今天」按钮
ui.incident.date_input.set("03/04/2025")
ui.incident.open_calendar()
for _ in range(5):
    root.update()
popup = next((w for w in walk(root) if isinstance(w, app.CalendarPopup)), None)
if popup:
    today_txt = date.today().strftime("%m/%d/%Y")
    popup._pick_today()
    root.update()
    check("calendar today button writes today", ui.incident.date_input.get() == today_txt,
          ui.incident.date_input.get())
    check("calendar today closes popup",
          not any(isinstance(w, app.CalendarPopup) for w in walk(root)))
else:
    check("calendar today button available", False)

# 4. 嫌疑人增删
base = len(ui.suspects.rows)
ui.suspects.add_row(focus=False)
check("add suspect row", len(ui.suspects.rows) == base + 1)
ui.suspects.rows[-1].fill("Test Person", "2/3/1990", "Testing")
ui.suspects.rows[-1].dob.widget.event_generate("<FocusIn>")
root.update()
ui.suspects.rows[-1].dob.widget.event_generate("<FocusOut>")
root.update()
row = ui.suspects.rows[-1]
row.dob.widget.event_generate("<FocusOut>")
root.update()
check("suspect dob normalized on blur", row.dob.get() == "02/03/1990", row.dob.get())
susp = ui.suspects.data()
check("suspect payload", susp and susp[-1]["name"] == "Test Person", str(susp[-1:]))
ui.suspects.remove_row(ui.suspects.rows[-1])
check("remove suspect row", len(ui.suspects.rows) == base, str(len(ui.suspects.rows)))

# 5. 部门列表
check("department count", len(rx.DEPARTMENTS) == 8, str(len(rx.DEPARTMENTS)))
ui.dept_var.set(rx.DEPARTMENTS[3])
check("department in data", ui.collect()["department"] == rx.DEPARTMENTS[3])

# 6. 可点击最后一项，空白处退出输入和收起浮层
combo = ui.dept_combo
combo.canvas.event_generate("<Button-1>", x=10, y=10)
root.update()
last = combo._rows[-1]
label = last.winfo_children()[0]
check("last department fully visible",
      label.winfo_height() == label.winfo_reqheight()
      and label.winfo_rooty() + label.winfo_height() <= combo._popup.winfo_rooty() + combo._popup.winfo_height())
label.event_generate("<Button-1>", x=5, y=5)
root.update()
check("Internal Affairs Division selected", ui.dept_var.get() == rx.DEPARTMENTS[-1])
combo.canvas.event_generate("<Button-1>", x=10, y=10)
root.update()
ui.preview.canvas.event_generate("<Button-1>", x=1, y=1)
root.update()
check("blank click closes department search", combo._popup is None)

case_input = ui.fields["case_no"]
case_input.widget.focus_force()
root.update()
ui.preview.canvas.event_generate("<Button-1>", x=1, y=1)
root.update()
check("blank click leaves the field and preserves its value",
      root.focus_get() == root and case_input.border_color == app.BORDER and case_input.get() == "DR-2026-7788")

charges = ui.suspects.rows[0].charges
check("law library contains the supplied volumes", len(charges.library) == 464)
check("search by English title", any(entry["zh"] == "入室盗窃罪" for entry in charges._filter("Burglary")))
overlapping = {rx.charge_citation(entry) for entry in charges._filter("(2)04")}
check("same article number is qualified by volume", {"刑法典 (2)04", "车辆法 (2)04"} <= overlapping)
charges.entry.focus_force()
root.update()
check("focusing the charge field opens the catalogue", charges._popup is not None and charges._popup.winfo_ismapped())
ui.preview.canvas.event_generate("<Button-1>", x=1, y=1)
root.update()
check("blank click closes catalogue and releases focus", not charges._matches and root.focus_get() == root)

# 7. 分栏把手连续移动，快速拖动时也按起点计算
splitter = ui.splitter
start = splitter.winfo_rootx() + splitter.winfo_width() // 2
width = ui.left.winfo_width()
splitter.event_generate("<Button-1>", x=9, y=30, rootx=start, time=1000)
splitter.event_generate("<B1-Motion>", x=-27, y=30, rootx=start - 36)
splitter.event_generate("<B1-Motion>", x=-81, y=30, rootx=start - 90)
root.update()
check("divider drag tracks the full pointer movement", ui.left.winfo_width() == width - 90,
      str(ui.left.winfo_width()))
splitter.event_generate("<B1-Motion>", x=9, y=30, rootx=start)
splitter.event_generate("<ButtonRelease-1>", x=9, y=30, rootx=start, time=1200)
root.update()
check("divider drags back to the right", ui.left.winfo_width() == width)

start = splitter.winfo_rootx() + splitter.winfo_width() // 2
splitter.event_generate("<Button-1>", x=9, y=30, rootx=start, time=2000)
splitter.event_generate("<B1-Motion>", x=1900, y=30, rootx=start + 1900)
splitter.event_generate("<ButtonRelease-1>", time=2200)
root.update()
root.geometry("1220x760")
root.update()
check("preview remains wide enough when the window shrinks", ui.preview.winfo_width() >= 420,
      str(ui.preview.winfo_width()))

# 8. 窄窗人员表单、弹层滚轮和签字栏
ui._size_form(520)
root.update()
row = ui.suspects.rows[0]
charges = row.charges
entry_x, _ = charges.canvas.coords(charges.window)
entry_width = int(charges.canvas.itemcget(charges.window, "width"))
check("suspect fields fit at the minimum divider width",
      row.name.winfo_width() >= row.name.winfo_reqwidth()
      and int(charges.grid_info()["row"]) == 1
      and entry_x + entry_width <= charges.canvas.winfo_width())

combo = row.sex
var = row.sex_var
ui.canvas.yview_moveto(0.25)
combo.canvas.focus_force()
root.update()
combo.open()
root.update()
before = ui.canvas.yview()[0]
if combo._popup is not None:
    combo._popup_card.event_generate("<MouseWheel>", delta=-120)
    root.update()
check("scrolling over a dropdown closes it and scrolls the form",
      combo._popup is None and ui.canvas.yview()[0] > before)

text = ui.fields["narrative"].widget
text.focus_force()
root.update()
before = ui.canvas.yview()[0]
text.event_generate("<MouseWheel>", delta=120)
root.update()
check("scrolling over a multiline field scrolls the form", ui.canvas.yview()[0] < before)

ui.clear_form()
root.update()
check("rebuilding rows removes the old dropdown trace", not var.trace_info())

ui.officers.rows[0].fill("", "41267", "female")
ui.officers.add_row(focus=False).fill("M. Alvarez（Field）（男）", "", "male")
partial = ui.collect()
check("officer fields retain gender and align with serial numbers",
      partial["officer_name"] == f"{rx.EMPTY}（女）；M. Alvarez（Field）（男）（男）"
      and partial["officer_serial"] == f"41267；{rx.EMPTY}")
check("signature preserves the original name of the first named officer",
      rx._first_officer(partial) == "M. Alvarez（Field）（男）"
      and rx._first_officer({"officer_name": "Legacy（女）；Second"}) == "Legacy（女）")
ui.officers.rows[1].fill("（男）", "", "")
check("signature also preserves a name entered without choosing a gender",
      rx._first_officer(ui.collect()) == "（男）")

ui._size_form(app.FORM_WIDTH)
root.update()
check("suspect fields return to a single row at the default width",
      int(ui.suspects.rows[0].charges.grid_info()["row"]) == 0)

# 9. 徽章和四格式导出
check("default badge loaded in UI and preview", ui.logo_image is not None and os.path.isfile(ui.preview.logo_path))
ui.fill_sample()
data = ui.collect()
tmp = tempfile.mkdtemp(prefix="lapd_")
for fmt, (ext, _func) in rx.EXPORTERS.items():
    path = os.path.join(tmp, "check" + ext)
    try:
        rx.export_report(fmt, path, data, ui.logo_path)
        size = os.path.getsize(path)
        check(f"export {fmt}", size > 2000, f"{size} bytes")
    except Exception as exc:  # noqa: BLE001
        check(f"export {fmt}", False, repr(exc))
    print("   ", path)

with tempfile.TemporaryDirectory() as folder, patch.object(profiles, "PROFILE_DIR", Path(folder)):
    with patch.object(Path, "mkdir", side_effect=PermissionError), \
            patch.object(app.messagebox, "showerror", side_effect=AssertionError):
        ui._show_entry()
        root.update()
        entry = next(widget for widget in walk(root) if isinstance(widget, app.InstitutionEntry))
        entry.submit()
        check("read-only built-in selection needs no lock file", not entry.winfo_exists()
              and ui.profile == profiles.DEFAULT and not list(Path(folder).iterdir()))
    source = Path(folder) / "badge.jpg"
    Image.new("RGB", (120, 60), "red").save(source)
    logo, logo_bytes = profiles.prepare_logo(source)
    source.unlink()
    library, library_bytes = profiles.prepare_library([{"zh": "测试条款", "code": "T01"}])
    custom = profiles.Institution("TEST", "测试局", "Test Bureau", "CAD",
                                  ("第一处", "第二处"), logo, library)
    profiles.save_profile(custom, pending={logo: logo_bytes, library: library_bytes})
    check("profile survives reload", profiles.load_profiles()[custom.short] == custom)
    ui._show_entry()
    root.update()
    entry = next(widget for widget in walk(root) if isinstance(widget, app.InstitutionEntry))
    entry.agency.current(list(entry.profiles).index(custom.short))
    entry.refresh()
    entry.department.current(1)
    updated = replace(custom, name_cn="更新后的测试局", departments=("新部门", "第二处"))
    profiles.save_profile(updated, custom)
    with patch.object(app.messagebox, "showwarning") as warning:
        entry.submit()
        check("stale entry reloads and requires confirmation", warning.called and entry.winfo_exists()
              and entry.selected() == updated and entry.department.get() == "第二处"
              and ui.profile == profiles.DEFAULT)
    custom = updated
    with patch.object(app.messagebox, "askokcancel", return_value=False) as review:
        entry.submit()
        check("cancel cross-library review keeps original draft", review.called and entry.winfo_exists()
              and ui.profile == profiles.DEFAULT and ui.collect()["suspects"] == data["suspects"])
    revised = replace(custom, name_cn="复核期间更新的机构", departments=("新部门", "第二处", "第三处"))

    def change_during_review(*args, **kwargs):
        profiles.save_profile(revised, custom)
        return True

    with patch.object(app.messagebox, "askokcancel", side_effect=change_during_review), \
            patch.object(app.messagebox, "askyesno", return_value=True), \
            patch.object(app.messagebox, "showwarning") as warning:
        entry.submit()
        check("profile changed during review requires reconfirmation", warning.called and entry.winfo_exists()
              and entry.selected() == revised and entry.department.get() == "第二处"
              and ui.profile == profiles.DEFAULT and ui.collect()["case_no"] == data["case_no"]
              and ui.collect()["suspects"] == data["suspects"])
    custom = revised

    def remove_during_prefix_confirmation(*args, **kwargs):
        (Path(folder) / library).unlink()
        return True

    with patch.object(app.messagebox, "askokcancel", return_value=True), \
            patch.object(app.messagebox, "askyesno", side_effect=remove_during_prefix_confirmation), \
            patch.object(app.messagebox, "showwarning") as warning:
        entry.submit()
        check("library changed during prefix confirmation keeps draft", warning.called and entry.winfo_exists()
              and ui.profile == profiles.DEFAULT and ui.library == rx.load_penal_code()
              and ui.collect()["case_no"] == data["case_no"] and ui.collect()["department"] == data["department"])
    (Path(folder) / library).write_bytes(library_bytes)
    with patch.object(app.messagebox, "askokcancel", return_value=True), \
            patch.object(app.messagebox, "askyesno", return_value=True):
        entry.submit()
    root.update()
    switched = ui.collect()
    changed_fields = [key for key in ("narrative", "officers", "suspects", "incident_dt")
                      if switched[key] != data[key]]
    check("switch preserves draft", not changed_fields, ", ".join(changed_fields))
    check("switch updates department and prefix", switched["department"] == "第二处" and
          switched["case_no"] == "CAD-2026-0001" and ui.dept_combo.values == list(custom.departments))
    check("custom logo in preview", ui.preview.logo_path == str(Path(folder) / logo))
    ui.suspects.add_row(focus=False)
    check("isolated library for existing and new rows", all(row.charges.library[0]["code"] == "T01"
                                                           for row in ui.suspects.rows))
    check("custom filename", rx.default_filename(switched, "PDF") == "TEST CAD-2026-0001.pdf")
    (Path(folder) / library).unlink()
    with patch.object(app.messagebox, "askokcancel", return_value=False):
        check("decline library fallback", not ui._apply_profile(custom, "新部门") and not ui.library_fallback
              and ui.dept_var.get() == "第二处" and ui.library[0]["code"] == "T01")
    with patch.object(app.messagebox, "askokcancel", return_value=True) as review:
        ui._apply_profile(custom, "第二处")
        check("explicit public fallback warning", review.call_count == 2 and ui.library_fallback
              and "公共库" in ui.version_label.cget("text") and ui.library == rx.load_penal_code())
        (Path(folder) / library).write_bytes(library_bytes)
        ui._apply_profile(custom, "第二处")
        check("restored library requires review", review.call_count == 3 and not ui.library_fallback
              and ui.library[0]["code"] == "T01" and ui.collect()["suspects"] == switched["suspects"])
    for profile in (custom, profiles.SHERIFF):
        if profile != custom:
            with patch.object(app.messagebox, "askokcancel", return_value=True), \
                    patch.object(app.messagebox, "askyesno", return_value=False):
                ui._apply_profile(profile, profile.departments[0])
            check("decline prefix change", ui.collect()["case_no"] == switched["case_no"])
            check("text-only header and shared library", not ui.logo_image and not ui.preview.logo_path
                  and ui.suspects.rows[0].charges.library == rx.load_penal_code())
        current = ui.collect()
        for fmt, (ext, _func) in rx.EXPORTERS.items():
            output = Path(folder) / (profile.short + ext)
            rx.export_report(fmt, str(output), current, ui.logo_path)
            check(f"{profile.short} export {fmt}", output.stat().st_size > 0)
        text = rx.build_text(current)
        check("institution text and labels", profile.footer in text and profile.case_label in text
              and profiles.DEFAULT.name_en.upper() not in text.upper())
        doc = Document(Path(folder) / (profile.short + ".docx"))
        check("institution DOCX metadata and badge", doc.core_properties.author == profile.name_en
              and bool(doc.inline_shapes) == bool(profile.logo))

print("\nOK", len(ok), "FAIL", len(bad))
root.destroy()
sys.exit(1 if bad else 0)

