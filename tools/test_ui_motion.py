"""Exercise the spring model and native Tk event bindings without a network."""
import math
import os
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

import ui_motion as motion
from institution import SHERIFF_PALETTE


class SpringTests(unittest.TestCase):
    def test_presets_converge_after_interrupted_motion(self):
        for preset in (motion.FOLLOW, motion.SETTLE, motion.LEAD, motion.TRAIL, motion.POP, motion.SOFT):
            with self.subTest(preset=preset):
                s = motion.Spring(0, preset)
                s.target = 100
                s.step(.04)
                s.target = -2
                for dt in [.001, .8, .016] * 60:
                    active = s.step(dt)
                    self.assertTrue(math.isfinite(s.velocity) and abs(s.value) < 150)
                    if not active:
                        break
                self.assertEqual((s.value, s.velocity), (-2, 0))

    def test_motion_override(self):
        for value, expected in (("1", True), ("0", False)):
            with patch.dict(os.environ, EOSA_REDUCED_MOTION=value):
                self.assertEqual(motion.prefers_reduced_motion(), expected)


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, EOSA_REDUCED_MOTION="0"))
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)
        self.var = tk.StringVar(self.root, "PDF")
        self.command = Mock()
        self.btn = motion.MotionButton(self.root, "Export", self.command, variant="primary", magnetic=True)
        self.switch = motion.SegmentedSwitch(self.root, ["PDF", "PNG", "TXT"], self.var, self.command)
        self.btn.pack()
        self.switch.pack()
        self.root.update()

    def test_compatibility_and_keyboard(self):
        b = self.btn
        b.config(state="disabled", text="Wait")
        b.invoke()
        self.command.assert_not_called()
        self.assertTrue(b.instate(["disabled"]))
        self.assertEqual(b["text"], "Wait")
        b.configure(state="normal", text="Go", foreground="#123456")
        self.assertEqual(b.cget("fg"), "#123456")
        self.assertTrue(b.instate(["!disabled"]))
        self.assertEqual(b["command"], self.command)
        b.set_palette(SHERIFF_PALETTE)
        self.assertEqual(b["background"], SHERIFF_PALETTE.primary)
        b.focus_force()
        self.root.update()
        b.event_generate("<Return>")
        b.event_generate("<space>")
        self.assertTrue(b.focused)
        self.assertEqual(self.command.call_count, 2)

    def test_mode_lifecycle(self):
        b = self.btn
        width = b.winfo_width()
        self.assertEqual(b.mode, "idle")
        b.set_mode("loading")
        self.assertTrue(b.job)
        b.set_mode("success", "Done")
        self.assertEqual(b.mode, "success")
        self.root.after(1500, self.root.quit)
        self.root.mainloop()
        self.assertEqual(b.mode, "idle")
        self.assertEqual(b.winfo_width(), width)
        self.assertIsNone(b.reset_job)

    def test_switch_bidirectional_edges_and_variable(self):
        s = self.switch
        s.focus_force()
        self.root.update()
        s.event_generate("<Right>")
        self.assertEqual(self.var.get(), "PNG")
        self.command.assert_called_once_with("PNG")
        self.assertEqual((s.left.preset, s.right.preset), (motion.TRAIL, motion.LEAD))
        s.event_generate("<Left>")
        self.assertEqual((s.left.preset, s.right.preset), (motion.LEAD, motion.TRAIL))
        self.var.set("TXT")
        self.assertEqual(s.index, 2)
        s.event_generate("<Button-1>", x=15, y=18)
        self.assertEqual(self.var.get(), "PDF")

    def test_reduced_motion_skips_animation_clock(self):
        with patch.dict(os.environ, EOSA_REDUCED_MOTION="1"):
            s = motion.SegmentedSwitch(self.root, ["PDF", "TXT"], self.var)
            b = motion.MotionButton(self.root)
            self.var.set("TXT")
            self.assertEqual((s.left.value, s.right.value), (1, 2))
            self.assertIsNone(s.job)
            b.set_mode("loading")
            self.assertIsNone(b.job)
            b.set_mode("success")
            self.assertEqual(b.icon.value, 1)
            self.assertIsNone(b.job)

    def test_destroy_cancels_callbacks_and_trace(self):
        self.btn.set_mode("success")
        self.var.set("PNG")
        pending = [self.btn.reset_job, self.btn.job, self.switch.job]
        self.assertTrue(all(pending))
        self.btn.destroy()
        self.switch.destroy()
        self.assertFalse(self.var.trace_info())
        self.assertTrue(set(pending).isdisjoint(self.root.tk.call("after", "info")))
