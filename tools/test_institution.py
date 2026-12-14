import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from docx import Document
from PIL import Image
from reportlab.pdfgen.canvas import Canvas

import institution as profiles
import report_export as rx
from institution_entry import logo_path


class InstitutionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        directory = patch.object(profiles, "PROFILE_DIR", self.folder)
        directory.start()
        self.addCleanup(directory.stop)

    def test_conflicting_creates_and_stale_updates(self):
        first = replace(profiles.SHERIFF, short="TEST")
        second = replace(first, name_cn="新区分局")
        profiles.save_profile(first)
        with self.assertRaises(profiles.ProfileConflict):
            profiles.save_profile(second)
        profiles.save_profile(second, first)
        with self.assertRaises(profiles.ProfileConflict):
            profiles.save_profile(replace(first, prefix="CAD"), first)
        self.assertEqual(profiles.load_profiles()[first.short], second)
        profiles.save_profile(replace(profiles.DEFAULT, logo=""), profiles.DEFAULT)
        with self.assertRaises(profiles.ProfileConflict):
            profiles.save_profile(profiles.DEFAULT, profiles.DEFAULT)

    def test_read_only_selection_does_not_create_directory_or_lock(self):
        for folder in (self.folder, self.folder / "missing"):
            with patch.object(profiles, "PROFILE_DIR", folder), patch.object(Path, "mkdir", side_effect=PermissionError):
                with profiles.profile_lock(read_only=True):
                    self.assertEqual(profiles.load_profiles()["LSPD"], profiles.DEFAULT)
                self.assertFalse((folder / ".profiles.lock").exists())
                with self.assertRaises(PermissionError):
                    profiles.save_profile(profiles.DEFAULT, profiles.DEFAULT)

    def test_assets_are_committed_only_with_profile(self):
        source = self.folder / "source.png"
        Image.new("RGB", (16, 16)).save(source)
        logo, image = profiles.prepare_logo(source)
        library, entries = profiles.prepare_library([{"zh": "测试"}])
        pending = {logo: image, library: entries}
        profile = replace(profiles.DEFAULT, logo=logo, library=library)
        self.assertEqual(list(self.folder.iterdir()), [source])
        with self.assertRaises(profiles.ProfileConflict):
            profiles.save_profile(profile, pending=pending)
        self.assertFalse((self.folder / logo).exists())
        self.assertFalse((self.folder / library).exists())

        shared = replace(profiles.SHERIFF, logo=logo)
        profiles.save_profile(shared, profiles.SHERIFF, pending=pending)
        self.assertFalse((self.folder / library).exists())
        store = profiles._store

        def fail_profile(filename, content):
            if filename.startswith("profile-"):
                raise OSError("配置写入失败")
            return store(filename, content)

        with patch.object(profiles, "_store", side_effect=fail_profile), self.assertRaises(OSError):
            profiles.save_profile(profile, profiles.DEFAULT, pending=pending)
        self.assertEqual((self.folder / logo).read_bytes(), image)
        self.assertFalse((self.folder / library).exists())
        self.assertEqual(profiles.load_profiles()["LSPD"], profiles.DEFAULT)
        profiles.save_profile(profile, profiles.DEFAULT, pending=pending)
        self.assertEqual((self.folder / library).read_bytes(), entries)

    def test_interface_badge_does_not_override_report_or_upload(self):
        badge = self.folder / "seal_128.png"
        report = self.folder / "seal.png"
        for path in (badge, report):
            Image.new("RGB", (10, 10)).save(path)
        logo, content = profiles.prepare_logo(report)
        custom = replace(profiles.DEFAULT, logo=logo)
        profiles.save_profile(custom, profiles.DEFAULT, pending={logo: content})
        with patch.object(rx, "resource_path", side_effect=lambda name: str(self.folder / Path(name).name)):
            self.assertEqual(logo_path(profiles.DEFAULT, interface=True), str(badge))
            self.assertEqual(logo_path(profiles.DEFAULT), str(report))
            self.assertEqual(logo_path(custom, interface=True), str(self.folder / custom.logo))
            badge.write_bytes(b"invalid")
            self.assertEqual(logo_path(profiles.DEFAULT, interface=True), str(report))

    def test_rebuild_requires_confirmation_and_preserves_original(self):
        custom = replace(profiles.SHERIFF, short="TEST")
        for profile, content in ((custom, b""), (profiles.DEFAULT, b"\xffbroken")):
            path = self.folder / f"profile-{profile.short}.json"
            path.write_bytes(content)
            damaged = {}
            original = profiles.load_profiles(damaged=damaged).get(profile.short)
            with self.assertRaises(profiles.ProfileConflict):
                profiles.save_profile(profile, original)
            self.assertEqual(path.read_bytes(), content)
            profiles.save_profile(profile, original, recover=damaged[profile.short])
            backup, = self.folder.glob(path.name + ".*.bak")
            self.assertEqual(backup.read_bytes(), content)
            self.assertEqual(profiles.load_profiles()[profile.short], profile)

    def test_recovery_cannot_overwrite_a_concurrent_repair(self):
        profile = replace(profiles.SHERIFF, short="TEST")
        path = self.folder / "profile-TEST.json"
        path.write_bytes(b"{broken")
        snapshot = path.read_bytes()
        path.write_bytes(b"{changed")
        with self.assertRaises(profiles.ProfileConflict):
            profiles.save_profile(profile, recover=snapshot)
        profiles.save_profile(profile, recover=path.read_bytes())
        with self.assertRaises(profiles.ProfileConflict):
            profiles.save_profile(replace(profile, prefix="CAD"), recover=snapshot)
        self.assertEqual(profiles.load_profiles()[profile.short], profile)

    def test_deep_json_allows_fallback_and_rejects_import(self):
        path = self.folder / "deep.json"
        path.write_text('{"charges":[{"zh":"Test"}],"metadata":' + '[' * 10000 + ']' * 10000 + '}')
        self.assertEqual(rx.load_penal_code(path), [])
        with self.assertRaisesRegex(ValueError, "未找到有效法条"):
            profiles.prepare_library(rx.load_penal_code(path, for_import=True))

    def test_invalid_charge_fields_rejected_on_import_but_safe_in_existing_library(self):
        path = self.folder / "charges.json"
        for key, char in (("zh", "\x00"), ("en", "\ud800"), ("code", "\ufffe"), ("volume", "\x0b")):
            entries = [{"zh": "正常"}, {"zh": "测试", key: "Test" + char}]
            path.write_text(json.dumps({"charges": entries}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, f"第 2 条.*{key}.*DOCX"):
                rx.load_penal_code(path, for_import=True)
            with self.assertRaises(ValueError):
                profiles.prepare_library(entries)
            self.assertEqual(rx.load_penal_code(path)[1][key], "Test�")
        self.assertEqual(list(self.folder.iterdir()), [path])

    def test_legacy_charge_copies_export_without_mutating_draft(self):
        data = {"suspects": [{"charges_list": ["Test\x01A", "Valid 😀"]}, {"charges": "Old\uffffB"}]}
        path = self.folder / "legacy.docx"
        rx.export_docx(str(path), data)
        body = Document(path).element.body.xml
        for label in ("Test�A", "Valid 😀", "Old�B"):
            self.assertIn(label, body)
        self.assertEqual(data["suspects"][0]["charges_list"][0], "Test\x01A")

    def test_edited_lspd_filename(self):
        data = {"case_no": "DR-2026-0001", "institution": replace(profiles.DEFAULT, logo="")}
        for fmt, (ext, _) in rx.EXPORTERS.items():
            self.assertEqual(rx.default_filename(data, fmt), data["case_no"] + ext)

    def test_serial_prefix_does_not_relabel_officer(self):
        data = {"institution": replace(profiles.DEFAULT, prefix="SERIAL")}
        text = rx.build_text(data)
        self.assertEqual(text.count("案件编号 - SERIAL NUMBER"), 1)
        self.assertEqual(text.count("警号 - SERIAL NUMBER"), 1)
        path = self.folder / "serial.docx"
        rx.export_docx(str(path), data)
        body = Document(path).element.body.xml
        self.assertEqual(body.count("案件编号"), 2)
        self.assertEqual(body.count("警号"), 1)

    def test_pdf_footer_baselines(self):
        long_name = "Metropolitan Regional Investigation and Enforcement Bureau"
        for profile in (profiles.DEFAULT, replace(profiles.DEFAULT, name_en=long_name)):
            with patch.object(Canvas, "drawString", autospec=True, side_effect=Canvas.drawString) as left, \
                    patch.object(Canvas, "drawCentredString", autospec=True,
                                 side_effect=Canvas.drawCentredString) as center:
                rx.export_pdf(str(self.folder / "report.pdf"), {"institution": profile})
            footer = next(call.args[2] for call in left.call_args_list if call.args[3] == profile.footer)
            stamp = next(call.args[2] for call in center.call_args_list if call.args[3].startswith("Generated "))
            if profile == profiles.DEFAULT:
                self.assertEqual(footer, stamp)
            else:
                self.assertGreater(footer - stamp, 7)
                self.assertGreater(stamp, 0)
