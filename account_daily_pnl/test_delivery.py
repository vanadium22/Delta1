from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from shared_data.io import atomic_json
from .delivery import DESKS, REPORT_NAME, prepare_delivery


FIRST, SECOND, THIRD, FOURTH = DAYS = ["2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"]


class TestRecovery(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.args = SimpleNamespace(wa_output=self.root / "result.json")
        self.missing = {FIRST: list(DESKS)}
        self.outbox = {}
        self.queue = SimpleNamespace(enabled=True, submit=self.submit,
                                     status=lambda key: "accepted" if key in self.outbox else None)
        self.runs = []

    def submit(self, manifest):
        key = manifest["delivery_key"]
        if key in self.outbox:
            self.assertEqual(self.outbox[key], manifest["mail"])
        self.outbox[key] = manifest["mail"]
        return "accepted"

    def build(self, args, root, outputs, now):
        day = args.report_cutoff
        self.runs.append(day)
        args.missing_reports = self.missing.get(day, [])
        return 2 if args.missing_reports else 0

    def cycle(self, count):
        def freeze(outputs):
            day = self.runs[-1]
            return {"delivery_key": day, "mail": {"subject": f"业务收益分拆 汇总-{day}"}}
        with patch("account_daily_pnl.delivery.create_manifest", side_effect=freeze):
            status = prepare_delivery(self.args, self.root, self.root, datetime(2026, 12, 17),
                                      DAYS[:count], self.build, self.queue)
        self.assertEqual(status, 0)
        if self.queue.enabled:
            self.submit(json.loads(self.args.wa_output.read_text(encoding="utf-8")))

    def test_partial_does_not_clear_debt_and_complete_is_submitted_once(self):
        self.missing.clear()
        partial = {"delivery_key": "pending", "mail": {"subject": "【部分数据待核】业务收益分拆 汇总-" + FIRST}}
        with patch("account_daily_pnl.delivery.create_manifest", return_value=partial):
            for _ in range(2):
                prepare_delivery(self.args, self.root, self.root, datetime.now(), DAYS[:2], self.build, self.queue)
                self.submit(json.loads(self.args.wa_output.read_text(encoding="utf-8")))
        self.cycle(3)
        self.cycle(3)
        self.assertEqual(self.runs, [FIRST, FIRST, FIRST, SECOND, SECOND])
        self.assertEqual(list(self.outbox), ["pending", FIRST, SECOND])

    def test_two_desks_one_notice_then_backfill_before_current(self):
        self.cycle(2)
        self.missing[FIRST] = [DESKS[1]]
        self.cycle(2)
        self.assertEqual(len(self.outbox), 1)
        notice = next(iter(self.outbox.values()))
        self.assertEqual(notice["body"].count("盈亏统计_2026-12-15_linear_real.xlsx"), 1)
        self.assertTrue(all(d in notice["body"] for d in DESKS))
        self.missing.clear()
        self.cycle(3)
        self.assertEqual(list(self.outbox)[1:], [FIRST, SECOND])
        self.cycle(3)
        self.assertEqual(self.runs, [FIRST, FIRST, FIRST, SECOND, SECOND])
        self.assertEqual(len(self.outbox), 3)

    def test_previous_release_and_several_pending_dates(self):
        atomic_json(self.root / REPORT_NAME, {"requested_date": FIRST, "desk_days": {DESKS[0]: "2026-12-14"}})
        self.missing[SECOND] = ["策略台"]
        self.cycle(3)
        self.assertEqual(len(self.outbox), 2)
        self.missing.clear()
        self.cycle(4)
        self.assertEqual(list(self.outbox)[2:], [FIRST, SECOND, THIRD])

    def test_same_day_repair_and_new_missing_source(self):
        self.cycle(2)
        self.missing[FIRST].append("策略台")
        self.cycle(2)
        self.assertEqual(len(self.outbox), 2)
        self.assertNotIn("linear_real", list(self.outbox.values())[1]["body"])
        self.missing.clear()
        self.cycle(2)
        self.cycle(3)
        self.assertEqual(self.runs, [FIRST, FIRST, FIRST, SECOND])
        self.assertEqual(list(self.outbox)[-2:], [FIRST, SECOND])

    def test_unrepaired_day_does_not_block_latest_or_repeat_notice(self):
        self.cycle(2)
        self.cycle(3)
        self.assertEqual(len(self.outbox), 2)
        self.assertIn(SECOND, self.outbox)
        self.missing.clear()
        self.cycle(4)
        self.assertEqual(list(self.outbox)[-2:], [FIRST, THIRD])

    def test_preview_does_not_send_or_consume_pending(self):
        self.cycle(2)
        self.queue.enabled = False
        self.missing.clear()
        self.cycle(3)
        self.assertEqual(len(self.outbox), 1)
        self.queue.enabled = True
        self.cycle(3)
        self.assertEqual(list(self.outbox)[1:], [FIRST, SECOND])

    def test_retry_after_queue_exception(self):
        self.cycle(2)
        self.missing.clear()
        self.queue.submit = lambda manifest: self.fail("模拟队列中断")
        with self.assertRaisesRegex(AssertionError, "模拟队列中断"):
            self.cycle(3)
        self.queue.submit = self.submit
        self.cycle(3)
        self.assertEqual(list(self.outbox)[1:], [FIRST, SECOND])
