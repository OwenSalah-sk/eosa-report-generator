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

    def test_interface_badge_does_not_override_report_or_upload(self):
        badge = self.folder / "seal_128.png"
        report = self.folder / "seal.png"
        for path in (badge, report):
            Image.new("RGB", (10, 10)).save(path)
        custom = replace(profiles.DEFAULT, logo=profiles.import_logo(report))
        with patch.object(rx, "resource_path", side_effect=lambda name: str(self.folder / Path(name).name)):
            self.assertEqual(logo_path(profiles.DEFAULT, interface=True), str(badge))
            self.assertEqual(logo_path(profiles.DEFAULT), str(report))
            self.assertEqual(logo_path(custom, interface=True), str(self.folder / custom.logo))
            badge.write_bytes(b"invalid")
            self.assertEqual(logo_path(profiles.DEFAULT, interface=True), str(report))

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
