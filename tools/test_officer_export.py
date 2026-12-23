import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from docx import Document
from PIL import Image, ImageChops, ImageDraw

import report_export as rx


class OfficerExportTests(unittest.TestCase):
    def test_legacy_signatures_skip_gendered_placeholders(self):
        data = {"officer_name": "—（女）；Alex（男）", "officer_signer": "Alex"}
        self.assertEqual(rx.officer_signatures(data), "Alex")
        data["officer_name"] += "; —（男） ;Lee（Field）；Kim"
        self.assertEqual(rx.officer_signatures(data), "Alex, Lee（Field）, Kim")
        self.assertEqual(rx.officer_signatures({"officer_name": "—（男）；—（女）"}), rx.EMPTY)
        self.assertEqual(rx.officer_signatures({"officer_name": "—（女）；Lee（男）"}), "Lee（男）")
        self.assertEqual(rx.officer_signatures({"officer_signer": "Alex"}), "Alex")

    def test_partial_rows_and_legacy_columns(self):
        data = {"officers": [{"serial": "002", "sex": "female"}, {},
                             {"name": "A；B", "sex": "male"}, {"name": "C"}]}
        self.assertEqual(rx.officer_rows(data["officers"]),
                         [("—（女）", "002"), ("A；B（男）", "—"), ("C", "—")])
        self.assertEqual(rx.officer_signatures(data), "A；B, C")
        self.assertEqual(rx.officer_signatures({"officers": [{"serial": "002"}]}), rx.EMPTY)
        self.assertEqual(rx.officer_signatures({}), rx.EMPTY)
        legacy = {"officer_name": "A；；C", "officer_serial": "01;02;03;04"}
        self.assertEqual(rx._legacy_officer_rows(legacy),
                         [("A", "01"), ("—", "02"), ("C", "03"), ("—", "04")])
        self.assertEqual(rx.officer_signatures(legacy), "A, C")

    def test_eight_officers(self):
        officers = [{"name": f"Alexandra Montgomery Chen {i}", "serial": f"0000{i}",
                     "sex": "female"} for i in range(8)]
        data = {"officers": officers, "officer_signer": officers[0]["name"],
                "generated_at": "2026-01-01 12:00"}
        signature = ", ".join(person["name"] for person in officers)
        self.assertEqual(rx.officer_signatures(data), signature)
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder) / "sample"
            for fmt in ("txt", "docx", "pdf", "png"):
                rx.export_report(fmt, str(base.with_suffix("." + fmt)), data)
            text = base.with_suffix(".txt").read_text(encoding="utf-8-sig")
            self.assertIn(signature, " ".join(text.split()))
            doc = Document(base.with_suffix(".docx"))
            table = next(t for t in doc.tables if len(t.columns) == 4)
            rows = [(r.cells[1].text, r.cells[3].text) for r in table.rows
                    if "涉案警员" in r.cells[0].text]
            self.assertEqual(rows, rx.officer_rows(officers))
            self.assertEqual(doc.tables[-1].cell(0, 0).text, signature)

            # 验证实际绘制的每一行，签名换行后须完整且位于页脚之前。
            with patch.object(ImageDraw.ImageDraw, "text", autospec=True,
                              side_effect=ImageDraw.ImageDraw.text) as draw:
                preview = rx.preview_image(data, width=1654)
            with Image.open(base.with_suffix(".png")) as page:
                self.assertIsNone(ImageChops.difference(page, preview).getbbox())
            calls = [(c.args[1], c.args[2]) for c in draw.call_args_list]
            positions = {line: xy[1] for xy, line in calls}
            for name, serial in rows:
                self.assertEqual(positions[name], positions[serial])
            lines = [line for (x, y), line in calls if x == 96 and y < positions["涉案警员签字"]
                     and "Alexandra" in line]
            self.assertGreater(len(lines), 1)
            self.assertEqual(" ".join(lines), signature)
