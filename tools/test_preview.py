# -*- coding: utf-8 -*-
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

import lapd_report_app as app
import report_export as rx


class MainWindowTests(unittest.TestCase):
    def test_windows_placement_accounts_for_frame_and_taskbar(self):
        for work, expected in (
            ((0, 0, 1024, 728), "1008x689+0+0"),
            ((40, 0, 1920, 1080), "1500x940+222+50"),
        ):
            with self.subTest(work=work):
                root = Mock()
                root.winfo_screenwidth.return_value = work[2]
                root.winfo_screenheight.return_value = work[3]
                root.winfo_ismapped.return_value = False
                root.winfo_width.return_value = 900
                root.winfo_height.return_value = 600
                with patch.object(app.sys, "platform", "win32"), patch.object(
                    app, "_window_bounds", return_value=(work, (10, 20, 926, 659))
                ):
                    app._center_main_window(root)
                    root.bind.call_args.args[1](SimpleNamespace(widget=root))
                    root.after_idle.call_args.args[0]()
                root.geometry.assert_called_with(expected)


class PreviewTests(unittest.TestCase):
    def setUp(self):
        root = tk.Tk()
        self.addCleanup(root.destroy)
        self.enterContext(patch.object(app, "_ROUND_CACHE", {}))
        root.geometry("800x550")
        self.panel = app.PreviewPanel(root, dict, None)
        self.panel.pack(fill=tk.BOTH, expand=True)
        root.update()
        if self.panel._job is not None:
            self.panel.after_cancel(self.panel._job)
            self.panel._job = None

        page = Image.new("RGB", (600, 800))
        source = patch.object(rx, "_build_page_image", return_value=page)
        self.build_page = source.start()
        self.addCleanup(source.stop)

    def test_tall_page_has_pixel_budget_and_shows_rendered_scale(self):
        panel = self.panel
        self.build_page.return_value = Image.new("RGB", (600, 7000))
        panel.render()
        width, height = panel._photo.width(), panel._photo.height()
        fit = panel.canvas.winfo_width() - 40
        self.assertLess(width, fit)
        self.assertLessEqual(width * height, panel.MAX_RENDER_PIXELS)
        self.assertIn(f"{width / fit:.0%}", panel._hint.cget("text"))
        self.assertIn("已达尺寸上限", panel._hint.cget("text"))

    def test_failed_photo_conversion_keeps_old_preview_and_allows_retry(self):
        panel = self.panel
        with patch.object(app.ImageTk, "PhotoImage", side_effect=tk.TclError), \
                patch.object(app.traceback, "print_exc"):
            panel.render()
            self.assertIsNone(panel._photo)
            self.assertEqual(panel._hint.cget("text"), "预览加载失败")

        panel.render()
        before = panel._photo
        old_hint = panel._hint.cget("text")
        panel._zoom_at(SimpleNamespace(x=260, y=230), 0.1)
        self.assertEqual(panel._hint.cget("text"), old_hint)
        with patch.object(app.ImageTk, "PhotoImage", side_effect=tk.TclError), \
                patch.object(app.traceback, "print_exc"):
            panel._flush_zoom_render()
        self.assertIs(panel._photo, before)
        self.assertIn("当前显示旧画面", panel._hint.cget("text"))
        self.assertIsNone(panel._zoom_anchor)

        panel.reset_zoom()
        self.assertIsNotNone(panel._job)
        panel.after_cancel(panel._job)
        panel.render()
        self.assertIsNot(panel._photo, before)
        self.assertEqual(panel._hint.cget("text"), old_hint)

    def test_only_anchored_zoom_is_flushed_before_pan(self):
        panel = self.panel
        start = SimpleNamespace(x=260, y=230, delta=-120)
        moved = SimpleNamespace(x=240, y=230)
        panel.render()
        panel.schedule()
        form_job = panel._job
        panel._drag_start(start)
        self.assertEqual(panel._job, form_job)
        panel._drag_move(moved)
        panel._pan(start)
        self.assertEqual(panel._job, form_job)
        panel._drag_end(moved)

        panel._zoom_at(start, 0.6)
        panel._pan(start)
        self.assertIsNone(panel._job)
        panel._drag_start(start)
        panel._drag_move(moved)
        self.assertGreater(panel.canvas.xview()[0], 0)

        panel._zoom_at(start, 0.1)
        panel._drag_move(SimpleNamespace(x=220, y=230))
        self.assertIsNone(panel._job)
        self.assertIsNone(panel._zoom_anchor)


if __name__ == "__main__":
    unittest.main()
