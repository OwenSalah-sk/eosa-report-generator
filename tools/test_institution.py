import json
import tempfile
import unittest
from base64 import b64encode
from dataclasses import asdict, replace
from hashlib import sha256
from io import BytesIO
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
    def test_institution_palettes_follow_the_display_abbreviation(self):
        for short, primary, interaction, accent in (
            ("LAPD", "#0A2A43", "#17456A", "#B08D3F"),
            ("LSPD", "#0A2A43", "#17456A", "#B08D3F"),
            ("LASD", "#1B4D3E", "#4B5320", "#C5A253"),
            ("LSSD", "#1B4D3E", "#4B5320", "#C5A253"),
            ("CHP", "#002147", "#003DA5", "#C5A047"),
            ("SAHP", "#002147", "#003DA5", "#C5A047"),
        ):
            with self.subTest(short=short):
                palette = replace(profiles.DEFAULT, short=short).palette
                self.assertEqual((palette.primary, palette.interaction, palette.accent), (primary, interaction, accent))

    def test_public_catalog_matches_the_versioned_release(self):
        record = json.loads((profiles.BUNDLED_ASSETS / "institutions.json").read_text(encoding="utf-8"))
        released = {row["short"]: profiles.Institution(**row) for row in record["institutions"]}
        first = next(iter(released.values()))
        catalog = profiles.PublishedCatalog()
        self.addCleanup(catalog.close)
        self.assertEqual(catalog.load(), released)
        local = self.folder / f"profile-{first.short}.json"
        local.write_text(json.dumps(asdict(replace(first, departments=("未发布部门",)))), encoding="utf-8")
        with patch("pathlib.Path.home", return_value=self.folder):
            catalog = profiles.PublishedCatalog()
            self.addCleanup(catalog.close)
            self.assertEqual(catalog.load()[first.short].departments, first.departments)

    def test_release_catalog_validates_duplicate_institutions_and_departments(self):
        path = self.folder / "institutions.json"
        profile = asdict(profiles.DEFAULT)
        for rows, message in (([profile, profile], "简称不能重复"),
                              ([{**profile, "departments": ["巡逻部", "巡逻部"]}], "部门名称不能重复")):
            with self.subTest(message=message):
                path.write_text(json.dumps({"version": 1, "institutions": rows, "resources": {}}),
                                encoding="utf-8")
                with self.assertRaisesRegex(ValueError, message):
                    profiles.PublishedCatalog(path)

    def test_release_catalog_uses_only_published_branding_and_verifies_resources(self):
        image = BytesIO()
        Image.new("RGB", (16, 16), "blue").save(image, format="PNG")
        contents = image.getvalue()
        charges = json.dumps([{"zh": "测试", "code": "T01"}]).encode()
        logo = sha256(contents).hexdigest() + ".png"
        library = sha256(charges).hexdigest() + ".json"
        updated = replace(profiles.DEFAULT, logo=logo, library=library)
        path = self.folder / "institutions.json"
        record = {"version": 1, "institutions": [asdict(updated)], "resources": {
            logo: b64encode(contents).decode("ascii"),
            library: b64encode(charges).decode("ascii"),
        }}
        path.write_text(json.dumps(record), encoding="utf-8")
        catalog = profiles.PublishedCatalog(path)
        self.addCleanup(catalog.close)
        self.assertEqual(catalog.load()["LSPD"], updated)
        self.assertEqual(Path(logo_path(updated, catalog)).read_bytes(), contents)
        self.assertEqual(rx.load_penal_code(catalog.asset(library))[0]["code"], "T01")
        self.assertIsNone(catalog.asset("unpublished.png"))
        self.assertEqual(logo_path(profiles.DEFAULT, catalog),
                         str(profiles.BUNDLED_ASSETS / "lspd-brand.png"))
        record["resources"][logo] = "YQ=="
        path.write_text(json.dumps(record), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "校验失败"):
            profiles.PublishedCatalog(path)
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
