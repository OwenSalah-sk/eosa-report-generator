import hashlib
import io
import json
import os
import tempfile
import unittest
from http.client import RemoteDisconnected
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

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


class RetryTest(unittest.TestCase):
    payload = b"MZ0123456789"
    update = updater.AvailableUpdate("v1.2.3", updater.RELEASE_DOWNLOAD_PREFIX + "v1.2.3/test.exe",
                                     len(payload), hashlib.sha256(payload).hexdigest())

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dest = Path(tmp.name)

    def interrupted(self):
        response = _FakeBinaryResponse(self.payload, {"Content-Length": "12"})
        response.read = Mock(side_effect=[self.payload[:4], ConnectionResetError()])
        return response

    def partial(self, start=4):
        part = _FakeBinaryResponse(self.payload[start:], {"Content-Range": f"bytes {start}-11/12",
                                                         "Content-Length": str(12-start)})
        part.status = 206
        return part

    def run_success(self, *responses):
        with patch.object(updater, "urlopen", side_effect=responses) as fetch:
            path = updater.download_update(self.update, self.dest, retry_delay=0)
        self.assertEqual(path.read_bytes(), self.payload)
        self.assertEqual(list(self.dest.iterdir()), [path])
        self.assertEqual(fetch.call_count, len(responses))
        requests = [call.args[0] for call in fetch.call_args_list]
        self.assertTrue(all(r.get_header("Connection") == "close" for r in requests))
        return [r.get_header("Range") for r in requests]

    def test_retry_disconnect_and_server_error(self):
        self.assertEqual(self.run_success(RemoteDisconnected(), HTTPError("url", 503, "", {}, None),
                                          _FakeBinaryResponse(self.payload)), [None] * 3)

    def test_resume_after_reset(self):
        self.assertEqual(self.run_success(self.interrupted(), self.partial()), [None, "bytes=4-"])

    def test_early_eof_and_ignored_range_restart(self):
        short = _FakeBinaryResponse(b"xxxx", {"Content-Length": "12"})
        self.assertEqual(self.run_success(short, _FakeBinaryResponse(self.payload)), [None, "bytes=4-"])

    def test_bad_range_restarts_even_on_last_attempt(self):
        for reply in (self.partial(3), HTTPError("url", 416, "", {}, None)):
            self.assertEqual(self.run_success(TimeoutError(), self.interrupted(), reply,
                                              _FakeBinaryResponse(self.payload)),
                             [None, None, "bytes=4-", None])

    def test_exhausted_attempts_cleanup(self):
        with patch.object(updater, "urlopen", side_effect=[self.interrupted(), URLError("timed out"),
                                                          RemoteDisconnected()]) as fetch:
            with self.assertRaisesRegex(updater.UpdateDownloadError, "断开.*已自动重试 2 次"):
                updater.download_update(self.update, self.dest, retry_delay=0)
        self.assertEqual(fetch.call_count, 3)
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_integrity_and_https_errors_do_not_retry(self):
        insecure = _FakeBinaryResponse(self.payload)
        insecure.geturl = lambda: "http://example.org/test.exe"
        for response in (insecure, _FakeBinaryResponse(b"MZ" + b"x" * 10),
                         _FakeBinaryResponse(self.payload[:-1])):
            with patch.object(updater, "urlopen", return_value=response) as fetch:
                with self.assertRaises(updater.UpdateDownloadError):
                    updater.download_update(self.update, self.dest, retry_delay=0)
                fetch.assert_called_once()
                self.assertEqual(list(self.dest.iterdir()), [])

    def test_cancel_during_wait(self):
        cancel = Event()

        def interrupt(delay):
            self.assertEqual(delay, .8)
            cancel.set()
            return True

        with patch.object(updater, "urlopen", side_effect=[self.interrupted()]), \
                patch.object(cancel, "wait", side_effect=interrupt):
            with self.assertRaises(updater.UpdateCancelledError):
                updater.download_update(self.update, self.dest, cancel_event=cancel)
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_release_url_and_check_header(self):
        base = "https://github.com/" + updater.REPOSITORY + "/releases/"
        self.assertEqual(updater.release_page_url("v1.2.3"), base + "tag/v1.2.3")
        for version in (None, "../evil", "v1.2.3?redirect=evil", "https://example.com"):
            self.assertEqual(updater.release_page_url(version), base + "latest")
        with patch.object(updater, "urlopen", return_value=io.StringIO('{"tag_name":"v1.0.0","assets":[]}')) as fetch:
            updater.check_for_update("v1.0.0")
        self.assertEqual(fetch.call_args.args[0].get_header("Connection"), "close")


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

    def test_release_body(self):
        self.assertEqual(self.check_release().notes, "")
        for body in ("## 修复", "", None, 12, []):
            with self.subTest(body=body):
                self.assertEqual(self.check_release(body=body).notes, body if isinstance(body, str) else "")

    def test_readable_release_notes(self):
        spans = list(updater.format_release_notes("## 新增\n- **预览**：`v0.3.1` [详情](https://example.org)"))
        self.assertIn(("新增", "heading"), spans)
        self.assertIn(("预览", "bold"), spans)
        self.assertEqual("".join(text for text, _ in spans), "新增\n• 预览：v0.3.1 详情\n")
        self.assertIn("未附带", "".join(t for t, _ in updater.format_release_notes("  ")))

    def test_notes_only_passed_on_success(self):
        path = Path("A & B 100%") / "notes.json"
        script = updater._build_replace_script(Path("a.exe"), Path("b.exe"), path)
        success, failure = script.split(":fail")
        self.assertIn('set "NOTES=' + str(path).replace("%", "%%") + '"', success)
        self.assertIn('start "" "%DST%" --post-update-notes "%NOTES%"', success)
        self.assertIn('del /f /q "%NOTES%"', failure)
        self.assertNotIn("start ", failure)
        with self.assertRaises(updater.UpdateInstallError):
            updater._build_replace_script(Path("a"), Path("b"), Path('bad"name'))

    def test_install_passes_notes_once_and_cleans_failed_spawn(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(tempfile, "tempdir", tmp):
            folder = Path(tmp)
            staged, target = folder / "new.exe", folder / "old.exe"
            staged.write_bytes(b"MZ")
            update = self.check_release(body="## 更新 & %PATH%")
            with patch.object(updater.subprocess, "Popen"):
                script = updater.install_update(staged, target, update=update, previous_version="v0.1.2")
            path, = folder.glob("*.json")
            content = script.read_text(encoding="utf-8")
            self.assertIn(path.name, content)
            self.assertNotIn(update.notes, content)
            self.assertEqual(updater.consume_update_notes(path, update.version), ("v0.1.2", update.notes))
            self.assertFalse(path.exists())
            self.assertIsNone(updater.consume_update_notes(path, update.version))
            script.unlink()
            with patch.object(updater.subprocess, "Popen", side_effect=OSError):
                with self.assertRaises(updater.UpdateInstallError):
                    updater.install_update(staged, target, update=update)
            self.assertEqual(list(folder.glob("*.json")), [])
            self.assertEqual(list(folder.glob("*.bat")), [])

    def test_invalid_notes_are_discarded_without_deleting_unrelated_files(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(tempfile, "tempdir", tmp):
            path = Path(tmp) / "eosa-release-notes-test.json"
            for raw in ("{", "[]", "{}", '{"version":"v1.0.0","notes":null}',
                        '{"version":"v2.0.0","notes":"wrong version"}',
                        '{"version":"v1.0.0","previous_version":"bad","notes":""}'):
                path.write_text(raw)
                self.assertIsNone(updater.consume_update_notes(path, "v1.0.0"))
                self.assertFalse(path.exists())
            unrelated = Path(tmp) / "private.json"
            unrelated.write_text("{}")
            self.assertIsNone(updater.consume_update_notes(unrelated, "v1.0.0"))
            self.assertTrue(unrelated.exists())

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
                    updater.download_update(updater.AvailableUpdate("v0.2.0", valid_url), dest, max_attempts=1)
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
