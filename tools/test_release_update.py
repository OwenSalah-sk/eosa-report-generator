import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch
from urllib.error import URLError

import release_update as updater


class _FakeBinaryResponse(io.BytesIO):
    def __init__(self, data: bytes, headers=None):
        super().__init__(data)
        self.headers = headers if headers is not None else {"Content-Length": str(len(data))}

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()
        return False


class ReleaseUpdateTest(unittest.TestCase):
    def check_release(self, **overrides):
        release = {
            "tag_name": "v0.1.10",
            "draft": False,
            "prerelease": False,
            "assets": [{"name": updater.WINDOWS_ASSET_NAME, "state": "uploaded"}],
        }
        release.update(overrides)
        with patch.object(updater, "urlopen", return_value=io.StringIO(json.dumps(release))):
            return updater.check_for_update("v0.1.2")

    def test_newer_version_links_to_the_official_exe(self):
        digest = "a" * 64
        update = self.check_release(assets=[{
            "name": updater.WINDOWS_ASSET_NAME,
            "state": "uploaded",
            "size": 123456,
            "digest": f"sha256:{digest.upper()}",
            "browser_download_url": "https://example.com/unrelated.exe",
        }])
        self.assertEqual(update.version, "v0.1.10")
        self.assertEqual(
            update.download_url,
            "https://github.com/OwenSalah-sk/eosa-report-generator/releases/download/"
            "v0.1.10/EOSA-Report-Generator-windows-x64.exe",
        )
        self.assertEqual(update.size, 123456)
        self.assertEqual(update.sha256, digest)

    def test_current_older_and_prerelease_versions_are_ignored(self):
        for tag in ("v0.1.2", "v0.1.1", "v0.1.10-rc.1"):
            with self.subTest(tag=tag):
                self.assertIsNone(self.check_release(tag_name=tag))
        self.assertIsNone(self.check_release(prerelease=True))
        self.assertIsNone(self.check_release(draft=True))

    def test_update_requires_an_uploaded_windows_exe(self):
        self.assertIsNone(self.check_release(assets=[]))
        self.assertIsNone(self.check_release(assets=[{
            "name": updater.WINDOWS_ASSET_NAME, "state": "starter",
        }]))
        self.assertIsNone(self.check_release(assets=[{
            "name": "source.zip", "state": "uploaded",
        }]))

    def test_offline_and_invalid_responses_report_check_failure(self):
        with patch.object(updater, "urlopen", side_effect=URLError("offline")):
            with self.assertRaises(updater.UpdateCheckError):
                updater.check_for_update("v0.1.2")
        with patch.object(updater, "urlopen", return_value=io.StringIO("invalid JSON")):
            with self.assertRaises(updater.UpdateCheckError):
                updater.check_for_update("v0.1.2")

    def test_download_update_verifies_pe_size_sha256_and_reports_progress(self):
        payload = b"MZ" + b"\x90" * 2048
        digest = hashlib.sha256(payload).hexdigest()
        update = updater.AvailableUpdate(
            "v0.2.0",
            f"{updater.RELEASE_DOWNLOAD_PREFIX}v0.2.0/{updater.WINDOWS_ASSET_NAME}",
            size=len(payload),
            sha256=digest,
        )
        progress = []
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            with patch.object(updater, "urlopen", return_value=_FakeBinaryResponse(payload)):
                result = updater.download_update(
                    update,
                    dest,
                    current_version="v0.1.4",
                    progress_cb=lambda done, total: progress.append((done, total)),
                )
            self.assertTrue(result.is_file())
            self.assertEqual(result.read_bytes(), payload)
            self.assertEqual(progress[0], (0, len(payload)))
            self.assertEqual(progress[-1], (len(payload), len(payload)))
            self.assertEqual(list(dest.glob("*.part")), [])

    def test_download_update_rejects_untrusted_url_bad_hash_truncated_or_non_pe(self):
        valid_url = f"{updater.RELEASE_DOWNLOAD_PREFIX}v0.2.0/{updater.WINDOWS_ASSET_NAME}"
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            with self.assertRaises(updater.UpdateDownloadError):
                updater.download_update(
                    updater.AvailableUpdate("v0.2.0", "https://example.com/evil.exe"),
                    dest,
                )

            # Truncated download
            with patch.object(
                updater, "urlopen",
                return_value=_FakeBinaryResponse(b"MZ1234", headers={"Content-Length": "100"}),
            ):
                with self.assertRaises(updater.UpdateDownloadError):
                    updater.download_update(updater.AvailableUpdate("v0.2.0", valid_url), dest)
            self.assertEqual(list(dest.glob("*.part")), [])

            # SHA-256 mismatch
            with patch.object(updater, "urlopen", return_value=_FakeBinaryResponse(b"MZ1234")):
                with self.assertRaises(updater.UpdateDownloadError):
                    updater.download_update(
                        updater.AvailableUpdate("v0.2.0", valid_url, sha256="0" * 64),
                        dest,
                    )
            self.assertEqual(list(dest.glob("*.part")), [])

            # Non-PE payload (e.g. HTML error page)
            with patch.object(updater, "urlopen", return_value=_FakeBinaryResponse(b"<html>error</html>")):
                with self.assertRaises(updater.UpdateDownloadError):
                    updater.download_update(updater.AvailableUpdate("v0.2.0", valid_url), dest)
            self.assertEqual(list(dest.glob("*.part")), [])

    def test_download_update_supports_cancellation(self):
        valid_url = f"{updater.RELEASE_DOWNLOAD_PREFIX}v0.2.0/{updater.WINDOWS_ASSET_NAME}"
        cancel = Event()
        cancel.set()
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            with patch.object(updater, "urlopen", return_value=_FakeBinaryResponse(b"MZ1234")):
                with self.assertRaises(updater.UpdateCancelledError):
                    updater.download_update(
                        updater.AvailableUpdate("v0.2.0", valid_url),
                        dest,
                        cancel_event=cancel,
                    )
            self.assertEqual(list(dest.glob("*.part")), [])

    def test_clean_pyinstaller_env_and_replace_script_escaping(self):
        with patch.dict(
            os.environ,
            {"_MEIPASS": "/tmp/old", "_PYI_ARCHIVE_FILE": "old.exe", "NORMAL_VAR": "ok"},
            clear=True,
        ):
            cleaned = updater._clean_pyinstaller_env()
        self.assertEqual(cleaned, {"NORMAL_VAR": "ok"})

        script = updater._build_replace_script(
            Path("/tmp/100%new.exe"),
            Path("/tmp/洛圣都警察局报告填写器.exe"),
        )
        self.assertIn("setlocal DisableDelayedExpansion", script)
        self.assertIn("chcp 65001 >nul", script)
        self.assertIn("100%%new.exe", script)
        self.assertIn("ping -n 2 127.0.0.1 >nul", script)
        self.assertIn('start "" "%DST%"', script)

    def test_install_update_spawns_detached_helper_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            staged = root / "new.exe"
            target = root / "app.exe"
            staged.write_bytes(b"MZnew")
            target.write_bytes(b"MZold")

            with patch.object(updater.subprocess, "Popen") as mock_popen:
                script_path = updater.install_update(staged, target_exe=target)
            try:
                self.assertTrue(script_path.is_file())
                content = script_path.read_text(encoding="utf-8")
                self.assertIn(str(staged.resolve()), content)
                self.assertIn(str(target.resolve()), content)
                mock_popen.assert_called_once()
                args, kwargs = mock_popen.call_args
                self.assertEqual(args[0][:3], ["cmd.exe", "/d", "/c"])
                self.assertEqual(args[0][3], str(script_path))
                self.assertEqual(kwargs["cwd"], str(target.resolve().parent))
            finally:
                script_path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
