"""Exercise the interactive rerun without opening windows or contacting the queue."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from . import __main__ as app
from .resend import confirm_send, show_resend


DAY = "2026-12-15"


class ManualRerunTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.argv = ["--rerun-ui", "--data", temp.name, "--output", temp.name]
        self.report = ({"day": DAY, "key": "a" * 64, "generated": "now"}, {"subject": DAY})
        self.start_patch(patch.object(app, "trading_days", return_value=(
            ["2026-12-07", "2026-12-08", DAY, "2026-12-16"], DAY)))
        self.run_job = self.start_patch(patch.object(app, "run", return_value=0))
        self.latest = self.start_patch(patch("account_daily_pnl.resend.latest_report", return_value=self.report))

    def start_patch(self, p):
        self.addCleanup(p.stop)
        return p.start()

    def test_dates_and_full_report(self):
        with patch("builtins.input", side_effect=["bad", "20261207", "20261213", "20261216", "20261215"]), \
                patch("account_daily_pnl.resend.show_resend", return_value=0) as confirm:
            self.assertEqual(app.main(self.argv), 0)
            self.run_job.assert_called_once()
            args = self.run_job.call_args.args[0]
            self.assertEqual(args.date, DAY)
            self.assertTrue(args.company_run)
            self.assertFalse(args.only_day)
            confirm.assert_called_once()
            self.assertEqual(confirm.call_args.kwargs["rerun"], self.report)

    def test_cancel_failure_and_stale_date_never_prompt(self):
        with patch("builtins.input", side_effect=["", DAY, DAY]), \
                patch("account_daily_pnl.resend.show_resend") as confirm:
            self.assertEqual(app.main(self.argv), 0)
            self.run_job.assert_not_called()
            self.run_job.return_value = 2
            self.assertEqual(app.main(self.argv), 2)
            self.latest.assert_not_called()
            self.run_job.return_value = 0
            self.latest.return_value = ({"day": "2026-12-14"}, {})
            self.assertEqual(app.main(self.argv), 1)
            confirm.assert_not_called()

    def test_dialog_defaults_to_no_send_and_rechecks_after_confirmation(self):
        api = Mock()
        api.preview.return_value = {"subject": DAY}
        api.send.return_value = {"id": "mock", "status": "queued"}
        task = {"program": str(self.root / "收益统计.cmd"), "result_mail": "queue"}
        tasks = Mock()
        tasks.return_value.tasks.return_value = [task]
        modules = {"mail_app": SimpleNamespace(pipeline_api=api),
                   "mail_app.store": SimpleNamespace(Store=Mock()),
                   "mail_app.work": SimpleNamespace(WorkTasks=tasks)}

        def prompt():
            return show_resend(self.root, self.root, self.root, self.root, rerun=self.report)
        with (patch.dict("sys.modules", modules),
              patch("account_daily_pnl.resend.confirm_send", side_effect=[False, True, True, True]) as confirm):
            self.assertEqual(prompt(), 0)
            self.assertIn(DAY, confirm.call_args.args[1])
            api.send.assert_not_called()
            self.latest.return_value = ({"day": DAY, "key": "changed"}, {})
            with self.assertRaisesRegex(ValueError, "已更新"):
                prompt()
            api.send.assert_not_called()
            self.latest.return_value = self.report
            self.assertEqual(prompt(), 0)
            api.send.assert_called_once()
            self.assertEqual(api.send.call_args.args[1]["mail"], self.report[1])

            api.send.side_effect = OSError("queue")
            with self.assertRaisesRegex(RuntimeError, "入队结果未确认"):
                prompt()
            self.assertEqual(api.send.call_count, 2)
            self.assertEqual(confirm.call_count, 4)

    def test_offscreen_qt_does_not_control_native_dialog(self):
        with (patch.dict("os.environ", {"QT_QPA_PLATFORM": "offscreen"}),
              patch("ctypes.WinDLL", create=True) as dll, patch("builtins.input") as console):
            box = dll.return_value.MessageBoxW
            for result in (7, 2, 6):
                box.return_value = result
                self.assertEqual(confirm_send("确认", DAY), result == 6)
            flags = box.call_args.args[-1]
            self.assertEqual(flags & 0xF, 3)
            self.assertEqual(flags & 0x300, 0x100)
            self.assertEqual(flags & 0x50000, 0x50000)
            console.assert_not_called()

    def test_dialog_failure_requires_explicit_interactive_yes(self):
        with (patch("account_daily_pnl.resend.native_confirm", side_effect=OSError("no desktop")),
              patch("sys.stdin") as terminal,
              patch("builtins.input", side_effect=["", "N", "yes", EOFError(), "y", "Y"]) as console):
            terminal.isatty.return_value = False
            self.assertFalse(confirm_send("确认", DAY))
            console.assert_not_called()
            terminal.isatty.return_value = True
            for expected in (False, False, False, False, True, True):
                self.assertEqual(confirm_send("确认", DAY), expected)

    def test_workbench_preview_failure_never_offers_unverified_send(self):
        with (patch("account_daily_pnl.resend.prepare_preview", side_effect=ValueError("任务缺失")),
              patch("account_daily_pnl.resend.confirm_send") as confirm):
            with self.assertRaisesRegex(ValueError, "工作台发送预览失败.*任务缺失"):
                show_resend(self.root, self.root, self.root, self.root, rerun=self.report)
            confirm.assert_not_called()
