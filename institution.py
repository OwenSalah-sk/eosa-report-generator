import json
import re
from base64 import b64decode
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory


BUNDLED_ASSETS = Path(__file__).resolve().with_name("assets")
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
class InstitutionPalette:
    primary: str
    interaction: str
    accent: str
    tint: str
    selection: str
    workspace: str
    surface: str
    preview: str
    outline: str


POLICE_PALETTE = InstitutionPalette("#0A2A43", "#17456A", "#B08D3F", "#EDF1F6", "#E8ECF2",
                                    "#F2F5F8", "#FFFFFF", "#E8ECF2", "#D7DEE7")
SHERIFF_PALETTE = InstitutionPalette("#1B4D3E", "#4B5320", "#C5A253", "#F3F0E6", "#E2EBE6",
                                     "#D5E3D8", "#E6E9D7", "#C9DBD0", "#AABFAC")
HIGHWAY_PALETTE = InstitutionPalette("#002147", "#003DA5", "#C5A047", "#F3F0E6", "#DCE8FA",
                                     "#D3E2F5", "#E0EBFB", "#C5D9F1", "#A5BCD9")
_PALETTES = {"LASD": SHERIFF_PALETTE, "LSSD": SHERIFF_PALETTE,
             "CHP": HIGHWAY_PALETTE, "SAHP": HIGHWAY_PALETTE}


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
        if len(set(self.departments)) != len(self.departments):
            raise ValueError("同一机构的部门名称不能重复。")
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

    @property
    def palette(self):
        return _PALETTES.get(self.short, POLICE_PALETTE)


DEFAULT = Institution("LSPD", "洛圣都警察局", "Los Santos Police Department", "DR",
                      tuple(f"{zh} {en}" for zh, en in DEPARTMENT_PAIRS), "builtin")
SHERIFF = Institution("LSSD", "洛圣都县警局", "Los Santos County Sheriff's Department", "IR",
                       ("巡逻部 Patrol Division", "侦查部 Detective Division", "羁押部 Custody Division"))


def _catalog_resource_names(institutions):
    return {name for profile in institutions for name in (profile.logo, profile.library)
            if name and name != "builtin"}


class PublishedCatalog:
    common_library = BUNDLED_ASSETS / "default_penal_code.json"

    def __init__(self, path=BUNDLED_ASSETS / "institutions.json"):
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
            if not isinstance(raw, dict) or raw.get("version") != 1 or not isinstance(raw.get("institutions"), list):
                raise ValueError("发布资源格式错误。")
            rows = [Institution(**item) for item in raw["institutions"]]
            self._profiles = {profile.short: profile for profile in rows}
            if not rows or len(rows) != len(self._profiles):
                raise ValueError("发布清单须包含至少一个机构，且简称不能重复。")
            resources = raw.get("resources", {})
            if not isinstance(resources, dict) or set(resources) != _catalog_resource_names(rows):
                raise ValueError("发布资源与机构清单不匹配。")
            contents = {name: b64decode(value, validate=True) for name, value in resources.items()}
            if any(sha256(content).hexdigest() != Path(name).stem for name, content in contents.items()):
                raise ValueError("发布资源校验失败。")
        except (OSError, TypeError, ValueError, RecursionError) as error:
            raise ValueError(f"无法加载已发布的机构清单：{error}") from error
        self._temporary_assets = TemporaryDirectory(prefix="lspd-published-") if contents else None
        self._assets = {}
        if self._temporary_assets:
            for name, content in contents.items():
                target = Path(self._temporary_assets.name) / name
                target.write_bytes(content)
                self._assets[name] = target

    def load(self):
        return self._profiles.copy()

    def asset(self, name):
        return self._assets.get(name)

    def close(self):
        if self._temporary_assets is not None:
            self._temporary_assets.cleanup()


INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def validate_charge(entry, index):
    for key in ("zh", "en", "code", "volume"):
        match = INVALID_XML.search(str(entry.get(key, "")))
        if match:
            raise ValueError(f"第 {index} 条法条的 {key} 字段含 DOCX 不支持的字符 U+{ord(match.group()):04X}，请修正后重新导入。")


def prepare_library(entries):
    if not entries:
        raise ValueError("未找到有效法条，请检查 JSON 格式。")
    for index, entry in enumerate(entries, 1):
        validate_charge(entry, index)
    content = json.dumps(entries, ensure_ascii=False).encode()
    return sha256(content).hexdigest() + ".json", content
