import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reportlab.platypus import Paragraph

import report_export as rx


class PdfPaginationTests(unittest.TestCase):
    def test_long_sections_keep_headers_text_and_signatures(self):
        # 记录实际绘制到每一页的段落，避免仅凭文件生成成功判断内容完整。
        pages = {}
        original_draw = Paragraph.draw

        def record(paragraph):
            page = paragraph.canv.getPageNumber()
            pages.setdefault(page, []).append(paragraph.getPlainText())
            return original_draw(paragraph)

        data = {"officer_signer": "Li"}
        sections = list(zip(rx.TEXT_BLOCKS, ("PROP", "CASE", "NEXT")))
        for (_, key), prefix in sections:
            data[key] = "\n".join(f"{prefix}{i:04d} 中文 & English" for i in range(100))

        with tempfile.TemporaryDirectory() as folder, patch.object(Paragraph, "draw", record):
            rx.export_pdf(str(Path(folder) / "report.pdf"), data)

        all_text = "".join(text for page in pages.values() for text in page)
        for (title, _), prefix in sections:
            with self.subTest(section=title):
                pattern = prefix + r"\d{4}"
                self.assertEqual(re.findall(pattern, all_text),
                                 [f"{prefix}{i:04d}" for i in range(100)])
                self.assertGreater(all_text.count(title), 1)
                for page in pages.values():
                    text = "".join(page)
                    self.assertEqual(title in text, bool(re.search(pattern, text)))
        self.assertEqual(all_text.count("Li"), 1)
        self.assertIn("Li", pages[max(pages)])
