"""Check, download, verify, and install GitHub Releases updates in-app."""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from http.client import HTTPException, IncompleteRead, RemoteDisconnected
from ssl import SSLError
from urllib.error import HTTPError, URLError
from pathlib import Path
from threading import Event
from typing import Callable, Optional
from urllib.request import Request, urlopen


REPOSITORY = "OwenSalah-sk/eosa-report-generator"
LATEST_RELEASE_URL = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
RELEASE_DOWNLOAD_PREFIX = f"https://github.com/{REPOSITORY}/releases/download/"
WINDOWS_ASSET_NAME = "EOSA-Report-Generator-windows-x64.exe"
DOWNLOAD_CHUNK_SIZE = 64 * 1024

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)


class UpdateCheckError(Exception):
    """The latest release could not be checked."""


class UpdateDownloadError(Exception):
    """The update package could not be downloaded or verified."""


class UpdateCancelledError(UpdateDownloadError):
    """The user cancelled the in-app update download."""


class UpdateInstallError(Exception):
    """The downloaded update could not be installed."""


@dataclass(frozen=True)
class AvailableUpdate:
    version: str
    download_url: str
    size: Optional[int] = None
    sha256: Optional[str] = None
    notes: str = ""


def _version_parts(tag: str):
    match = re.fullmatch(r"v?([0-9]+)\.([0-9]+)\.([0-9]+)", tag)
    return tuple(map(int, match.groups())) if match else None


def _parse_sha256_digest(digest) -> Optional[str]:
    if not isinstance(digest, str):
        return None
    match = re.fullmatch(r"sha256:([0-9a-fA-F]{64})", digest.strip())
    return match.group(1).lower() if match else None


def check_for_update(current_version: str) -> Optional[AvailableUpdate]:
    request = Request(LATEST_RELEASE_URL, headers={
        "Connection": "close",
        "Accept": "application/vnd.github+json",
        "User-Agent": f"EOSA-Report-Generator/{current_version}",
    })
    try:
        with urlopen(request, timeout=8) as response:
            release = json.load(response)
        if not isinstance(release, dict):
            raise ValueError("Expected a GitHub release object")
        tag, assets = release.get("tag_name"), release.get("assets")
        if not isinstance(tag, str) or not isinstance(assets, list):
            raise ValueError("Release tag or assets are missing")
        current, latest = _version_parts(current_version), _version_parts(tag)
        if current is None:
            raise ValueError("Invalid application version")
    except (OSError, HTTPException, ValueError) as exc:
        raise UpdateCheckError("Could not check the latest GitHub release") from exc

    if release.get("draft") or release.get("prerelease") or latest is None or latest <= current:
        return None

    matched_asset = next(
        (
            asset for asset in assets
            if isinstance(asset, dict)
            and asset.get("name") == WINDOWS_ASSET_NAME
            and asset.get("state") == "uploaded"
        ),
        None,
    )
    if matched_asset is None:
        return None

    raw_size = matched_asset.get("size")
    size = raw_size if isinstance(raw_size, int) and not isinstance(raw_size, bool) and raw_size > 0 else None
    sha256 = _parse_sha256_digest(matched_asset.get("digest"))
    url = f"{RELEASE_DOWNLOAD_PREFIX}{tag}/{WINDOWS_ASSET_NAME}"
    body = release.get("body")
    return AvailableUpdate(tag, url, size=size, sha256=sha256, notes=body if isinstance(body, str) else "")


def can_self_update() -> bool:
    """Return True when running as a packaged Windows single-file EXE."""
    return sys.platform == "win32" and bool(getattr(sys, "frozen", False))


def ensure_writable_install_dir(target_exe: Optional[Path] = None) -> Path:
    """Resolve the target EXE path and verify its parent directory is writable."""
    target = Path(target_exe if target_exe is not None else sys.executable).resolve()
    parent = target.parent
    try:
        with tempfile.NamedTemporaryFile(dir=parent, prefix=".eosa-update-probe-", delete=True):
            pass
    except OSError as exc:
        raise UpdateInstallError(
            f"当前程序所在目录不可写：{parent}\n请将程序移至可写目录或以管理员身份运行后再更新。"
        ) from exc
    return target


def release_page_url(version: str) -> str:
    base = f"https://github.com/{REPOSITORY}/releases"
    if isinstance(version, str) and len(version) <= 64 and _version_parts(version):
        return f"{base}/tag/{version}"
    return f"{base}/latest"


def _network_message(exc, attempts):
    reason = getattr(exc, "reason", exc)
    text = str(reason).lower()
    if isinstance(exc, HTTPError):
        detail = f"下载服务器返回 HTTP {exc.code}"
    elif isinstance(reason, RemoteDisconnected) or "remote end closed" in text:
        detail = "服务器或代理提前断开了连接"
    elif "timed out" in text or isinstance(reason, TimeoutError):
        detail = "连接下载服务器超时"
    elif "ssl" in text or "certificate" in text or isinstance(reason, SSLError):
        detail = "安全连接失败，请检查系统时间和代理证书"
    elif "proxy" in text or "tunnel" in text:
        detail = "代理连接失败"
    elif isinstance(reason, ConnectionResetError) or "reset" in text:
        detail = "网络连接被重置"
    else:
        detail = "下载连接中断或文件未传输完整"
    retries = f"已自动重试 {attempts - 1} 次，仍未完成下载。" if attempts > 1 else ""
    return (f"{detail}。{retries}\n请检查网络。如使用代理，请确认代理覆盖 github.com 和 "
            "release-assets.githubusercontent.com。也可使用浏览器手动下载。")


def _range_total(headers, offset, expected):
    match = re.fullmatch(r"bytes ([0-9]+)-([0-9]+)/([0-9]+)", headers.get("Content-Range", ""))
    if not match or any(len(n) > 20 for n in match.groups()):
        return None
    start, end, total = map(int, match.groups())
    if start != offset or start > end or end != total - 1 or expected not in (None, total):
        return None
    length = headers.get("Content-Length")
    return total if length is None or length == str(total - offset) else None


def download_update(
    update: AvailableUpdate,
    dest_dir: Path,
    *,
    current_version: str = "",
    progress_cb: Optional[Callable[[int, Optional[int]], None]] = None,
    cancel_event: Optional[Event] = None,
    timeout: int = 30,
    max_attempts: int = 3,
    retry_delay: float = 0.8,
) -> Path:
    """Stream and verify the release EXE inside the app without opening a browser."""
    if not isinstance(update.download_url, str) or not update.download_url.startswith(RELEASE_DOWNLOAD_PREFIX):
        raise UpdateDownloadError("更新下载地址不受信任。")

    dest_dir = Path(dest_dir)
    safe_version = re.sub(r"[^0-9A-Za-z._-]", "_", update.version) or "latest"
    part_path = dest_dir / f".{WINDOWS_ASSET_NAME}.{os.getpid()}.part"
    final_path = dest_dir / f"EOSA-Report-Generator-{safe_version}.exe"

    cancel = cancel_event if cancel_event is not None else Event()

    def check_cancel():
        if cancel.is_set():
            raise UpdateCancelledError("已取消下载。")

    downloaded = 0
    total = update.size
    hasher = hashlib.sha256()
    header = bytearray()

    def reset(out):
        nonlocal downloaded, total, hasher
        out.seek(0)
        out.truncate()
        downloaded = 0
        total = update.size
        hasher = hashlib.sha256()
        header.clear()

    def transfer(out):
        nonlocal downloaded, total
        check_cancel()
        request = Request(update.download_url, headers={
            "Accept": "application/octet-stream",
            "Connection": "close",
            "User-Agent": f"EOSA-Report-Generator/{current_version or 'updater'}",
        })
        if downloaded:
            request.add_header("Range", f"bytes={downloaded}-")
        try:
            response = urlopen(request, timeout=timeout)
        except HTTPError as exc:
            exc.close()
            if exc.code == 416 and downloaded:
                return False
            raise

        with response:
            final_url = getattr(response, "geturl", request.get_full_url)()
            if not isinstance(final_url, str) or not final_url.startswith("https://"):
                raise UpdateDownloadError("更新下载连接不安全，已中止下载。")
            status = getattr(response, "status", 200)
            if status == 206 and downloaded:
                resumed_total = _range_total(response.headers, downloaded, total)
                if not resumed_total:
                    return False
                total = resumed_total
            elif status == 416 and downloaded:
                return False
            elif status == 200:
                if downloaded:
                    reset(out)
                length = response.headers.get("Content-Length")
                total = update.size or (int(length) if length else None)
                if length and int(length) != total:
                    raise UpdateDownloadError("更新包大小与发布记录不符。")
            else:
                raise UpdateDownloadError("服务器返回了异常的下载范围。")

            if progress_cb:
                progress_cb(downloaded, total)
            while True:
                check_cancel()
                chunk = response.read(DOWNLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                if total is not None and downloaded + len(chunk) > total:
                    raise UpdateDownloadError("更新包大小超出预期。")
                header.extend(chunk[:2 - len(header)])
                out.write(chunk)
                hasher.update(chunk)
                downloaded += len(chunk)
                if progress_cb:
                    progress_cb(downloaded, total)
            if not downloaded or (total is not None and downloaded < total):
                raise IncompleteRead(b"")
        return True

    try:
        check_cancel()
        dest_dir.mkdir(parents=True, exist_ok=True)
        with part_path.open("wb") as out:
            for attempt in range(1, max(1, max_attempts) + 1):
                try:
                    # Only rejected ranges return False. Retry once without Range.
                    if not transfer(out):
                        reset(out)
                        transfer(out)
                    break
                except (HTTPException, URLError, ConnectionError, TimeoutError, SSLError) as exc:
                    check_cancel()
                    if isinstance(exc, HTTPError) and exc.code < 500 and exc.code not in (408, 429):
                        raise UpdateDownloadError(_network_message(exc, attempt)) from exc
                    if attempt >= max_attempts:
                        raise UpdateDownloadError(_network_message(exc, attempt)) from exc
                    if cancel.wait(retry_delay * 2 ** (attempt - 1)):
                        raise UpdateCancelledError("已取消下载。") from exc

        check_cancel()
        if update.sha256 and hasher.hexdigest().lower() != update.sha256.lower():
            raise UpdateDownloadError("更新文件校验失败，请重试。")
        if header != b"MZ":
            raise UpdateDownloadError("下载的文件不是有效的 Windows 可执行程序。")
        os.replace(part_path, final_path)
        return final_path
    except (OSError, ValueError) as exc:
        raise UpdateDownloadError("无法保存更新包或读取下载信息，请检查磁盘空间和目录权限。") from exc
    finally:
        _unlink_quietly(part_path)


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _clean_pyinstaller_env() -> dict:
    """Strip PyInstaller bootloader variables so the restarted EXE unpacks cleanly."""
    return {
        key: value
        for key, value in os.environ.items()
        if not (key.startswith("_PYI_") or key.startswith("_MEIPASS"))
    }


def _batch_escape(value: str) -> str:
    if any(ch in value for ch in ('"', "\r", "\n", "\x00")):
        raise UpdateInstallError("程序路径包含不支持的字符，无法自动安装更新。")
    return value.replace("%", "%%")


NOTES_PREFIX = "eosa-release-notes-"


def consume_update_notes(path: Path, current_version: str):
    """Only consume updater-owned names in the system temp directory, never arbitrary CLI paths."""
    try:
        path = Path(path)
        if (not re.fullmatch(re.escape(NOTES_PREFIX) + r"[a-z0-9_]+\.json", path.name)
                or path.parent != Path(tempfile.gettempdir()) or path.is_symlink() or not path.is_file()):
            return None
        with path.open("rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
        path.unlink()  # Only the process that successfully removes the file may display it.
        if len(raw) > 1024 * 1024:
            return None
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            return None
        version, previous, notes = data.get("version"), data.get("previous_version", ""), data.get("notes")
        if not all(isinstance(value, str) for value in (version, previous, notes)):
            return None
        target = _version_parts(version)
        if (target is None or target != _version_parts(current_version)
                or (previous and not _version_parts(previous))):
            return None
        notes.encode("utf-8")  # Reject unpaired surrogates before passing text to Tcl.
        return previous, notes
    except (OSError, ValueError, RecursionError):
        return None


def format_release_notes(notes: str):
    """Yield (text, style) spans. Links are inert and no markup is executed."""
    notes = notes.strip() or "已完成更新，该版本未附带详细更新说明。"
    for line in notes.splitlines():
        line = line.strip()
        heading = re.match(r"^#{1,6}\s+", line)
        if heading:
            line = line[heading.end():]
        line = re.sub(r"^[-*+]\s+", "• ", line)
        line = re.sub(r"\[([^\[\]]+)\]\([^)]+\)", r"\1", line)
        for i, part in enumerate(re.split(r"(\*\*[^*]+\*\*|`[^`]+`)", line)):
            bold = i % 2 and part.startswith("**")
            if i % 2:
                part = part[2:-2] if bold else part[1:-1]
            if part:
                yield part, "heading" if heading else "bold" if bold else "body"
        yield "\n", "body"


def _build_replace_script(staged_exe: Path, target_exe: Path, notes_path: Optional[Path] = None) -> str:
    notes = _batch_escape(str(notes_path)) if notes_path else ""
    args = ' --post-update-notes "%NOTES%"' if notes else ""
    src = _batch_escape(str(staged_exe))
    src_dir = _batch_escape(str(staged_exe.parent))
    dst = _batch_escape(str(target_exe))
    bak = _batch_escape(f"{target_exe}.bak")
    return (
        "@echo off\r\n"
        "setlocal DisableDelayedExpansion\r\n"
        "chcp 65001 >nul\r\n"
        f'set "SRC={src}"\r\n'
        f'set "SRC_DIR={src_dir}"\r\n'
        f'set "DST={dst}"\r\n'
        f'set "BAK={bak}"\r\n'
        f'set "NOTES={notes}"\r\n'
        "set /a tries=0\r\n"
        ":wait_loop\r\n"
        "set /a tries+=1\r\n"
        "if %tries% gtr 60 goto fail\r\n"
        "ping -n 2 127.0.0.1 >nul\r\n"
        'if exist "%BAK%" del /f /q "%BAK%" >nul 2>&1\r\n'
        'move /y "%DST%" "%BAK%" >nul 2>&1\r\n'
        "if errorlevel 1 goto wait_loop\r\n"
        'copy /y "%SRC%" "%DST%" >nul 2>&1\r\n'
        "if errorlevel 1 (\r\n"
        '    move /y "%BAK%" "%DST%" >nul 2>&1\r\n'
        "    goto fail\r\n"
        ")\r\n"
        'del /f /q "%SRC%" >nul 2>&1\r\n'
        'rd /q "%SRC_DIR%" >nul 2>&1\r\n'
        'del /f /q "%BAK%" >nul 2>&1\r\n'
        f'start "" "%DST%"{args}\r\n'
        "if errorlevel 1 goto fail\r\n"
        "goto cleanup\r\n"
        ":fail\r\n"
        'if defined NOTES del /f /q "%NOTES%" >nul 2>&1\r\n'
        'if exist "%BAK%" if not exist "%DST%" move /y "%BAK%" "%DST%" >nul 2>&1\r\n'
        ":cleanup\r\n"
        'del /f /q "%~f0" >nul 2>&1\r\n'
    )


def install_update(staged_exe: Path, target_exe: Optional[Path] = None, *,
                   update: Optional[AvailableUpdate] = None, previous_version: str = "") -> Path:
    """Spawn a detached Windows helper that replaces the running EXE and relaunches it."""
    if target_exe is None and not can_self_update():
        raise UpdateInstallError("当前不是 Windows 打包程序，无法自动覆盖安装。")

    staged = Path(staged_exe).resolve()
    if not staged.is_file():
        raise UpdateInstallError("找不到已下载的更新文件。")

    target = ensure_writable_install_dir(target_exe)
    script_path = notes_path = None
    try:
        if update is not None:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", prefix=NOTES_PREFIX,
                                             suffix=".json", delete=False) as handle:
                notes_path = Path(handle.name)
                json.dump({"version": update.version, "previous_version": previous_version,
                           "notes": update.notes}, handle, ensure_ascii=False)
        script_body = _build_replace_script(staged, target, notes_path)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            prefix="eosa-report-update-",
            suffix=".bat",
            delete=False,
        ) as handle:
            script_path = Path(handle.name)
            handle.write(script_body)

        # Keep shell metacharacters in the temp directory out of cmd /c parsing.
        special_dir = any(c in str(script_path.parent) for c in "&%!^()")
        subprocess.Popen(
            ["cmd.exe", "/d", "/c", script_path.name if special_dir else str(script_path)],
            cwd=str(script_path.parent if special_dir else target.parent),
            env=_clean_pyinstaller_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=_CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP,
        )
    except (OSError, ValueError, UpdateInstallError) as exc:
        if notes_path is not None:
            _unlink_quietly(notes_path)
        if script_path is not None:
            _unlink_quietly(script_path)
        raise UpdateInstallError(f"无法启动自动更新安装程序：{exc}") from exc

    return script_path
