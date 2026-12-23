# -*- coding: utf-8 -*-
"""开发自检：表单→数据→日历→嫌疑人→四格式导出（不参与打包）。"""

import json
import os
import re
import sys
import tempfile
import tkinter as tk
from base64 import b64encode
from dataclasses import asdict, replace
from datetime import date
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from docx import Document
from PIL import Image, ImageColor
from reportlab import rl_config

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import lapd_report_app as app  # noqa: E402
from release_update import AvailableUpdate  # noqa: E402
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


fixture = tempfile.TemporaryDirectory(prefix="lspd-ui-catalog-")
folder = Path(fixture.name)
image = BytesIO()
Image.new("RGB", (120, 60), "red").save(image, format="PNG")
logo_bytes = image.getvalue()
library_bytes = json.dumps([{"zh": "测试条款", "code": "T01"}], ensure_ascii=False).encode()
logo = sha256(logo_bytes).hexdigest() + ".png"
library = sha256(library_bytes).hexdigest() + ".json"
custom = profiles.Institution("TEST", "测试局", "Test Bureau", "CAD", ("第一处", "第二处"), logo, library)
long_list = replace(profiles.SHERIFF, short="LONG", departments=tuple(f"巡逻部 {n}" for n in range(1, 16)))
highway = profiles.Institution("SAHP", "州公路巡警", "State Highway Patrol", "IR", ("巡逻部 Patrol Division",))
catalog_path = folder / "institutions.json"
catalog_path.write_text(json.dumps({
    "version": 1,
    "institutions": [asdict(profile) for profile in (profiles.DEFAULT, profiles.SHERIFF, custom, long_list, highway)],
    "resources": {name: b64encode(content).decode("ascii")
                  for name, content in ((logo, logo_bytes), (library, library_bytes))},
}, ensure_ascii=False), encoding="utf-8")
root = tk.Tk()
root.tk.call("tk", "scaling", 1.2)

standalone_charges = app.ChargeField(root)
standalone_suspects = app.SuspectsEditor(root, on_change=lambda: None)
default_library = rx.load_penal_code()
check("default charge library works outside ReportApp",
      bool(default_library) and standalone_charges.library == default_library)
check("standalone suspects use the default charge library",
      standalone_suspects.add_row(focus=False).charges.library == default_library)
standalone_charges.destroy()
standalone_suspects.destroy()

ui = app.ReportApp(root, catalog=profiles.PublishedCatalog(catalog_path))
root.update()
work, frame = app._window_bounds(root)
left, top, right, bottom = work
x1, y1, x2, y2 = frame
check("main window opens in the center of the work area",
      left <= x1 < x2 <= right and top <= y1 < y2 <= bottom
      and abs(x1 + x2 - left - right) <= 2 and abs(y1 + y2 - top - bottom) <= 2,
      f"work={work}, frame={frame}")

ui.formats.focus_force()
root.update()
ui.formats.event_generate("<Right>")
root.update()
check("format keyboard selection and focus", ui.fmt_var.get() == "PNG" and ui.formats.focused)
ui.formats.event_generate("<Left>")
root.update()
check("format returns to PDF", ui.fmt_var.get() == "PDF")
sample = next(w for w in walk(root) if isinstance(w, app.MotionButton) and w.cget("text") == "示例")
sample.focus_force()
root.update()
with patch.object(sample, "command") as invoked:
    sample.event_generate("<space>")
    root.update()
    check("keyboard activates focused button once", invoked.call_count == 1 and sample.focused)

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
main = splitter.master


def set_layout_width(width):
    # Exercise the real panes even when the desktop caps top-level window sizes.
    if width is not None:
        y, height = main.winfo_y(), main.winfo_height()
        main.pack_forget()
        main.place(x=0, y=y, width=width, height=height)
    else:
        main.place_forget()
        main.pack(fill=tk.BOTH, expand=True)
    root.update()


set_layout_width(1500)
ui._size_form(app.FORM_WIDTH)
root.update()
start = splitter.winfo_rootx() + splitter.winfo_width() // 2
width = ui.left.winfo_width()
splitter.event_generate("<Button-1>", x=9, y=30, rootx=start, time=1000)
splitter.event_generate("<B1-Motion>", x=-27, y=30, rootx=start - 36)
splitter.event_generate("<B1-Motion>", x=-81, y=30, rootx=start - 90)
root.update()
check("divider drag tracks the full pointer movement", width == app.FORM_WIDTH and ui.left.winfo_width() == width - 90,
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
set_layout_width(None)
root.geometry(f"{min(1220, root.winfo_width())}x{root.winfo_height()}")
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

for label, row in (("officer", ui.officers.rows[0]), ("suspect", ui.suspects.rows[0]),
                   ("party", ui.parties.rows[0])):
    combo = row.sex
    combo.open()
    root.update()
    popup = combo._popup
    viewport = combo._popup_card
    # Windows may deliver an option click to the popup instead of the row canvas.
    x = viewport.winfo_rootx() - popup.winfo_rootx() + 10
    y = viewport.winfo_rooty() - popup.winfo_rooty() + 2 * combo.ROW_H + 10
    popup.event_generate("<Button-1>", x=x, y=y)
    check(f"popup window click selects {label} gender", combo.get() == rx.SEX_CHOICES["female"]
          and not combo._is_open() and root.grab_current() is None)
    if combo._is_open():
        combo.close()
    combo.open()
    root.update()
    combo._popup.event_generate("<Button-1>", x=x, y=y - 2 * combo.ROW_H)
    check(f"popup window click clears {label} gender", combo.get() == "" and not combo._is_open())
    if combo._is_open():
        combo.close()

ui.officers.rows[0].fill("", "41267", "female")
ui.officers.add_row(focus=False).fill("M. Alvarez（Field）（男）", "", "male")
partial = ui.collect()
check("officer fields retain gender and align with serial numbers",
      partial["officer_name"] == f"{rx.EMPTY}（女）；M. Alvarez（Field）（男）（男）"
      and partial["officer_serial"] == f"41267；{rx.EMPTY}")
check("signature skips missing names and preserves legacy officers",
      rx.officer_signatures(partial) == "M. Alvarez（Field）（男）"
      and rx.officer_signatures({"officer_name": "Legacy（女）；Second"}) == "Legacy（女）, Second")
ui.officers.rows[0].fill("Alex", "41267", "female")
check("signature lists all names with ASCII commas and no added gender",
      ui.collect()["officer_signer"] == "Alex, M. Alvarez（Field）（男）")
ui.officers.rows[0].fill("", "41267", "female")
ui.officers.rows[1].fill("（男）", "", "")
check("signature also preserves a name entered without choosing a gender",
      rx.officer_signatures(ui.collect()) == "（男）")

set_layout_width(1220)
ui._size_form(app.FORM_WIDTH)
root.update()
check("suspect fields return to a single row at the default width",
      ui.left.winfo_width() == app.FORM_WIDTH
      and int(ui.suspects.rows[0].charges.grid_info()["row"]) == 0)
set_layout_width(None)

# Test the download worker, dialog teardown and opt-in browser fallback offline.

for failure, consent in ((app.UpdateDownloadError("连接中断"), True),
                         (app.UpdateDownloadError("连接中断"), False),
                         (app.UpdateCancelledError(), False)):
    with patch.object(app, "can_self_update", return_value=False), \
            patch.object(app, "download_update", side_effect=failure), \
            patch.object(app.messagebox, "askyesno", return_value=consent) as prompt, \
            patch.object(app.webbrowser, "open", return_value=True) as browser:
        ui._start_in_app_update(AvailableUpdate("v1.2.3", "test"))
        for _ in range(200):
            root.update()
            if not ui._updating:
                break
            root.after(10)
        cancelled = isinstance(failure, app.UpdateCancelledError)
        check(f"download restores UI, cancelled={cancelled}, browser={consent}",
              not ui._updating and ui.update_button.instate(["!disabled"])
              and prompt.call_count == int(not cancelled) and browser.call_count == int(consent)
              and (not consent or browser.call_args.args == (app.release_page_url("v1.2.3"),)))

# Exercise the actual background writer and its Tk completion callback.
with tempfile.TemporaryDirectory() as output:
    target = Path(output) / "report.txt"
    ui.fields["case_no"].set("TEST-123")
    ui.fmt_var.set("TXT")
    with patch.object(app.filedialog, "asksaveasfilename", return_value=str(target)), \
            patch.object(app.messagebox, "askyesno", return_value=False), \
            patch.object(app.messagebox, "showerror") as error:
        ui.export_btn.invoke()
        check("export starts with busy feedback", ui.export_btn.mode == "loading")
        for _ in range(250):
            root.update()
            if ui.export_btn.mode != "loading":
                break
            root.after(10)
        check("export success restores controls", not error.called and target.is_file()
              and ui.export_btn.mode == "success" and ui.switch_button.instate(["!disabled"]))
    ui.fmt_var.set("PDF")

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

with tempfile.TemporaryDirectory() as output_dir:
    folder = Path(output_dir)
    root.geometry("+120+80")
    root.update()
    ui._show_entry()
    root.update()
    entry = next(widget for widget in walk(root) if isinstance(widget, app.InstitutionEntry))
    chooser = entry.winfo_toplevel()
    labels = {widget.cget("text") for widget in walk(entry) if isinstance(widget, app.MotionButton)}
    check("release only offers institution and department selection", labels == {"取消", "进入报告填写器 →"})
    check("institution switch is centered on the main window",
          all(abs(origin() + size() / 2 - root_origin() - root_size() / 2) < 30
              for origin, size, root_origin, root_size in (
                  (chooser.winfo_rootx, chooser.winfo_width, root.winfo_rootx, root.winfo_width),
                  (chooser.winfo_rooty, chooser.winfo_height, root.winfo_rooty, root.winfo_height),
              )))
    check("institution selector labels the default department",
          any(isinstance(widget, app.ttk.Label) and widget.cget("text").startswith("默认显示部门")
              for widget in walk(entry)))
    entry.select(profiles.SHERIFF, None)
    check("institution selector previews sheriff colors before applying",
          entry.enter_button.cget("bg") == "#1B4D3E"
          and ui.export_btn.cget("bg") == "#0A2A43")
    entry.select(profiles.DEFAULT, ui.dept_var.get())
    entry.submit()
    check("selecting a published institution needs no configuration writes",
          not entry.winfo_exists() and ui.profile == profiles.DEFAULT and not list(folder.iterdir()))
    ui._show_entry()
    root.update()
    entry = next(widget for widget in walk(root) if isinstance(widget, app.InstitutionEntry))
    entry.select(long_list, None)
    chooser = entry.winfo_toplevel()
    entry.agency.open()
    root.update()
    check("institution dropdown uses the rounded choice control", isinstance(entry.agency, app.RoundCombo)
          and entry.agency._is_open() and root.grab_current() == entry.agency._popup
          and not any(isinstance(widget, app.RoundBar) for widget in walk(entry.agency._popup)))
    entry.agency.close()

    entry.department.open()
    root.update()
    popup = entry.department._popup
    viewport = entry.department._popup_card
    scroll = next(widget for widget in walk(popup) if isinstance(widget, app.RoundBar))
    start = viewport.yview()[0]
    viewport.event_generate("<MouseWheel>", delta=-120)
    root.update()
    check("long department dropdown uses its capsule scrollbar", viewport.yview()[0] > start
          and popup.winfo_height() < len(long_list.departments) * entry.department.ROW_H)
    _height, thumb_height, thumb_top = scroll._geometry()
    scroll.event_generate("<Button-1>", x=6, y=thumb_top + thumb_height // 2)
    scroll.event_generate("<B1-Motion>", x=6, y=scroll.winfo_height() - 2)
    scroll.event_generate("<ButtonRelease-1>", x=6, y=scroll.winfo_height() - 2)
    root.update()
    check("capsule scrollbar reaches the final department", viewport.yview()[1] >= 0.99)
    entry.department.canvas.focus_force()
    root.update()
    entry.department._set_active(len(long_list.departments) - 1, reveal=True)
    entry.department.canvas.event_generate("<Return>")
    root.update()
    check("choosing the final department restores the chooser grab",
          entry.department.get() == long_list.departments[-1] and root.grab_current() == chooser)
    entry.department.set(long_list.departments[0])
    entry.department.open()
    root.update()
    viewport = entry.department._popup_card
    viewport.event_generate("<Motion>", x=15, y=entry.department.ROW_H + 10)
    viewport.event_generate("<Button-1>", x=15, y=entry.department.ROW_H + 10)
    root.update()
    check("mouse chooses a department in the modal dropdown", entry.department.get() == long_list.departments[1]
          and root.grab_current() == chooser)
    entry.select(custom, "第二处")

    with patch.object(app.messagebox, "showwarning") as warning:
        private = replace(custom, short="PRIVATE")
        check("unpublished institution is rejected", not ui._apply_profile(private, private.departments[0])
              and warning.called and ui.profile == profiles.DEFAULT)
        warning.reset_mock()
        check("unpublished department is rejected", not ui._apply_profile(custom, "未发布部门")
              and warning.called and ui.profile == profiles.DEFAULT)
    with patch.object(app.messagebox, "askokcancel", return_value=False) as review:
        entry.submit()
        check("cancel cross-library review keeps original draft", review.called and entry.winfo_exists()
              and ui.profile == profiles.DEFAULT and ui.collect()["suspects"] == data["suspects"])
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
    check("published custom logo in preview", ui.preview.logo_path == str(ui.catalog.asset(logo)))
    ui.suspects.add_row(focus=False)
    check("isolated library for existing and new rows", all(row.charges.library[0]["code"] == "T01"
                                                           for row in ui.suspects.rows))
    check("custom filename", rx.default_filename(switched, "PDF") == "TEST CAD-2026-0001.pdf")
    library_path = ui.catalog.asset(library)
    library_path.unlink()
    with patch.object(app.messagebox, "askokcancel", return_value=False):
        check("decline library fallback", not ui._apply_profile(custom, "第二处") and not ui.library_fallback
              and ui.dept_var.get() == "第二处" and ui.library[0]["code"] == "T01")
    with patch.object(app.messagebox, "askokcancel", return_value=True) as review:
        ui._apply_profile(custom, "第二处")
        check("explicit public fallback warning", review.call_count == 2 and ui.library_fallback
              and "公共库" in ui.version_label.cget("text")
              and ui.library == rx.load_penal_code(ui.catalog.common_library))
        library_path.write_bytes(library_bytes)
        ui._apply_profile(custom, "第二处")
        check("restored library requires review", review.call_count == 3 and not ui.library_fallback
              and ui.library[0]["code"] == "T01" and ui.collect()["suspects"] == switched["suspects"])
    for profile in (custom, profiles.SHERIFF, highway):
        if profile != custom:
            prior_photo = ui.preview._photo
            with patch.object(app.messagebox, "askokcancel", return_value=True), \
                    patch.object(app.messagebox, "askyesno", return_value=False):
                ui._apply_profile(profile, profile.departments[0])
            root.update()
            check("institution switch refreshes the report preview immediately",
                  ui.preview._photo is not None and ui.preview._photo is not prior_photo)
            check("decline prefix change", ui.collect()["case_no"] == switched["case_no"])
            check("text-only header and shared library", not ui.logo_image and not ui.preview.logo_path
                  and ui.suspects.rows[0].charges.library == rx.load_penal_code(ui.catalog.common_library))
        current = ui.collect()
        palette = profile.palette
        dark = palette is not profiles.POLICE_PALETTE
        check(f"{profile.short} buttons and slider track header theme",
              ui.formats.palette == palette and all(
                  b.dark == dark and b.cget("cursor") == "hand2"
                  and b.cget("fg") == ("#FFFFFF" if dark else palette.primary)
                  and (b.cget("bg") != "#FFFFFF") == dark
                  for b in (ui.update_button, ui.switch_button)))
        check(f"{profile.short} form uses institution palette", ui.header_rule.cget("bg") == palette.primary
              and ui.header_accent.cget("bg") == palette.accent and ui.export_btn.cget("bg") == palette.primary
              and ui.suspects.add_btn.cget("fg") == palette.primary)
        check(f"{profile.short} workspace, form and preview use palette surfaces",
              root.cget("bg") == palette.workspace and ui.form.cget("bg") == palette.workspace
              and ui.preview.canvas.cget("bg") == palette.preview
              and ui.fields["case_no"].widget.cget("bg") == palette.surface
              and ui.header_frames[0].cget("bg") == (app.CARD if palette is profiles.POLICE_PALETTE else palette.primary))
        for fmt, (ext, _func) in rx.EXPORTERS.items():
            output = Path(folder) / (profile.short + ext)
            with patch.object(rl_config, "pageCompression", 0):
                rx.export_report(fmt, str(output), current, ui.logo_path)
            check(f"{profile.short} export {fmt}", output.stat().st_size > 0)
        text = rx.build_text(current)
        check("institution text and labels", profile.footer in text and profile.case_label in text
              and profiles.DEFAULT.name_en.upper() not in text.upper())
        doc = Document(Path(folder) / (profile.short + ".docx"))
        check("institution DOCX metadata and badge", doc.core_properties.author == profile.name_en
              and bool(doc.inline_shapes) == bool(profile.logo))
        check(f"{profile.short} DOCX palette", f'w:fill="{palette.primary[1:]}"' in doc.element.xml
              and f'w:val="{palette.accent[1:]}"' in doc.element.xml)
        with Image.open(Path(folder) / (profile.short + ".png")) as page:
            pixels = {page.getpixel((100, y)) for y in range(page.height)}
        check(f"{profile.short} PNG palette", all(ImageColor.getrgb(color) in pixels
              for color in (palette.primary, palette.accent)))
        pdf = (Path(folder) / (profile.short + ".pdf")).read_bytes()
        pdf_colors = {tuple(round(float(value) * 255) for value in match)
                      for match in re.findall(rb"([\d.]+) ([\d.]+) ([\d.]+) rg\b", pdf)}
        check(f"{profile.short} PDF palette", all(ImageColor.getrgb(color) in pdf_colors
              for color in (palette.primary, palette.accent)))

    added = ui.suspects.add_row(focus=False)
    root.update()
    check("new form controls inherit the current surface", added.name.widget.cget("bg") == highway.palette.surface)
    with patch.object(app.messagebox, "askyesno", return_value=False):
        ui._apply_profile(profiles.DEFAULT, profiles.DEFAULT.departments[0])
    root.update()
    check("switching back restores the original surfaces", root.cget("bg") == app.BG
          and ui.header_frames[0].cget("bg") == app.CARD and added.name.widget.cget("bg") == app.CARD
          and ui.preview.canvas.cget("bg") == app.PREVIEW_BG)

root.destroy()
ui.catalog.close()
# Post-update startup: defer until the opening animation completes.
with tempfile.NamedTemporaryFile(mode="w", prefix="eosa-release-notes-", suffix=".json", delete=False) as f:
    json.dump({"version": app.APP_VERSION, "previous_version": "v0.2.0",
               "notes": "## 更新\n- **测试正文**\n" + "长日志\n" * 100}, f)
args = ["--unknown", "--post-update-notes", f.name]
check("smoke startup ignores release notes", app._startup_notes(args + ["--smoke-test"]) is None
      and Path(f.name).exists())
for first in (True, False):
    # PhotoImage handles belong to one Tcl interpreter, unlike a normal process restart.
    app._ROUND_CACHE.clear()
    app._CARD_CACHE.clear()
    root = tk.Tk()
    root.withdraw()
    with patch.object(app, "play_opening_animation") as animation:
        startup = app.ReportApp(root, animate_startup=True, post_update_notes=app._startup_notes(args))
    root.deiconify()
    root.update()
    check(f"no modal before entry first={first}", root.grab_current() is None)
    animation.call_args.args[1]()
    root.update()
    modal = root.grab_current()
    if first:
        check("post-update version in modal", isinstance(modal, tk.Toplevel) and app.APP_VERSION in modal.title())
        body = next(w for w in walk(modal) if isinstance(w, tk.Text))
        check("read-only formatted scrollable notes", "• 测试正文" in body.get("1.0", "end")
              and body.cget("state") == "disabled" and body.yview()[1] < 1
              and body.tag_ranges("bold") and body.tag_ranges("heading"))
        modal.focus_force()
        root.update()
        modal.event_generate("<Escape>")
        root.update()
        entry = next(w for w in walk(root) if isinstance(w, app.InstitutionEntry))
        check("dismissal restores institution entry", not modal.winfo_exists() and root.grab_current() is None
              and root.focus_get() == entry.enter_button)
        for action in ("Return", "button"):
            app._show_release_notes(entry, "", "")
            root.update()
            modal = root.grab_current()
            modal.focus_force()
            root.update()
            if action == "Return":
                modal.event_generate("<Return>")
            else:
                next(w for w in walk(modal) if isinstance(w, app.MotionButton)).invoke()
            root.update()
            check(f"release notes close via {action}", not modal.winfo_exists() and root.grab_current() is None)
    else:
        check("no repeated modal on restart", modal is None and not Path(f.name).exists()
              and not any(isinstance(w, tk.Toplevel) for w in walk(root)))
    root.destroy()
    startup.catalog.close()

fixture.cleanup()
print("\nOK", len(ok), "FAIL", len(bad))
sys.exit(1 if bad else 0)

