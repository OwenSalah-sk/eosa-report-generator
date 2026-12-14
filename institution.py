import json
import os
import re
from dataclasses import asdict, dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image, ImageOps


PROFILE_DIR = Path.home() / ".lapd-report-filler"
DEPARTMENT_PAIRS = [
    ("中央行动局", "Central Bureau"),
    ("西部行动局", "West Bureau"),
    ("侦探局", "Detective Bureau"),
    ("反恐与特别行动局", "Counter-Terrorism and Special Operations Bureau"),
    ("帮派与毒品司", "Gang and Narcotics Division"),
    ("空中支援司", "Air Support Division"),
    ("武力使用调查司", "Force Investigation Division"),
    ("内务调查处", "Internal Affairs Division"),
]


@dataclass(frozen=True)
class Institution:
    short: str
    name_cn: str
    name_en: str
    prefix: str
    departments: tuple
    logo: str = ""
    library: str = ""

    def __post_init__(self):
        for value in (self.short, self.prefix):
            if not isinstance(value, str) or not re.fullmatch(r"[A-Z0-9]{1,10}", value):
                raise ValueError("简称和编号前缀请使用 1–10 位英文字母或数字。")
        if not isinstance(self.departments, (tuple, list)) or not self.departments:
            raise ValueError("请至少填写一个部门。")
        for value in (self.name_cn, self.name_en, *self.departments):
            if not isinstance(value, str) or not value.strip() or not value.isprintable():
                raise ValueError("请完整填写机构名称和部门。")
        if len(self.name_cn) > 24 or len(self.name_en) > 64:
            raise ValueError("中文名称最多 24 个字符，英文名称最多 64 个字符。")
        object.__setattr__(self, "departments", tuple(self.departments))
        if self.logo not in ("", "builtin") and not re.fullmatch(r"[a-f0-9]{64}\.png", self.logo):
            raise ValueError("徽章文件名无效。")
        if self.library != "" and not re.fullmatch(r"[a-f0-9]{64}\.json", self.library):
            raise ValueError("法条库文件名无效。")

    @property
    def case_label(self):
        return f"{self.prefix} NUMBER"

    @property
    def footer(self):
        return f"{self.name_en} · Report Generator"


DEFAULT = Institution("LSPD", "洛圣都警察局", "Los Santos Police Department", "DR",
                      tuple(f"{zh} {en}" for zh, en in DEPARTMENT_PAIRS), "builtin")
SHERIFF = Institution("LSSD", "洛圣都县警局", "Los Santos County Sheriff's Department", "IR",
                       ("巡逻部 Patrol Division", "侦查部 Detective Division", "羁押部 Custody Division"))


def load_profiles():
    profiles = {item.short: item for item in (DEFAULT, SHERIFF)}
    for path in sorted(PROFILE_DIR.glob("profile-*.json")):
        try:
            profile = Institution(**json.loads(path.read_text(encoding="utf-8")))
            if path.name == f"profile-{profile.short}.json":
                profiles[profile.short] = profile
        except (OSError, ValueError, TypeError):
            continue
    return profiles


def _store(filename, content):
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    temp = NamedTemporaryFile(dir=PROFILE_DIR, delete=False)
    try:
        with temp:
            temp.write(content)
        os.replace(temp.name, PROFILE_DIR / filename)
    finally:
        Path(temp.name).unlink(missing_ok=True)
    return filename


def save_profile(profile):
    content = json.dumps(asdict(profile), ensure_ascii=False, indent=2).encode()
    _store(f"profile-{profile.short}.json", content)


def import_logo(path):
    with Image.open(path, formats=("JPEG", "PNG", "WEBP")) as image:
        if image.width * image.height > 25_000_000:
            raise ValueError("图片过大，请使用 2500 万像素以内的图片。")
        logo = ImageOps.pad(ImageOps.exif_transpose(image).convert("RGBA"), (800, 800))
    buffer = BytesIO()
    logo.save(buffer, "PNG")
    content = buffer.getvalue()
    return _store(sha256(content).hexdigest() + ".png", content)


def import_library(entries):
    if not entries:
        raise ValueError("未找到有效法条，请检查 JSON 格式。")
    content = json.dumps(entries, ensure_ascii=False).encode()
    return _store(sha256(content).hexdigest() + ".json", content)
