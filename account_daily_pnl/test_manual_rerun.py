"""Exercise the interactive rerun without opening windows or contacting the queue."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from . import __main__ as app
from .resend import show_resend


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
        api, widgets = Mock(), Mock()
        api.preview.return_value = {"subject": DAY}
        api.send.return_value = {"id": "mock"}
        task = {"program": str(self.root / "收益统计.cmd"), "result_mail": "queue"}
        tasks = Mock()
        tasks.return_value.tasks.return_value = [task]
        modules = {"mail_app": SimpleNamespace(pipeline_api=api),
                   "mail_app.store": SimpleNamespace(Store=Mock()),
                   "mail_app.work": SimpleNamespace(WorkTasks=tasks),
                   "PySide6.QtCore": SimpleNamespace(Qt=Mock()), "PySide6.QtWidgets": widgets}
        box = widgets.QMessageBox.return_value
        send, cancel = object(), object()
        box.addButton.side_effect = [send, cancel] * 3
        box.clickedButton.side_effect = [cancel, send, send]
        def prompt():
            return show_resend(self.root, self.root, self.root, self.root, rerun=self.report)
        with patch.dict("sys.modules", modules):
            self.assertEqual(prompt(), 0)
            box.setDefaultButton.assert_called_once_with(cancel)
            api.send.assert_not_called()
            self.latest.return_value = ({"day": DAY, "key": "changed"}, {})
            with self.assertRaisesRegex(ValueError, "已更新"):
                prompt()
            api.send.assert_not_called()
            self.latest.return_value = self.report
            self.assertEqual(prompt(), 0)
            api.send.assert_called_once()
            self.assertEqual(api.send.call_args.args[1]["mail"], self.report[1])
