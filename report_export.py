# -*- coding: utf-8 -*-
"""洛圣都警察局报告填写器 —— 报告渲染与导出。

对外接口：
    DEPARTMENTS                                 可选部门清单
    export_report(fmt, path, data, logo_path)   导出 PDF / PNG / TXT / DOCX
    preview_image(data, logo_path, width)       生成实时预览图（与 PNG 同版式）
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime
from itertools import zip_longest
from math import isqrt
from xml.sax.saxutils import escape

from institution import DEFAULT, DEPARTMENT_PAIRS, INVALID_XML, POLICE_PALETTE, validate_charge

# ---------------------------------------------------------------- 法条库

def _app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def resource_path(relative: str) -> str:
    app_dir = _app_dir()
    external = os.path.join(app_dir, relative)
    if os.path.isfile(external):
        return external
    return os.path.join(getattr(sys, "_MEIPASS", app_dir), relative)


_PENAL_CACHE = None


def load_penal_code(custom_path=None, *, for_import=False) -> list:
    """优先读取自备法条库，无可用条目时使用内置角色扮演法条库。"""
    global _PENAL_CACHE
    if custom_path is None and _PENAL_CACHE is not None:
        return _PENAL_CACHE
    app_dir = _app_dir()
    bundled = getattr(sys, "_MEIPASS", app_dir)
    paths = (custom_path,) if custom_path is not None else (
        os.path.join(app_dir, "penal_code.json"),
        os.path.join(app_dir, "assets", "penal_code.json"),
        os.path.join(bundled, "assets", "penal_code.json"),
        os.path.join(bundled, "assets", "default_penal_code.json"),
    )
    for path in dict.fromkeys(paths):
        try:
            with open(path, encoding="utf-8-sig") as fh:
                raw = json.load(fh)
        except (OSError, ValueError, RecursionError):
            continue
        entries = raw.get("charges", []) if isinstance(raw, dict) else raw
        if not isinstance(entries, list):
            continue
        items = []
        for index, entry in enumerate(entries, 1):
            if not isinstance(entry, dict):
                continue
            if for_import:
                validate_charge(entry, index)
            zh = _charge_text(entry.get("zh"))
            en = _charge_text(entry.get("en"))
            code = _charge_text(entry.get("code"))
            if zh or en:
                item = {"zh": zh, "en": en, "code": code}
                if entry.get("volume"):
                    item["volume"] = _charge_text(entry["volume"])
                items.append(item)
        if items:
            if custom_path is None:
                _PENAL_CACHE = items
            return items
    return []


def _charge_text(value):
    return INVALID_XML.sub("�", str(value or "")).strip()


def charge_citation(entry: dict) -> str:
    code = entry.get("code") or ""
    volume = entry.get("volume") or ""
    return f"{volume} {code}" if volume and code else code


def charge_label(entry: dict) -> str:
    """条目在文档里显示的文字：中文罪名（条款号）。"""
    zh = entry.get("zh") or entry.get("en") or ""
    code = charge_citation(entry)
    return f"{zh} · {code}" if code else zh


# ---------------------------------------------------------------- 常量与字段

DEPARTMENTS = list(DEFAULT.departments)
_DEPT_BY_EN = {en: f"{zh} {en}" for zh, en in DEPARTMENT_PAIRS}

TITLE = DEFAULT.name_en.upper()
SUBTITLE = "CRIME / INCIDENT REPORT"
KICKER = "REPORT GENERATOR"
EMPTY = "—"
SUSPECT_TITLE = "SUSPECTS"

# 页面最底层的徽章水印：实时预览、PNG、PDF、DOCX 四处同源。
# 默认值只在本轮数据没带 "badge_watermark" 时生效；app 里「06 水印」旁的
# 「添加图片水印」勾选项会写入 data["badge_watermark"]。
BADGE_WATERMARK = False
BADGE_ALPHA = 0.20  # 底图水印的不透明度


def _badge_on(data: dict) -> bool:
    """页面底层的徽章水印是否启用，取 data["badge_watermark"]，缺省回落到 BADGE_WATERMARK。"""
    value = data.get("badge_watermark", BADGE_WATERMARK)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "是", "勾选")
    return bool(value)

# 英文标题 → 中文，用于中英双语排版
ZH_LABELS = {
    "DEPARTMENT / COMMAND": "部门 / 指挥单位",
    "DR NUMBER": "案件编号",
    "CRIME / INCIDENT TYPE": "案件类别",
    "DATE / TIME OF OCCURRENCE": "事发时间",
    "DATE / TIME OF REPORT": "报告时间",
    "LOCATION / ADDRESS": "事发地点",
    "AREA / DIVISION": "辖区 / 分区",
    "REPORTING OFFICER": "涉案警员",
    "SERIAL NUMBER": "警号",
    "VICTIM / REPORTING PARTY": "报案人 / 受害人",
    "WITNESS": "目击者",
    "SUSPECTS": "涉案嫌疑人",
    "NO.": "序号",
    "NAME": "姓名",
    "DOB": "出生日期",
    "SEX": "性别",
    "CHARGES / STATUS": "罪名 / 状态",
    "PROPERTY / VEHICLE INVOLVED": "涉案财物 / 车辆",
    "NARRATIVE": "案情经过",
    "DISPOSITION / FOLLOW-UP ACTION": "处置 / 后续建议",
    "REPORTING OFFICER SIGNATURE": "涉案警员签字",
    "REVIEWING SUPERVISOR": "审核警司",
}


def zh_of(label: str, field=None) -> str:
    if field == "case_no":
        return "案件编号"
    return ZH_LABELS.get(label, "")


def bi_plain(label: str, field=None) -> str:
    """纯文本用：中文 - ENGLISH"""
    zh = zh_of(label, field)
    return f"{zh} - {label}" if zh else label


# 性别：界面下拉给的是「男 male / 女 female」，导出统一成 male / female
SEX_CHOICES = {"male": "男 male", "female": "女 female"}
SEX_ZH = {"male": "男", "female": "女"}
SEX_EN = {"male": "Male", "female": "Female"}


def sex_key(raw) -> str:
    """将支持的性别标记归一成 male / female。"""
    text = " ".join(str(raw or "").lower().split())
    if text in ("female", "f", "famale", "女", "女 female"):
        return "female"
    if text in ("male", "m", "男", "男 male"):
        return "male"
    return ""


def sex_short(raw) -> str:
    """中文短标注：男 / 女。"""
    return SEX_ZH.get(sex_key(raw), "")

# (左标签, 左字段, 右标签, 右字段)
PAIR_ROWS = [
    ("DR NUMBER", "case_no", "CRIME / INCIDENT TYPE", "crime_type"),
    ("DATE / TIME OF OCCURRENCE", "incident_dt", "DATE / TIME OF REPORT", "report_dt"),
    ("LOCATION / ADDRESS", "location", "AREA / DIVISION", "area"),
    ("REPORTING OFFICER", "officer_name", "SERIAL NUMBER", "officer_serial"),
    ("VICTIM / REPORTING PARTY", "victim", "WITNESS", "witness"),
]

TEXT_BLOCKS = [
    ("PROPERTY / VEHICLE INVOLVED", "property_info"),
    ("NARRATIVE", "narrative"),
    ("DISPOSITION / FOLLOW-UP ACTION", "disposition"),
]

BORDER = "#C9D2DC"
MUTED = "#5B6B7C"
INK = "#10243B"
WHITE = "#FFFFFF"

FONT_CANDIDATES = {
    "regular": ["msyh.ttc", "simsun.ttc", "simhei.ttf", "arial.ttf"],
    "bold": ["msyhbd.ttc", "simhei.ttf", "arialbd.ttf", "arial.ttf"],
}


def _font_dir() -> str:
    return os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")


def _font_file(bold: bool = False) -> str:
    for name in FONT_CANDIDATES["bold" if bold else "regular"]:
        path = os.path.join(_font_dir(), name)
        if os.path.exists(path):
            return path
    return ""


DATE_KEYS = ("incident_dt", "report_dt")


def _fmt_dt(text: str) -> str:
    """把各种写法的日期统一成 MM/DD/YYYY（带时间时 MM/DD/YYYY HH:MM）。"""
    raw = str(text or "").strip()
    if not raw:
        return ""
    for fmt in ("%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M", "%m/%d/%Y %H:%M", "%m-%d-%Y %H:%M"):
        try:
            return datetime.strptime(raw, fmt).strftime("%m/%d/%Y %H:%M")
        except ValueError:
            continue
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%m-%d-%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(raw, fmt).strftime("%m/%d/%Y")
        except ValueError:
            continue
    return raw


def _value(data: dict, key: str) -> str:
    raw = data.get(key, "")
    text = str(raw).strip() if raw is not None else ""
    if key in DATE_KEYS:
        text = _fmt_dt(text)
    return text if text else EMPTY


def officer_signatures(data: dict) -> str:
    """只签原始姓名，跳过仅填警号的记录，兼容旧表单缓存的首人签名。"""
    if data.get("officers"):
        names = [str(item.get("name") or "").strip() for item in data["officers"]]
    else:
        raw = str(data.get("officer_name") or "").strip()
        # 旧表单把性别附在显示名后，仅有警号时也会附在占位符后。
        markers = {EMPTY, f"{EMPTY}（男）", f"{EMPTY}（女）"}
        names = [part.strip() for part in re.split("[；;、/]", raw)
                 if part.strip() and part.strip() not in markers]
        signer = str(data.get("officer_signer") or "").strip()
        # 只有缓存的首位签名能确认性别后缀，其他姓名中的括号原样保留。
        if signer and signer not in markers:
            if not raw:
                return signer
            if names and names[0] in (f"{signer}（男）", f"{signer}（女）"):
                names[0] = signer
    return ", ".join(name.strip() for name in names if name.strip() not in ("", EMPTY)) or EMPTY


def officer_rows(officers: list) -> list:
    """按原顺序配对，避免两列分别换行后姓名与警号错位。"""
    rows = []
    for officer in officers:
        name = str(officer.get("name") or "").strip()
        serial = str(officer.get("serial") or "").strip()
        if not name and not serial:
            continue
        sex = sex_short(officer.get("sex"))
        display = name or EMPTY
        rows.append((f"{display}（{sex}）" if sex else display, serial or EMPTY))
    return rows


def _legacy_officer_rows(data: dict) -> list:
    # 旧版只保存分号连接的两列，保留空位及较长一列的尾项。
    names = re.split("[；;]", _value(data, "officer_name"))
    serials = re.split("[；;]", _value(data, "officer_serial"))
    return [(name.strip() or EMPTY, serial.strip() or EMPTY)
            for name, serial in zip_longest(names, serials, fillvalue="")]


def _field_rows(data: dict) -> list:
    """预览及所有导出格式共用同一组字段行，每名警员独占一行。"""
    profile = data.get("institution", DEFAULT)
    rows = []
    for left_label, left_key, right_label, right_key in PAIR_ROWS:
        if left_key == "case_no":
            left_label = profile.case_label
        if left_key == "officer_name":
            for name, serial in officer_rows(data.get("officers") or []) or _legacy_officer_rows(data):
                rows.append((left_label, left_key, name, right_label, serial))
        else:
            rows.append((left_label, left_key, _value(data, left_key),
                         right_label, _value(data, right_key)))
    return rows


def _department(data: dict) -> str:
    profile = data.get("institution", DEFAULT)
    dept = str(data.get("department", "") or "").strip()
    if not dept:
        return profile.departments[0]
    if profile != DEFAULT or dept in DEPARTMENTS:
        return dept
    return _DEPT_BY_EN.get(dept, dept)


def _stamp(data: dict) -> str:
    stamp = _fmt_dt(data.get("generated_at", ""))
    return stamp or datetime.now().strftime("%m/%d/%Y %H:%M")


def _suspects(data: dict) -> list:
    out = []
    for item in data.get("suspects") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "") or "").strip()
        dob = _fmt_dt(str(item.get("dob", "") or "").strip())
        sex = sex_key(item.get("sex"))
        charges = _charge_text(item.get("charges"))
        lines = [text for value in (item.get("charges_list") or []) if (text := _charge_text(value))]
        if not lines and charges:
            lines = [part.strip() for part in re.split(r"[；;\n]", charges) if part.strip()]
        numbered = [f"{idx}. {text}" for idx, text in enumerate(lines, 1)]
        if name or dob or sex or charges or lines:
            out.append({
                "name": name,
                "sex": sex,
                "dob": dob,
                "charges": "；".join(lines) if lines else charges,
                "charges_lines": numbered,
            })
    return out


def _safe_name(text: str, fallback: str = "LSPD Report") -> str:
    name = str(text or "").strip() or fallback
    for ch in '\\/:*?"<>|\n\r\t':
        name = name.replace(ch, "_")
    return name[:80]


def _pick_logo(logo_path: str, size: int) -> str:
    """优先使用同目录下按尺寸预处理过的徽章，控制导出文件体积。"""
    if not logo_path or not os.path.exists(logo_path):
        return logo_path
    folder, filename = os.path.split(logo_path)
    if filename not in ("seal.png", "lspd-brand.png"):
        return logo_path
    candidate = os.path.join(folder, f"seal_{size}.png")
    return candidate if os.path.exists(candidate) else logo_path


# ---------------------------------------------------------------- 纯文本 (TXT)

def _display_width(text: str) -> int:
    return sum(2 if ord(ch) > 127 else 1 for ch in text)


def _wrap_width(text: str, width: int) -> list:
    """按词折行，超长单词（或中文段落）再按字符硬断。"""
    out = []
    for para in str(text).splitlines():
        if not para.strip():
            out.append("")
            continue
        line = ""
        for word in para.split(" "):
            probe = word if not line else line + " " + word
            if _display_width(probe) <= width:
                line = probe
                continue
            if line:
                out.append(line)
                line = ""
            if _display_width(word) <= width:
                line = word
                continue
            chunk = ""
            for ch in word:
                if not chunk or _display_width(chunk + ch) <= width:
                    chunk += ch
                else:
                    out.append(chunk)
                    chunk = ch
            line = chunk
        if line:
            out.append(line)
    return out or [""]


def build_text(data: dict) -> str:
    profile = data.get("institution", DEFAULT)
    width = 74
    line = "=" * width
    dash = "-" * width

    out = [
        f"{profile.name_cn} / {profile.name_en.upper()}",
        "刑事案件 / 事件报告 · CRIME / INCIDENT REPORT",
        line,
        bi_plain("DEPARTMENT / COMMAND"),
        "    " + _department(data),
        "",
    ]
    for left_label, left_key, left_value, right_label, right_value in _field_rows(data):
        for label, key, value in ((left_label, left_key, left_value), (right_label, None, right_value)):
            out.append(bi_plain(label, key))
            out.extend("    " + ln for ln in _wrap_width(value, width - 4))

    out.append("")
    out.append(bi_plain(SUSPECT_TITLE))
    out.append(dash)
    suspects = _suspects(data)
    if suspects:
        for idx, person in enumerate(suspects, 1):
            out.append(f"#{idx}  {person['name'] or 'UNKNOWN'}")
            if person["sex"]:
                out.append(f"    {zh_of('SEX')} - SEX: {SEX_EN[person['sex']]}")
            if person["dob"]:
                out.append(f"    {zh_of('DOB')} - DOB: {person['dob']}")
            if person["charges"]:
                out.extend(
                    "    " + ln
                    for ln in _wrap_width(
                        f"{zh_of('CHARGES / STATUS')} - CHARGES / STATUS: "
                        + person["charges"],
                        width - 4,
                    )
                )
    else:
        out.append("未确认嫌疑人 / No suspect identified.")

    for title, key in TEXT_BLOCKS:
        out.append("")
        out.append(bi_plain(title))
        out.append(dash)
        out.extend(_wrap_width(_value(data, key), width))

    out.append("")
    out.append(dash)
    out.append("涉案警员签字 - REPORTING OFFICER SIGNATURE:")
    out.extend(_wrap_width(officer_signatures(data), width))
    out.append("______________________")
    out.append(f"Generated: {_stamp(data)}  |  {profile.footer}")
    return "\n".join(out) + "\n"


def export_txt(path: str, data: dict, logo_path: str = None) -> str:
    with open(path, "w", encoding="utf-8-sig") as fh:
        fh.write(build_text(data))
    return path


# ---------------------------------------------------------------- PDF

_PDF_FONTS = {}


def _pdf_fonts() -> dict:
    if _PDF_FONTS:
        return _PDF_FONTS
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    def pick(names, alias, fallback):
        for name in names:
            path = os.path.join(_font_dir(), name)
            if not os.path.exists(path):
                continue
            try:
                pdfmetrics.registerFont(TTFont(alias, path, subfontIndex=0))
                return alias
            except Exception:
                continue
        return fallback

    _PDF_FONTS["regular"] = pick(FONT_CANDIDATES["regular"], "LSPDRegular", "Helvetica")
    _PDF_FONTS["bold"] = pick(FONT_CANDIDATES["bold"], "LSPDBold", "Helvetica-Bold")
    return _PDF_FONTS


def export_pdf(path: str, data: dict, logo_path: str = None) -> str:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        BaseDocTemplate,
        Frame,
        Image,
        KeepTogether,
        PageTemplate,
        Paragraph,
        Spacer,
        Table,
        TableStyle,
    )

    fonts = _pdf_fonts()
    profile = data.get("institution", DEFAULT)
    logo_path = _pick_logo(logo_path, 400)
    palette = profile.palette
    navy = colors.HexColor(palette.primary)
    gold = colors.HexColor(palette.accent)
    header_text = "#C9D6E4" if palette is POLICE_PALETTE else palette.selection
    border = colors.HexColor(BORDER)
    muted = colors.HexColor(MUTED)
    ink = colors.HexColor(INK)
    light_soft = colors.Color(*colors.HexColor(palette.tint).rgb(), alpha=0.72)

    page_w, page_h = A4
    margin_x, margin_y = 18 * mm, 16 * mm
    content_w = page_w - 2 * margin_x

    st_title = ParagraphStyle("t", fontName=fonts["bold"], fontSize=15, leading=18, textColor=navy, alignment=TA_CENTER)
    st_sub = ParagraphStyle("s", fontName=fonts["bold"], fontSize=9, leading=12, textColor=muted, alignment=TA_CENTER, spaceBefore=3)
    st_kicker = ParagraphStyle("k", fontName=fonts["regular"], fontSize=6.6, leading=9, textColor=gold, alignment=TA_CENTER, spaceBefore=2)
    st_label = ParagraphStyle("l", fontName=fonts["bold"], fontSize=7.0, leading=9.2, textColor=muted)
    st_value = ParagraphStyle("v", fontName=fonts["regular"], fontSize=8.8, leading=12, textColor=ink)
    st_dr_label = ParagraphStyle("dl", fontName=fonts["bold"], fontSize=6.4, leading=8, textColor=muted)
    st_dr_value = ParagraphStyle("dv", fontName=fonts["bold"], fontSize=10.5, leading=13, textColor=navy)
    st_head = ParagraphStyle("h", fontName=fonts["bold"], fontSize=7.6, leading=10, textColor=colors.white)
    st_th = ParagraphStyle("th", fontName=fonts["bold"], fontSize=7.0, leading=9.2, textColor=muted)
    st_td = ParagraphStyle("td", fontName=fonts["regular"], fontSize=8.4, leading=11.5, textColor=ink)
    st_body = ParagraphStyle("b", fontName=fonts["regular"], fontSize=8.8, leading=13.5, textColor=ink)
    st_dept = ParagraphStyle("d", fontName=fonts["bold"], fontSize=9, leading=12, textColor=colors.white)
    st_sign = ParagraphStyle("sg", fontName=fonts["regular"], fontSize=7.4, leading=10, textColor=muted)

    def esc(text):
        return escape(str(text)).replace("\n", "<br/>")

    def bi_para(text, style, size_en, field=None):
        """中文在上、英文在下的小标题；没有中文时原样输出。"""
        zh = zh_of(text, field)
        if not zh:
            return Paragraph(esc(text), style)
        return Paragraph(f'{esc(zh)}<br/><font size="{size_en}">{esc(text)}</font>', style)

    def head_para(text):
        """深蓝条上的中英双语标题。"""
        zh = zh_of(text)
        body = f'{esc(zh)}<font size="6.2" color="{header_text}">  {esc(text)}</font>' if zh else esc(text)
        return Paragraph(body, st_head)

    story = []

    # 抬头：徽章 + 局名 + DR 号
    dr_cell = Table(
        [
            [bi_para(profile.case_label, st_dr_label, 5.4, "case_no")],
            [Paragraph(esc(_value(data, "case_no")), st_dr_value)],
        ],
        colWidths=[34 * mm],
    )
    dr_cell.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), light_soft),
                ("BOX", (0, 0), (-1, -1), 0.6, border),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ("TOPPADDING", (0, 0), (0, 0), 6),
                ("BOTTOMPADDING", (0, -1), (-1, -1), 6),
                ("TOPPADDING", (0, 1), (-1, 1), 1),
            ]
        )
    )

    head_cells = [
        [Paragraph(esc(profile.name_en.upper()), st_title)],
        [Paragraph(esc(SUBTITLE), st_sub)],
        [Paragraph(esc(KICKER), st_kicker)],
    ]
    center = Table(head_cells, colWidths=[110 * mm])
    center.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))

    logo_flow = ""
    if logo_path and os.path.exists(logo_path):
        logo_flow = Image(logo_path, width=26 * mm, height=26 * mm)

    header = Table([[logo_flow, center, dr_cell]], colWidths=[29 * mm, 110 * mm, 35 * mm])
    header.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ALIGN", (0, 0), (0, 0), "LEFT"),
                ("ALIGN", (2, 0), (2, 0), "RIGHT"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    story.append(header)
    story.append(Spacer(1, 6 * mm))

    rule = Table([[""]], colWidths=[content_w], rowHeights=[1.6])
    rule.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), navy)]))
    story.append(rule)
    story.append(Spacer(1, 1.2 * mm))
    rule2 = Table([[""]], colWidths=[content_w], rowHeights=[0.7])
    rule2.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), gold)]))
    story.append(rule2)
    story.append(Spacer(1, 4 * mm))

    # 部门条
    dept_bar = Table(
        [[Paragraph(f'{esc(zh_of("DEPARTMENT / COMMAND"))}'
                    f'<font size="6.4" color="{header_text}">  DEPARTMENT / COMMAND</font>'
                    f'&nbsp;&nbsp;&nbsp;{esc(_department(data))}', st_dept)]],
        colWidths=[content_w],
    )
    dept_bar.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), navy),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(dept_bar)
    story.append(Spacer(1, 4 * mm))

    # 字段表
    rows = []
    for left_label, left_key, left_value, right_label, right_value in _field_rows(data):
        rows.append(
            [
                bi_para(left_label, st_label, 5.2, left_key),
                Paragraph(esc(left_value), st_value),
                bi_para(right_label, st_label, 5.2),
                Paragraph(esc(right_value), st_value),
            ]
        )
    field_table = Table(rows, colWidths=[27 * mm, 60 * mm, 27 * mm, 60 * mm], repeatRows=0)
    field_table.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.5, border),
                ("BACKGROUND", (0, 0), (0, -1), light_soft),
                ("BACKGROUND", (2, 0), (2, -1), light_soft),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(field_table)
    story.append(Spacer(1, 4 * mm))

    # 涉案嫌疑人
    suspects = _suspects(data)
    suspect_rows = [
        [
            bi_para("NO.", st_th, 5.0),
            bi_para("NAME", st_th, 5.0),
            bi_para("SEX", st_th, 5.0),
            bi_para("DOB", st_th, 5.0),
            bi_para("CHARGES / STATUS", st_th, 5.0),
        ]
    ]
    if suspects:
        for idx, person in enumerate(suspects, 1):
            suspect_rows.append(
                [
                    Paragraph(str(idx), st_td),
                    Paragraph(esc(person["name"] or EMPTY), st_td),
                    Paragraph(esc(SEX_EN.get(person["sex"], EMPTY)), st_td),
                    Paragraph(esc(person["dob"] or EMPTY), st_td),
                    Paragraph("<br/>".join(esc(x) for x in (person["charges_lines"] or [EMPTY]))
                              or EMPTY, st_td),
                ]
            )
    else:
        suspect_rows.append(
            [
                Paragraph("No suspect identified", st_td),
                "",
                "",
                "",
                "",
            ]
        )
    suspects_table = Table(suspect_rows, colWidths=[10 * mm, 44 * mm, 22 * mm, 24 * mm, 74 * mm])
    suspect_styles = [
        ("BACKGROUND", (0, 0), (-1, 0), light_soft),
        ("GRID", (0, 0), (-1, -1), 0.5, border),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]
    if not suspects:
        suspect_styles.append(("SPAN", (0, 1), (-1, 1)))
    suspects_table.setStyle(TableStyle(suspect_styles))
    suspect_block = Table(
        [[head_para(SUSPECT_TITLE)], [suspects_table]],
        colWidths=[content_w],
    )
    suspect_block.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (0, 0), navy),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (0, 0), 4.5),
                ("BOTTOMPADDING", (0, 0), (0, 0), 4.5),
                ("LEFTPADDING", (0, 0), (0, 0), 7),
                ("TOPPADDING", (0, 1), (0, 1), 0),
                ("BOTTOMPADDING", (0, 1), (0, 1), 0),
            ]
        )
    )
    story.append(KeepTogether(suspect_block))
    story.append(Spacer(1, 4 * mm))

    # 长文本区
    # 正文允许在单元格内跨页，续页重复标题，避免标题单独留在页尾。
    for title, key in TEXT_BLOCKS:
        block = Table(
            [
                [head_para(title)],
                [Paragraph(esc(_value(data, key)), st_body)],
            ],
            colWidths=[content_w], repeatRows=1, splitInRow=1,
        )
        block.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (0, 0), navy),
                    ("VALIGN", (0, 1), (0, -1), "TOP"),
                    ("BOX", (0, 0), (-1, -1), 0.5, border),
                    ("LEFTPADDING", (0, 0), (-1, -1), 7),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                    ("TOPPADDING", (0, 0), (0, 0), 4.5),
                    ("BOTTOMPADDING", (0, 0), (0, 0), 4.5),
                    ("TOPPADDING", (0, 1), (0, 1), 6),
                    # 行距已留白，避免仅剩底部内边距时产生空白续页标题。
                    ("BOTTOMPADDING", (0, 1), (0, 1), 0),
                ]
            )
        )
        # 短处置意见尽量与签字同页，超长时仍可分段。
        block.keepWithNext = key == "disposition"
        block.spaceAfter = (1 if block.keepWithNext else 4) * mm
        story.append(block)

    # 签署：按填写顺序列出所有有姓名的警员
    story.append(Spacer(1, 3 * mm))
    story[-1].keepWithNext = True
    sign_name = ParagraphStyle("sgnm", fontName=fonts["regular"], fontSize=11,
                               leading=14, textColor=ink)
    sig_data = [
        [Paragraph(esc(officer_signatures(data)), sign_name)],
        [bi_para("REPORTING OFFICER SIGNATURE", st_sign, 5.8)],
    ]
    sig = Table(sig_data, colWidths=[content_w], splitByRow=0)
    sig.hAlign = "LEFT"
    sig.setStyle(
        TableStyle(
            [
                ("LINEBELOW", (0, 0), (0, 0), 0.6, muted),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    story.append(sig)

    doc = BaseDocTemplate(
        path,
        pagesize=A4,
        leftMargin=margin_x,
        rightMargin=margin_x,
        topMargin=margin_y,
        bottomMargin=margin_y,
        title=f"{profile.short} Report {_value(data, 'case_no')}",
        author=profile.name_en,
        subject=SUBTITLE,
    )
    frame = Frame(doc.leftMargin, doc.bottomMargin, doc.width, doc.height, id="main",
                  leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)

    footer_text = f"Generated {_stamp(data)}"
    tw_layer = None
    if str(data.get("watermark") or "").strip():
        tw_layer = _text_watermark_layer((1240, 1754), data.get("watermark"), 0.15)

    def on_page(canvas, doc_obj):
        canvas.saveState()
        # 背景徽章水印：居中、半透明、压在所有内容之下（data["badge_watermark"] 为假时不画）
        if _badge_on(data) and logo_path and os.path.exists(logo_path):
            # 透明度包在独立的图形状态里，避免叠加到后面的文字水印上
            canvas.saveState()
            try:
                wm = 150 * mm
                canvas.setFillAlpha(BADGE_ALPHA)
                canvas.setStrokeAlpha(BADGE_ALPHA)
                canvas.drawImage(
                    logo_path,
                    (page_w - wm) / 2,
                    (page_h - wm) / 2,
                    width=wm,
                    height=wm,
                    mask="auto",
                    preserveAspectRatio=True,
                )
            except Exception:
                pass
            finally:
                canvas.restoreState()
        # 斜向文字水印：整页平铺
        if tw_layer is not None:
            from reportlab.lib.utils import ImageReader

            try:
                canvas.drawImage(ImageReader(tw_layer), 0, 0, width=page_w, height=page_h, mask="auto")
            except Exception:
                pass
        canvas.setFillAlpha(1)
        canvas.setStrokeAlpha(1)
        y = doc_obj.bottomMargin - 5 * mm
        canvas.setStrokeColor(border)
        canvas.setLineWidth(0.5)
        canvas.line(doc_obj.leftMargin, y, page_w - doc_obj.rightMargin, y)
        canvas.setFont(fonts["regular"], 7)
        canvas.setFillColor(muted)
        baseline = y - 4 * mm
        stamp_left = (page_w - canvas.stringWidth(footer_text, fonts["regular"], 7)) / 2
        footer_width = canvas.stringWidth(profile.footer, fonts["regular"], 7)
        canvas.drawString(doc_obj.leftMargin, baseline, profile.footer)
        if doc_obj.leftMargin + footer_width + 2 * mm > stamp_left:
            baseline -= 3.5 * mm
        canvas.drawCentredString(page_w / 2, baseline, footer_text)
        canvas.drawRightString(page_w - doc_obj.rightMargin, baseline,
                               f"Page {canvas.getPageNumber()}")
        canvas.restoreState()

    doc.addPageTemplates([PageTemplate(id="page", frames=[frame], onPage=on_page)])
    doc.build(story)
    return path


# ---------------------------------------------------------------- PNG / 预览

_FONT_CACHE = {}


def _pil_font(size: int, bold: bool = False):
    from PIL import ImageFont

    path = _font_file(bold)
    key = (path, int(size), bool(bold))
    font = _FONT_CACHE.get(key)
    if font is not None:
        return font
    if path:
        font = ImageFont.truetype(path, size)
    else:
        font = ImageFont.load_default()
    if len(_FONT_CACHE) > 64:
        _FONT_CACHE.clear()
    _FONT_CACHE[key] = font
    return font


_WRAP_CACHE = {}


def _wrap_px(text: str, font, max_width: float) -> list:
    """按词断行；中文等无空格文本自动按字符断行（同一段落结果缓存，测量与绘制两遍共用）。"""
    text = str(text)
    key = (text, getattr(font, "path", ""), getattr(font, "size", 0), int(max_width))
    cached = _WRAP_CACHE.get(key)
    if cached is not None:
        return list(cached)
    lines = []
    for para in text.splitlines():
        if not para.strip():
            lines.append("")
            continue
        current = ""
        for word in para.split(" "):
            probe = word if not current else current + " " + word
            if font.getlength(probe) <= max_width:
                current = probe
                continue
            if current:
                lines.append(current)
                current = ""
            if font.getlength(word) <= max_width:
                current = word
                continue
            chunk = ""
            for ch in word:
                if not chunk or font.getlength(chunk + ch) <= max_width:
                    chunk += ch
                else:
                    lines.append(chunk)
                    chunk = ch
            current = chunk
        if current or not lines:
            lines.append(current)
    lines = lines or [""]
    if len(_WRAP_CACHE) > 600:
        _WRAP_CACHE.clear()
    _WRAP_CACHE[key] = lines
    return list(lines)


_WM_CACHE = {}


def _watermark_layer(logo_path: str, size: int, alpha: float = 0.25):
    """把徽章做成半透明水印图层（RGBA），用于页面最底层。按尺寸缓存，避免每次预览都重算。"""
    from PIL import Image

    if not logo_path or not os.path.exists(logo_path) or size < 40:
        return None
    key = (logo_path, int(size), round(float(alpha), 3))
    cached = _WM_CACHE.get(key)
    if cached is not None:
        return cached.copy()
    try:
        img = Image.open(logo_path).convert("RGBA")
    except Exception:
        return None
    side = max(img.width, img.height)
    if side != size:
        img = img.resize((size, int(img.height * size / side)), Image.LANCZOS)
        if img.width != size:
            pad = Image.new("RGBA", (size, img.height), (0, 0, 0, 0))
            pad.paste(img, ((size - img.width) // 2, 0), img)
            img = pad
    r, g, b, a = img.split()
    img.putalpha(a.point(lambda v: int(v * alpha)))
    if len(_WM_CACHE) > 8:
        _WM_CACHE.clear()
    _WM_CACHE[key] = img
    return img.copy()


_TW_CACHE = {}


def _text_watermark_layer(size_wh, text, alpha=0.18, angle=30, font_size=34):
    """斜向平铺的文字水印（WPS 那种稀疏斜字），返回整页大小 RGBA 层。"""
    from PIL import Image, ImageDraw, ImageFilter

    text = str(text or "").strip()
    W, H = int(size_wh[0]), int(size_wh[1])
    if not text or W < 80 or H < 80:
        return None
    key = (W, H, text, round(float(alpha), 3), int(angle), int(font_size))
    cached = _TW_CACHE.get(key)
    if cached is not None:
        return cached.copy()

    font = _pil_font(font_size)
    tw = int(font.getlength(text))
    stroke = 1
    pad = 24
    size = (max(20, tw + pad + 2 * stroke), int(font_size * 1.7) + 2 * stroke)
    tile = Image.new("RGBA", size, (0, 0, 0, 0))
    # 加粗不靠 stroke_width：Pillow 10.0 的回退字体是位图字体，画 stroke 会被直接忽略
    # （requirements 允许 pillow>=10.0）。改成先画成蒙版、再膨胀 1px，
    # TrueType、位图字体、任意 Pillow 版本的结果都一致。
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).text((12 + stroke, stroke), text, font=font, fill=255)
    mask = mask.filter(ImageFilter.MaxFilter(2 * stroke + 1))
    tile.paste((96, 112, 130, 255), (0, 0), mask)
    tile = tile.rotate(angle, expand=True, resample=Image.BICUBIC)

    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    step_x = tile.width + max(70, int(tile.width * 0.55))
    step_y = tile.height + max(80, int(tile.height * 1.15))
    row = 0
    yy = -tile.height
    while yy < H + step_y:
        xx = -tile.width + (row % 2) * (step_x // 2)
        while xx < W + step_x:
            layer.alpha_composite(tile, (xx, yy))
            xx += step_x
        yy += step_y
        row += 1
    r, g, b, a = layer.split()
    layer.putalpha(a.point(lambda v: int(v * alpha)))
    if len(_TW_CACHE) > 6:
        _TW_CACHE.clear()
    _TW_CACHE[key] = layer
    return layer.copy()


def _build_page_image(data: dict, logo_path: str = None):
    """渲染整页报告为 PIL 图像（200dpi，宽 1654），预览与 PNG 导出共用。"""
    from PIL import Image, ImageColor, ImageDraw

    profile = data.get("institution", DEFAULT)
    logo_path = _pick_logo(logo_path, 400)
    W = 1654
    H_MIN = 1240
    M = 96
    CW = W - 2 * M

    palette = profile.palette
    navy = ImageColor.getrgb(palette.primary)
    gold = ImageColor.getrgb(palette.accent)
    light = ImageColor.getrgb(palette.tint)
    header_text = ImageColor.getrgb("#C9D6E4" if palette is POLICE_PALETTE else palette.selection)
    border = (201, 210, 220)
    muted = (91, 107, 124)
    ink = (16, 36, 59)
    white = (255, 255, 255)

    f_title = _pil_font(38, True)
    f_sub = _pil_font(21, True)
    f_kick = _pil_font(15)
    f_label = _pil_font(16, True)
    f_value = _pil_font(20)
    f_dept = _pil_font(21, True)
    f_head = _pil_font(16, True)
    f_body = _pil_font(20)
    f_small = _pil_font(15)
    f_label_en = _pil_font(11)
    f_head_en = _pil_font(12)
    f_bar_en = _pil_font(13)

    holder = {"img": None}

    def label_fill(box, alpha=0.72):
        """给标签格铺半透明浅底：既能和内容区分，又不把底下水印完全遮死。"""
        from PIL import Image as _Image

        base = holder["img"]
        if base is None:
            return
        x0, y0, x1, y1 = [int(round(v)) for v in box]
        if x1 - x0 < 2 or y1 - y0 < 2:
            return
        patch = _Image.new("RGBA", (x1 - x0, y1 - y0), light + (int(255 * alpha),))
        base.paste(patch, (x0, y0), patch)

    def render(draw=None):
        y = M

        # 抬头
        seal_size = 206
        if logo_path and os.path.exists(logo_path):
            if draw is not None:
                seal = Image.open(logo_path).convert("RGBA").resize((seal_size, seal_size), Image.LANCZOS)
                holder["img"].paste(seal, (M, y + 4), seal)
        center_x = M + seal_size + 42
        center_w = W - M - 330 - center_x
        lines = _wrap_px(profile.name_en.upper(), f_title, center_w)
        ty = y + 12
        for ln in lines:
            if draw is not None:
                draw.text((center_x, ty), ln, font=f_title, fill=navy)
            ty += 46
        if draw is not None:
            draw.text((center_x, ty + 4), SUBTITLE, font=f_sub, fill=muted)
            draw.text((center_x, ty + 34), KICKER, font=f_kick, fill=gold)
        ty += 34 + 26

        # DR 号小卡
        dr_x = W - M - 320
        dr_lines = _wrap_px(_value(data, "case_no"), f_value, 280)[:3]
        dr_h = 74 + 30 * len(dr_lines) + 14
        if draw is not None:
            label_fill((dr_x, y + 6, dr_x + 320, y + 6 + dr_h))
            draw.rectangle([dr_x, y + 6, dr_x + 320, y + 6 + dr_h], fill=None, outline=border, width=2)
            draw.text((dr_x + 18, y + 18), zh_of(profile.case_label, "case_no"), font=f_label, fill=muted)
            draw.text((dr_x + 18, y + 38), profile.case_label, font=f_label_en, fill=muted)
            for i, ln in enumerate(dr_lines):
                draw.text((dr_x + 18, y + 62 + i * 30), ln, font=f_value, fill=navy)

        y = max(y + seal_size, y + 6 + dr_h) + 40

        # 双色分隔线
        if draw is not None:
            draw.rectangle([M, y, W - M, y + 5], fill=navy)
            draw.rectangle([M, y + 6, W - M, y + 8], fill=gold)
        y += 8 + 32

        # 部门条
        bar_h = 58
        if draw is not None:
            draw.rectangle([M, y, W - M, y + bar_h], fill=navy)
            draw.text((M + 18, y + 14), zh_of("DEPARTMENT / COMMAND"), font=f_dept, fill=white)
            en_x = M + 18 + f_dept.getlength(zh_of("DEPARTMENT / COMMAND")) + 14
            draw.text((en_x, y + 22), "DEPARTMENT / COMMAND", font=f_bar_en, fill=header_text)
            dept_x = en_x + f_bar_en.getlength("DEPARTMENT / COMMAND") + 24
            draw.text((dept_x, y + 15), _department(data), font=f_dept, fill=white)
        y += bar_h + 26

        # 字段表
        col_label, col_value = 250, (CW - 500) // 2
        x0 = M
        for left_label, left_key, left_value, right_label, right_value in _field_rows(data):
            l_lines = _wrap_px(left_value, f_value, col_value - 26)
            r_lines = _wrap_px(right_value, f_value, col_value - 26)
            body_lines = max(len(l_lines), len(r_lines))
            row_h = max(max(1, body_lines) * 30 + 40, 62)
            if draw is not None:
                label_fill((x0, y, x0 + col_label, y + row_h))
                label_fill((x0 + col_label + col_value, y, x0 + col_label + col_value + col_label, y + row_h))
                draw.rectangle([x0, y, x0 + col_label, y + row_h], fill=None)
                draw.rectangle([x0 + col_label, y, x0 + col_label + col_value, y + row_h], fill=None)
                draw.rectangle([x0 + col_label + col_value, y, x0 + col_label + col_value + col_label, y + row_h], fill=None)
                draw.rectangle([x0 + 2 * col_label + col_value, y, x0 + CW, y + row_h], fill=None)
                for xx in (x0, x0 + col_label, x0 + col_label + col_value, x0 + 2 * col_label + col_value, x0 + CW):
                    draw.line([xx, y, xx, y + row_h], fill=border, width=2)
                draw.line([x0, y, x0 + CW, y], fill=border, width=2)
                draw.line([x0, y + row_h, x0 + CW, y + row_h], fill=border, width=2)
                draw.text((x0 + 14, y + 9), zh_of(left_label, left_key), font=f_label, fill=muted)
                draw.text((x0 + 14, y + 31), left_label, font=f_label_en, fill=muted)
                for i, ln in enumerate(l_lines):
                    draw.text((x0 + col_label + 14, y + 12 + i * 30), ln, font=f_value, fill=ink)
                draw.text((x0 + col_label + col_value + 14, y + 9), zh_of(right_label), font=f_label, fill=muted)
                draw.text((x0 + col_label + col_value + 14, y + 31), right_label, font=f_label_en, fill=muted)
                for i, ln in enumerate(r_lines):
                    draw.text((x0 + 2 * col_label + col_value + 14, y + 12 + i * 30), ln, font=f_value, fill=ink)
            y += row_h
        y += 28

        # 涉案嫌疑人
        suspects = _suspects(data)
        head_h = 46
        if draw is not None:
            draw.rectangle([M, y, W - M, y + head_h], fill=navy)
            draw.text((M + 18, y + 7), zh_of(SUSPECT_TITLE), font=f_head, fill=white)
            en_x = M + 18 + f_head.getlength(zh_of(SUSPECT_TITLE)) + 12
            draw.text((en_x, y + 14), SUSPECT_TITLE, font=f_head_en, fill=header_text)
        y += head_h

        col_no, col_name, col_sex, col_dob = 70, 392, 112, 218
        col_charge = CW - col_no - col_name - col_sex - col_dob
        th_h = 58
        if draw is not None:
            label_fill((M, y, W - M, y + th_h))
            draw.rectangle([M, y, W - M, y + th_h], fill=None)
            draw.line([M, y, M + CW, y], fill=border, width=2)
            draw.line([M, y + th_h, M + CW, y + th_h], fill=border, width=2)
            for xx in (M, M + col_no, M + col_no + col_name,
                       M + col_no + col_name + col_sex,
                       M + col_no + col_name + col_sex + col_dob, M + CW):
                draw.line([xx, y, xx, y + th_h], fill=border, width=2)
            for hx, text in (
                (M + 12, "NO."),
                (M + col_no + 12, "NAME"),
                (M + col_no + col_name + 12, "SEX"),
                (M + col_no + col_name + col_sex + 12, "DOB"),
                (M + col_no + col_name + col_sex + col_dob + 12, "CHARGES / STATUS"),
            ):
                draw.text((hx, y + 8), zh_of(text), font=f_label, fill=muted)
                draw.text((hx, y + 30), text, font=f_label_en, fill=muted)
        y += th_h

        if suspects:
            for idx, person in enumerate(suspects, 1):
                name_lines = _wrap_px(person["name"] or EMPTY, f_value, col_name - 26)
                sex_text = SEX_EN.get(person["sex"], EMPTY)
                sex_lines = _wrap_px(sex_text, f_value, col_sex - 26)
                dob_lines = _wrap_px(person["dob"] or EMPTY, f_value, col_dob - 26)
                chg_lines = []
                for line in (person["charges_lines"] or [EMPTY]):
                    chg_lines.extend(_wrap_px(line, f_value, col_charge - 26))
                body_lines = max(len(name_lines), len(sex_lines), len(dob_lines), len(chg_lines))
                row_h = max(1, body_lines) * 30 + 36
                if draw is not None:
                    draw.rectangle([M, y, M + CW, y + row_h], fill=None)
                    draw.line([M, y, M + CW, y], fill=border, width=2)
                    draw.line([M, y + row_h, M + CW, y + row_h], fill=border, width=2)
                    for xx in (M, M + col_no, M + col_no + col_name,
                               M + col_no + col_name + col_sex,
                               M + col_no + col_name + col_sex + col_dob, M + CW):
                        draw.line([xx, y, xx, y + row_h], fill=border, width=2)
                    draw.text((M + 12, y + 10), str(idx), font=f_value, fill=muted)
                    for i, ln in enumerate(name_lines):
                        draw.text((M + col_no + 12, y + 10 + i * 30), ln, font=f_value, fill=ink)
                    for i, ln in enumerate(sex_lines):
                        draw.text((M + col_no + col_name + 12, y + 10 + i * 30), ln,
                                  font=f_value, fill=ink)
                    for i, ln in enumerate(dob_lines):
                        draw.text((M + col_no + col_name + col_sex + 12, y + 10 + i * 30), ln,
                                  font=f_value, fill=ink)
                    for i, ln in enumerate(chg_lines):
                        draw.text((M + col_no + col_name + col_sex + col_dob + 12, y + 10 + i * 30), ln,
                                  font=f_value, fill=ink)
                y += row_h
        else:
            row_h = 62
            if draw is not None:
                draw.rectangle([M, y, M + CW, y + row_h], fill=None)
                draw.line([M, y, M + CW, y], fill=border, width=2)
                draw.line([M, y + row_h, M + CW, y + row_h], fill=border, width=2)
                for xx in (M, M + CW):
                    draw.line([xx, y, xx, y + row_h], fill=border, width=2)
                draw.text((M + 12, y + 18), "未确认嫌疑人 / No suspect identified", font=f_value, fill=muted)
            y += row_h
        y += 28

        # 长文本区
        for title, key in TEXT_BLOCKS:
            body_lines = _wrap_px(_value(data, key), f_body, CW - 40)
            body_h = len(body_lines) * 32 + 34
            if draw is not None:
                draw.rectangle([M, y, W - M, y + head_h], fill=navy)
                draw.text((M + 18, y + 7), zh_of(title), font=f_head, fill=white)
                en_x = M + 18 + f_head.getlength(zh_of(title)) + 12
                draw.text((en_x, y + 14), title, font=f_head_en, fill=header_text)
                draw.rectangle([M, y + head_h, W - M, y + head_h + body_h], fill=None, outline=border, width=2)
                for i, ln in enumerate(body_lines):
                    draw.text((M + 20, y + head_h + 18 + i * 32), ln, font=f_body, fill=ink)
            y += head_h + body_h + 24

        # 签署：按填写顺序列出所有有姓名的警员
        sig_w = CW
        sign_lines = _wrap_px(officer_signatures(data), f_body, sig_w)
        if draw is not None:
            for i, line in enumerate(sign_lines):
                draw.text((M, y + i * 30), line, font=f_body, fill=ink)
        y += 26 + (len(sign_lines) - 1) * 30
        if draw is not None:
            draw.line([M, y, M + sig_w, y], fill=muted, width=2)
            draw.text((M, y + 8), zh_of("REPORTING OFFICER SIGNATURE"), font=f_small, fill=muted)
            draw.text((M, y + 28), "REPORTING OFFICER SIGNATURE", font=f_label_en, fill=muted)
        y += 78

        # 页脚
        footer_y = max(y, H_MIN - M - 40)
        if draw is not None:
            draw.line([M, footer_y, W - M, footer_y], fill=border, width=2)
            draw.text((M, footer_y + 14), profile.footer,
                      font=f_small, fill=muted)
            txt = f"Generated {_stamp(data)}"
            draw.text((W - M - f_small.getlength(txt), footer_y + 14), txt, font=f_small, fill=muted)
        return footer_y + 60

    bottom = render(None)
    canvas_h = max(H_MIN, bottom + M)

    img = Image.new("RGB", (W, canvas_h), white)
    wm = _watermark_layer(logo_path, int(W * 0.66), BADGE_ALPHA) if _badge_on(data) else None
    if wm is not None:
        img.paste(wm, ((W - wm.width) // 2, (canvas_h - wm.height) // 2), wm)
    twm = _text_watermark_layer((W, canvas_h), data.get("watermark"), 0.15)
    if twm is not None:
        img.paste(twm, (0, 0), twm)
    holder["img"] = img
    draw = ImageDraw.Draw(img)
    render(draw)
    return img


def export_png(path: str, data: dict, logo_path: str = None) -> str:
    img = _build_page_image(data, logo_path)
    img.save(path, "PNG", dpi=(200, 200))
    return path


def preview_image(data: dict, logo_path: str = None, width: int = 760, *, max_pixels: int | None = None):
    """按目标宽度和可选像素上限缩放后的整页预览图（PIL Image）。"""
    from PIL import Image

    if max_pixels is not None and max_pixels < 1:
        raise ValueError("max_pixels must be positive")
    page = _build_page_image(data, logo_path)
    width = max(320, int(width))
    if max_pixels is not None:
        width = min(width, max_pixels, max(1, isqrt(max_pixels * page.width // page.height)))
    height = max(1, page.height * width // page.width)
    if max_pixels is not None:
        height = min(height, max_pixels // width)
    if page.width >= width * 2:
        page = page.reduce(2)          # 先整数倍缩，再做高质量插值，快且不糊
    return page.resize((width, height), Image.LANCZOS)


# ---------------------------------------------------------------- DOCX

def export_docx(path: str, data: dict, logo_path: str = None) -> str:
    from docx import Document
    from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    def rgb(hex_str):
        hex_str = hex_str.lstrip("#")
        return RGBColor(int(hex_str[0:2], 16), int(hex_str[2:4], 16), int(hex_str[4:6], 16))

    def shade(cell, color):
        tc_pr = cell._tc.get_or_add_tcPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:color"), "auto")
        shd.set(qn("w:fill"), color.lstrip("#"))
        tc_pr.append(shd)

    def cell_borders(cell, color=BORDER, size="6"):
        tc_pr = cell._tc.get_or_add_tcPr()
        borders = OxmlElement("w:tcBorders")
        for edge in ("top", "left", "bottom", "right"):
            el = OxmlElement(f"w:{edge}")
            el.set(qn("w:val"), "single")
            el.set(qn("w:sz"), size)
            el.set(qn("w:space"), "0")
            el.set(qn("w:color"), color.lstrip("#"))
            borders.append(el)
        tc_pr.append(borders)

    def style_run(run, size=9.5, bold=False, color=INK, font="Times New Roman"):
        run.font.size = Pt(size)
        run.font.bold = bold
        run.font.color.rgb = rgb(color)
        run.font.name = font
        run._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")

    def write_cell(cell, text, size=9.5, bold=False, color=INK, font="Times New Roman", align=None):
        cell.text = ""
        para = cell.paragraphs[0]
        if align is not None:
            para.alignment = align
        lines = str(text).split("\n")
        for idx, line in enumerate(lines):
            run = para.add_run(line)
            style_run(run, size, bold, color, font)
            if idx != len(lines) - 1:
                run.add_break()

    def write_bi_cell(cell, text, zh_size=7.4, en_size=5.8, zh_color=MUTED,
                      en_color=MUTED, en_bold=False, field=None):
        """单元格内两行：中文在上、英文在下。"""
        cell.text = ""
        p1 = cell.paragraphs[0]
        p1.paragraph_format.space_before = Pt(0)
        p1.paragraph_format.space_after = Pt(0)
        zh = zh_of(text, field)
        style_run(p1.add_run(zh or text), zh_size, True, zh_color, "Arial")
        if zh:
            p2 = cell.add_paragraph()
            p2.paragraph_format.space_before = Pt(0)
            p2.paragraph_format.space_after = Pt(0)
            style_run(p2.add_run(text), en_size, en_bold, en_color, "Arial")

    def no_borders(table):
        tbl_pr = table._tbl.tblPr
        borders = OxmlElement("w:tblBorders")
        for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
            el = OxmlElement(f"w:{edge}")
            el.set(qn("w:val"), "none")
            el.set(qn("w:sz"), "0")
            borders.append(el)
        tbl_pr.append(borders)

    def keep_row_height(row, cm):
        tr_pr = row._tr.get_or_add_trPr()
        h = OxmlElement("w:trHeight")
        h.set(qn("w:val"), str(int(cm * 567)))
        h.set(qn("w:hRule"), "atLeast")
        tr_pr.append(h)

    def fix_layout(table, widths_cm):
        """固定列宽，避免 Word 自动均分导致标题折行。"""
        table.autofit = False
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        for idx, width in enumerate(widths_cm):
            table.columns[idx].width = Cm(width)
        for row in table.rows:
            for idx, cell in enumerate(row.cells):
                cell.width = Cm(widths_cm[idx])

    doc = Document()
    profile = data.get("institution", DEFAULT)
    palette = profile.palette
    label_fill = "#F1F5FA" if palette is POLICE_PALETTE else palette.tint
    header_text = "#C9D6E4" if palette is POLICE_PALETTE else palette.selection
    logo_path = _pick_logo(logo_path, 400)
    section = doc.sections[0]
    section.page_width = Cm(21)
    section.page_height = Cm(29.7)
    section.left_margin = Cm(1.9)
    section.right_margin = Cm(1.9)
    section.top_margin = Cm(1.7)
    section.bottom_margin = Cm(1.7)
    content_w = 21 - 3.8

    normal = doc.styles["Normal"]
    normal.font.name = "Times New Roman"
    normal.font.size = Pt(9.5)
    try:
        normal.element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "Microsoft YaHei")
    except Exception:
        pass

    def add_watermark(target_cm=14.0, alpha=0.25):
        """页眉里放一张固定在页面正中的浮动图（behindDoc），当作整页背景水印。"""
        if not logo_path or not os.path.exists(logo_path):
            return
        import tempfile

        from docx.oxml import parse_xml
        from docx.oxml.ns import nsdecls

        wm = _watermark_layer(logo_path, 900, alpha)
        if wm is None:
            return
        hdr = section.header
        hdr.is_linked_to_previous = False
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(suffix=".png")
            os.close(fd)
            wm.save(tmp)
            # 关系必须挂在页眉部件上，否则 Word 找不到 rId，会把图片丢弃
            rid, _part = hdr.part.get_or_add_image(tmp)
        except Exception:
            return
        finally:
            if tmp and os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        cx = int(target_cm / 2.54 * 914400)
        xml = (
            f'<w:p {nsdecls("w", "wp", "a", "pic", "r")}>'
            '<w:pPr><w:spacing w:before="0" w:after="0" w:line="1" w:lineRule="exact"/></w:pPr>'
            '<w:r><w:drawing>'
            '<wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" '
            'relativeHeight="1" behindDoc="1" locked="0" layoutInCell="1" allowOverlap="1">'
            '<wp:simplePos x="0" y="0"/>'
            '<wp:positionH relativeFrom="page"><wp:align>center</wp:align></wp:positionH>'
            '<wp:positionV relativeFrom="page"><wp:align>center</wp:align></wp:positionV>'
            f'<wp:extent cx="{cx}" cy="{cx}"/>'
            '<wp:effectExtent l="0" t="0" r="0" b="0"/>'
            '<wp:wrapNone/>'
            '<wp:docPr id="9001" name="LSPD Watermark"/>'
            '<wp:cNvGraphicFramePr/>'
            '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            '<pic:pic><pic:nvPicPr><pic:cNvPr id="0" name="watermark.png"/><pic:cNvPicPr/></pic:nvPicPr>'
            f'<pic:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
            f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cx}"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
            '</pic:pic></a:graphicData></a:graphic>'
            '</wp:anchor></w:drawing></w:r></w:p>'
        )
        try:
            hdr_el = hdr._element
            for child in list(hdr_el):
                if child.tag == qn("w:p"):
                    hdr_el.remove(child)
            hdr_el.append(parse_xml(xml))
            section.header_distance = Cm(0.75)
        except Exception:
            pass

    if _badge_on(data):
        add_watermark(alpha=BADGE_ALPHA)

    def add_text_watermark(text):
        """斜向文字水印：整页平铺的透明文字图，anchor 在页面左上角铺满一页。"""
        text = str(text or "").strip()
        if not text:
            return
        import tempfile

        from docx.oxml import parse_xml
        from docx.oxml.ns import nsdecls

        layer = _text_watermark_layer((1240, 1754), text, 0.15)
        if layer is None:
            return
        hdr = section.header
        hdr.is_linked_to_previous = False
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(suffix=".png")
            os.close(fd)
            layer.save(tmp)
            rid, _part = hdr.part.get_or_add_image(tmp)
        except Exception:
            return
        finally:
            if tmp and os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        cx = int(21.0 / 2.54 * 914400)
        cy = int(29.7 / 2.54 * 914400)
        xml = (
            f'<w:p {nsdecls("w", "wp", "a", "pic", "r")}>'
            '<w:pPr><w:spacing w:before="0" w:after="0" w:line="1" w:lineRule="exact"/></w:pPr>'
            '<w:r><w:drawing>'
            '<wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" '
            'relativeHeight="0" behindDoc="1" locked="0" layoutInCell="1" allowOverlap="1">'
            '<wp:simplePos x="0" y="0"/>'
            '<wp:positionH relativeFrom="page"><wp:align>left</wp:align></wp:positionH>'
            '<wp:positionV relativeFrom="page"><wp:align>top</wp:align></wp:positionV>'
            f'<wp:extent cx="{cx}" cy="{cy}"/>'
            '<wp:effectExtent l="0" t="0" r="0" b="0"/>'
            '<wp:wrapNone/>'
            '<wp:docPr id="9002" name="LSPD Text Watermark"/>'
            '<wp:cNvGraphicFramePr/>'
            '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            '<pic:pic><pic:nvPicPr><pic:cNvPr id="0" name="text_watermark.png"/><pic:cNvPicPr/></pic:nvPicPr>'
            f'<pic:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
            f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
            '</pic:pic></a:graphicData></a:graphic>'
            '</wp:anchor></w:drawing></w:r></w:p>'
        )
        try:
            hdr._element.append(parse_xml(xml))
        except Exception:
            pass

    add_text_watermark(data.get("watermark"))

    # 抬头
    header = doc.add_table(rows=1, cols=3)
    no_borders(header)
    logo_w, dr_w = 2.9, 3.3
    fix_layout(header, (logo_w, content_w - logo_w - dr_w, dr_w))

    logo_cell = header.rows[0].cells[0]
    logo_cell.text = ""
    p = logo_cell.paragraphs[0]
    if logo_path and os.path.exists(logo_path):
        p.add_run().add_picture(logo_path, width=Cm(2.5))

    title_cell = header.rows[0].cells[1]
    title_cell.text = ""
    p = title_cell.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    style_run(p.add_run(profile.name_en.upper()), 14, True, palette.primary, "Arial")
    p = title_cell.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(3)
    style_run(p.add_run(SUBTITLE), 9, True, MUTED, "Arial")
    p = title_cell.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    style_run(p.add_run(KICKER), 6.5, False, palette.accent, "Arial")

    dr_cell = header.rows[0].cells[2]
    dr_cell.vertical_alignment = WD_ALIGN_VERTICAL.TOP
    dr_cell.text = ""
    p0 = dr_cell.paragraphs[0]
    p0.paragraph_format.space_before = Pt(0)
    p0.paragraph_format.space_after = Pt(0)
    p0.add_run().font.size = Pt(1)

    # 用嵌套表格撑出紧凑的 DR 卡片，避免跟随徽章高度被拉长
    dr_box = dr_cell.add_table(rows=1, cols=1)
    fix_layout(dr_box, (dr_w,))
    box_cell = dr_box.rows[0].cells[0]
    shade(box_cell, label_fill)
    cell_borders(box_cell)
    box_cell.text = ""
    p = box_cell.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)
    style_run(p.add_run(zh_of(profile.case_label, "case_no")), 8, True, MUTED, "Arial")
    p = box_cell.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)
    style_run(p.add_run(profile.case_label), 6.5, True, MUTED, "Arial")
    p = box_cell.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    style_run(p.add_run(_value(data, "case_no")), 10, True, palette.primary, "Arial")

    # 分隔线
    rule = doc.add_paragraph()
    rule.paragraph_format.space_before = Pt(5)
    rule.paragraph_format.space_after = Pt(4)
    p_pr = rule._p.get_or_add_pPr()
    p_bdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "18")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), palette.primary.lstrip("#"))
    p_bdr.append(bottom)
    p_pr.append(p_bdr)

    # 部门条
    dept_table = doc.add_table(rows=1, cols=1)
    fix_layout(dept_table, (content_w,))
    dept_cell = dept_table.rows[0].cells[0]
    shade(dept_cell, palette.primary)
    dept_cell.text = ""
    p = dept_cell.paragraphs[0]
    style_run(p.add_run(zh_of("DEPARTMENT / COMMAND") + "   "), 9, True, WHITE, "Arial")
    style_run(p.add_run("DEPARTMENT / COMMAND   "), 7, True, header_text, "Arial")
    style_run(p.add_run(_department(data)), 10, True, WHITE, "Arial")

    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_after = Pt(0)
    spacer.paragraph_format.space_before = Pt(0)
    style_run(spacer.add_run(""), 2)

    # 字段表
    rows = _field_rows(data)
    field_table = doc.add_table(rows=len(rows), cols=4)
    label_w, value_w = 2.7, (content_w - 5.4) / 2
    fix_layout(field_table, (label_w, value_w, label_w, value_w))
    for row, (left_label, left_key, left_value, right_label, right_value) in enumerate(rows):
        cells = field_table.rows[row].cells
        for cell in cells:
            cell_borders(cell)
        shade(cells[0], label_fill)
        shade(cells[2], label_fill)
        write_bi_cell(cells[0], left_label, field=left_key)
        write_cell(cells[1], left_value, 9.5)
        write_bi_cell(cells[2], right_label)
        write_cell(cells[3], right_value, 9.5)
        keep_row_height(field_table.rows[row], 0.78)
        if left_key == "officer_name":
            field_table.rows[row]._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))

    # 涉案嫌疑人
    gap = doc.add_paragraph()
    gap.paragraph_format.space_before = Pt(0)
    gap.paragraph_format.space_after = Pt(0)
    style_run(gap.add_run(""), 3)

    suspects = _suspects(data)
    suspect_head = doc.add_table(rows=1, cols=1)
    fix_layout(suspect_head, (content_w,))
    head_cell = suspect_head.rows[0].cells[0]
    shade(head_cell, palette.primary)
    cell_borders(head_cell)
    write_bi_cell(head_cell, SUSPECT_TITLE, 7.5, 6, WHITE, header_text)

    suspect_table = doc.add_table(rows=1 + max(1, len(suspects)), cols=5)
    fix_layout(suspect_table, (1.2, 4.9, 1.6, 2.4, content_w - 10.1))
    for idx, text in enumerate(("NO.", "NAME", "SEX", "DOB", "CHARGES / STATUS")):
        cell = suspect_table.rows[0].cells[idx]
        cell_borders(cell)
        shade(cell, label_fill)
        write_bi_cell(cell, text, 7.2, 5.6)
    if suspects:
        for r, person in enumerate(suspects, 1):
            cells = suspect_table.rows[r].cells
            for cell in cells:
                cell_borders(cell)
            write_cell(cells[0], str(r), 9, False, MUTED, "Arial")
            write_cell(cells[1], person["name"] or EMPTY, 9.5)
            write_cell(cells[2], SEX_EN.get(person["sex"], EMPTY), 9.5)
            write_cell(cells[3], person["dob"] or EMPTY, 9.5)
            write_cell(cells[4], "\n".join(person["charges_lines"] or [EMPTY]), 9.5)
    else:
        cells = suspect_table.rows[1].cells
        merged = cells[0].merge(cells[-1])
        cell_borders(merged)
        write_cell(merged, "未确认嫌疑人 / No suspect identified", 9.5, False, MUTED)

    # 长文本区
    for title, key in TEXT_BLOCKS:
        gap = doc.add_paragraph()
        gap.paragraph_format.space_before = Pt(0)
        gap.paragraph_format.space_after = Pt(0)
        style_run(gap.add_run(""), 2)

        block = doc.add_table(rows=2, cols=1)
        fix_layout(block, (content_w,))
        head_cell, body_cell = block.rows[0].cells[0], block.rows[1].cells[0]
        shade(head_cell, palette.primary)
        cell_borders(head_cell)
        cell_borders(body_cell)
        write_bi_cell(head_cell, title, 7.5, 6, WHITE, header_text)
        write_cell(body_cell, _value(data, key), 9.5)

    # 签署：按填写顺序列出所有有姓名的警员
    gap = doc.add_paragraph()
    gap.paragraph_format.space_before = Pt(0)
    gap.paragraph_format.space_after = Pt(0)
    gap.add_run().font.size = Pt(2)
    sig = doc.add_table(rows=2, cols=1)
    no_borders(sig)
    fix_layout(sig, (content_w,))
    sig.alignment = WD_TABLE_ALIGNMENT.LEFT
    cell = sig.rows[0].cells[0]
    cell.text = ""
    p = cell.paragraphs[0]
    p.paragraph_format.space_before = Pt(10)
    p.paragraph_format.keep_together = True
    p.paragraph_format.keep_with_next = True
    style_run(p.add_run(officer_signatures(data)), 10.5, False, INK, "Arial")
    p_pr = p._p.get_or_add_pPr()
    p_bdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "6")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), MUTED.lstrip("#"))
    p_bdr.append(bottom)
    p_pr.append(p_bdr)
    write_bi_cell(sig.rows[1].cells[0], "REPORTING OFFICER SIGNATURE", 7, 5.6)

    # 页脚
    footer_p = section.footer.paragraphs[0]
    footer_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    style_run(
        footer_p.add_run(
            f"{profile.footer}    |    "
            f"Generated {_stamp(data)}"
        ),
        7.5,
        False,
        MUTED,
        "Arial",
    )

    tail = doc.add_paragraph()
    tail.paragraph_format.space_before = Pt(0)
    tail.paragraph_format.space_after = Pt(0)
    tail.paragraph_format.line_spacing = Pt(1)
    tail.add_run().font.size = Pt(1)

    doc.core_properties.title = f"{profile.short} Report {_value(data, 'case_no')}"
    doc.core_properties.author = profile.name_en
    doc.core_properties.subject = SUBTITLE
    doc.save(path)
    return path


# ---------------------------------------------------------------- 统一入口

EXPORTERS = {
    "PDF": (".pdf", export_pdf),
    "PNG": (".png", export_png),
    "TXT": (".txt", export_txt),
    "DOCX": (".docx", export_docx),
}


def export_report(fmt: str, path: str, data: dict, logo_path: str = None) -> str:
    fmt = str(fmt).upper()
    if fmt == "DOCS":
        fmt = "DOCX"
    if fmt not in EXPORTERS:
        raise ValueError(f"不支持的导出格式：{fmt}")
    _, func = EXPORTERS[fmt]
    return func(path, data, logo_path)


def default_filename(data: dict, fmt: str) -> str:
    fmt = str(fmt).upper()
    ext = EXPORTERS.get(fmt, EXPORTERS["PDF"])[0]
    profile = data.get("institution", DEFAULT)
    name = _value(data, "case_no")
    if profile.short != DEFAULT.short:
        name = f"{profile.short} {name if name != EMPTY else 'Report'}"
    return f"{_safe_name(name)}{ext}"












