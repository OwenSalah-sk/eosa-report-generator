import json
import os
import re
from contextlib import ExitStack, contextmanager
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


def load_profiles(*, damaged=None):
    profiles = {item.short: item for item in (DEFAULT, SHERIFF)}
    for path in sorted(PROFILE_DIR.glob("profile-*.json")):
        match = re.fullmatch(r"profile-([A-Z0-9]{1,10})\.json", path.name)
        if not match:
            continue
        try:
            content = path.read_bytes()
        except OSError:
            continue
        short = match.group(1)
        try:
            profile = Institution(**json.loads(content.decode("utf-8-sig")))
            if profile.short != short:
                raise ValueError("机构简称与文件名不匹配。")
        except (ValueError, TypeError, RecursionError):
            if damaged is not None:
                damaged[short] = content
            continue
        profiles[short] = profile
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


class ProfileConflict(ValueError):
    pass


@contextmanager
def profile_lock(*, read_only=False):
    path = PROFILE_DIR / ".profiles.lock"
    if read_only:
        try:
            handle = path.open("rb")
        except FileNotFoundError:
            yield
            return
    else:
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        handle = path.open("a+b")
    with handle as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBRLCK if read_only else msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                mode = fcntl.LOCK_SH if read_only else fcntl.LOCK_EX
                fcntl.flock(lock, mode | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError) as error:
            raise ProfileConflict("其他窗口正在使用机构配置，请稍后重试。") from error
        yield


def save_profile(profile, original=None, *, recover=None, pending=None):
    content = json.dumps(asdict(profile), ensure_ascii=False, indent=2).encode()
    filename = f"profile-{profile.short}.json"
    with profile_lock():
        damaged = {}
        current = load_profiles(damaged=damaged).get(profile.short)
        if recover is not None:
            if damaged.get(profile.short) != recover:
                raise ProfileConflict("原配置已变化，请重新确认后再重建。")
            with NamedTemporaryFile(dir=PROFILE_DIR, prefix=filename + ".", suffix=".bak", delete=False) as backup:
                backup.write(recover)
        elif profile.short in damaged:
            raise ProfileConflict("此机构的配置已损坏，请确认备份后重建。")
        elif original is None and (current is not None or (PROFILE_DIR / filename).exists()):
            raise ProfileConflict("机构简称已存在，请更换简称或编辑已有机构。")
        elif original is not None and current != original:
            raise ProfileConflict("此机构已在其他窗口更改。请关闭编辑窗口，重新打开最新配置后再修改。")
        with ExitStack() as rollback:
            for asset in (profile.logo, profile.library):
                if not pending or asset not in pending:
                    continue
                payload = pending[asset]
                if asset != sha256(payload).hexdigest() + Path(asset).suffix:
                    raise ValueError("导入资源与文件名不匹配。")
                target = PROFILE_DIR / asset
                if target.exists():
                    previous = target.read_bytes()
                    if previous == payload:
                        continue
                    rollback.callback(_store, asset, previous)
                else:
                    rollback.callback(target.unlink, missing_ok=True)
                _store(asset, payload)
            _store(filename, content)
            rollback.pop_all()


def prepare_logo(path):
    with Image.open(path, formats=("JPEG", "PNG", "WEBP")) as image:
        if image.width * image.height > 25_000_000:
            raise ValueError("图片过大，请使用 2500 万像素以内的图片。")
        logo = ImageOps.pad(ImageOps.exif_transpose(image).convert("RGBA"), (800, 800))
    buffer = BytesIO()
    logo.save(buffer, "PNG")
    content = buffer.getvalue()
    return sha256(content).hexdigest() + ".png", content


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
