"""Offline Work Automation integration, using an isolated queue without SMTP."""
from contextlib import redirect_stdout
from datetime import date
import hashlib
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from . import oci_resend as mod


class ResendTests(unittest.TestCase):
    day = date(2026, 12, 23)

    def setUp(self):
        try:
            root = mod.find_work_automation(mod.PROGRAM.parent)
        except ValueError:
            self.skipTest("Work Automation not installed")
        sys.path.insert(0, str(root))
        self.addCleanup(sys.path.remove, str(root))
        from mail_app import pipeline_api
        from mail_app.store import Store
        from mail_app.work import WorkTasks
        self.api = pipeline_api
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name).resolve()
        self.service = Store(folder)
        WorkTasks(self.service)
        self.image = folder / "returns.png"
        data = b"fixture"
        self.image.write_bytes(data)
        attachment = dict(path=str(self.image), size=len(data), sha256=hashlib.sha256(data).hexdigest(),
                          content_type="image/png", content_id="returns@oci", also_attach=True)
        token = "oci-2026-12-23-2026-12-22"
        key = "work-" + hashlib.sha256(("task:" + token).encode()).hexdigest()
        mail = dict(to=["default@example.com"], bcc=["private@example.com"], subject="OCI",
                    body="plain", html_body='<p>cards</p><img src="cid:returns@oci">', attachments=[attachment])
        self.request = dict(idempotency_key=key, mail=mail, subject_prefix="D1",
                            mail_overrides=dict(to=["first@example.com"], cc=["cc@example.com"]))
        self.source = self.api.send(self.service, self.request)["id"]
        self.service.finish_mail(self.source, "accepted")
        result = dict(mail_manifest=dict(delivery_key=token, mail=mail), delivery=dict(request_key=key))
        with self.service.connect() as db:
            db.execute("""INSERT INTO work_runs(id,task_id,batch_key,spec,status,created,result)
                          VALUES('r','task','b',?,'success','today',?)""",
                       (json.dumps(dict(program=str(mod.PROGRAM))), json.dumps(result)))
        output = redirect_stdout(StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)

    def messages(self):
        with self.service.connect() as db:
            return [json.loads(r[0]) for r in db.execute("SELECT payload FROM outbox ORDER BY rowid")]

    def test_new_only_and_automatic_key(self):
        raw = "FIRST@example.com,cc@example.com,private@example.com,new@example.com,NEW@example.com"
        mod.resend(self.service, self.day, raw, confirm=lambda _: "no")
        self.assertEqual(len(self.messages()), 1)
        mod.resend(self.service, self.day, raw, confirm=lambda _: "YES")
        mod.resend(self.service, self.day, "other@example.com,new@example.com", confirm=lambda _: "YES")
        mod.resend(self.service, self.day, raw, confirm=lambda _: self.fail("already queued"))
        original, new, other = self.messages()
        for payload, name in [(new, "new"), (other, "other")]:
            self.assertEqual(payload["to"], [name + "@example.com"])
            self.assertFalse(payload["cc"] or payload["bcc"])
            for field in ["subject", "body", "html_body", "attachments"]:
                self.assertEqual(payload[field], original[field])
        self.assertEqual(self.api.send(self.service, self.request)["id"], self.source)
        with self.assertRaisesRegex(ValueError, "同一发送键"):
            self.api.send(self.service, dict(self.request, mail=dict(self.request["mail"], body="changed")))
        self.assertEqual(len(self.messages()), 3)

    def test_explicit_repeat(self):
        for _ in range(2):
            mod.resend(self.service, self.day, "first@example.com", batch="repeat1", confirm=lambda _: "YES")
        self.assertEqual(len(self.messages()), 2)

    def test_reject_unconfirmed_or_changed(self):
        for status in ["partial", "uncertain", "queued", "sending", "failed"]:
            self.service.finish_mail(self.source, status)
            with self.assertRaises(ValueError):
                mod.resend(self.service, self.day, "new@example.com", confirm=lambda _: "YES")
        self.service.finish_mail(self.source, "accepted")
        with self.assertRaises(ValueError):
            mod.original(self.service, date(2026, 12, 22))
        self.image.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            mod.resend(self.service, self.day, "new@example.com", confirm=lambda _: "YES")
        self.assertEqual(len(self.messages()), 1)

    def configure_daily(self, address="new@example.com"):
        spec = dict(program=str(mod.PROGRAM), result_mail="queue", enabled=True,
                    schedule=dict(type="weekdays", time="09:10"), subject_prefix="D1",
                    mail_overrides=dict(to=["first@example.com", address], cc=["team@example.com"],
                                        body="old template"))
        with self.service.connect() as db:
            db.execute("INSERT OR REPLACE INTO work_tasks VALUES('task',?,NULL,'today')", (json.dumps(spec),))

    def test_full_correction_recomputes_and_keeps_current_list(self):
        from . import oci_correction as fix
        from datetime import datetime
        from unittest.mock import patch
        self.configure_daily()
        now = datetime(2026, 12, 23, 10)
        folder = self.service.root
        opening = folder/"opening.json"
        opening.write_text(json.dumps(dict(day="2026-12-21", positions={"600000.SH":100}, cost=1000)))
        days = fix.daily.app.window_days("2026-12-22", 365)[1]
        quotes = [dict(asset=a, symbol=s, day=d, close=100 if a=="index" else 10,
                       source="DDB test", reference=None)
                  for d in days for a,s in [("index", fix.daily.INDEX), ("stock", "600000.SH")]]
        accounts = {day:dict(day=day,positions={"600000.SH":100},prices={"600000.SH":9.9},
                             cost=1000, value=990, pnl=pnl, funding=0, fees=0, dividend=0, lending=0,
                             total=pnl) for day,pnl in [("2026-12-21",-10), ("2026-12-22",0)]}
        config = fix.daily.app.create_app(folder/"test.sqlite3")
        shown = []
        with (patch.object(fix.daily, "BOOK", opening),
              patch.object(fix.daily.app, "create_app", return_value=config),
              patch.object(fix.daily.market, "china_now", return_value=now),
              patch.object(fix.daily.app, "sync_ddb") as sync,
              patch.object(fix.daily.store, "market_quotes", return_value=quotes),
              patch.object(fix.oci_account, "collect", return_value=(accounts, [])) as collect):
            fix.correction(self.service, now, folder, confirm=lambda _: "YES", show=shown.append)
            self.assertTrue(sync.call_args.kwargs["force"])
            self.assertTrue(collect.call_args.kwargs["refresh"])
            fix.correction(self.service, now, folder, confirm=lambda _: self.fail("duplicate"), show=shown.append)
            self.assertEqual(sync.call_count, 1)
        self.assertIn("oci-history.png", Path(shown[0]).read_text(encoding="utf8"))
        original, corrected = self.messages()
        self.assertEqual(original["body"], "plain")
        self.assertIn("【修正版】", corrected["subject"])
        self.assertEqual(corrected["to"], ["first@example.com", "new@example.com"])
        self.assertEqual(corrected["cc"], ["team@example.com"])
        self.assertEqual(corrected["bcc"], [])
        self.assertIn("建仓以来组合 -1.000%", corrected["body"])
        self.assertIn("实盘累计收益", corrected["html_body"])
        self.assertEqual(len(corrected["attachments"]), 2)
        self.assertEqual(self.api.send(self.service, self.request)["id"], self.source)

    def test_legacy_correction_to_v2_and_v3(self):
        from . import oci_correction as fix
        from datetime import datetime
        from unittest.mock import patch
        self.configure_daily()
        now = datetime(2026, 12, 23, 10)
        base = "oci-correction-" + hashlib.sha256(f"task:{self.source}".encode()).hexdigest()
        legacy = self.api.send(self.service, dict(idempotency_key=base, mail=self.request["mail"]))

        def run(confirm):
            fix.correction(self.service, now, self.service.root, confirm=confirm, show=lambda _: None)

        def concurrent(prompt):
            self.assertIn("V2", prompt)
            run(lambda _: "YES")
            second = self.api.send_status(self.service, base + "-v2")
            self.service.finish_mail(second["id"], "accepted")
            return "YES"

        with (patch.object(fix.daily.market, "china_now", return_value=now),
              patch.object(fix, "recalculate", return_value=(self.request["mail"], [])) as compute):
            for status in ("queued", "sending", "partial", "uncertain", "failed"):
                self.service.finish_mail(legacy["id"], status)
                run(lambda _: self.fail("pending"))
            compute.assert_not_called()
            self.service.finish_mail(legacy["id"], "accepted")
            run(lambda _: "no")
            self.assertIsNone(self.api.send_status(self.service, base + "-v2"))
            run(concurrent)
            self.assertEqual(len(self.messages()), 3)
            self.assertIn("【修正版 V2】", self.messages()[-1]["subject"])
            run(lambda _: "YES")
            self.assertIn("【修正版 V3】", self.messages()[-1]["subject"])
            self.assertEqual(len(self.messages()), 4)
            self.assertEqual(self.api.send(self.service, self.request)["id"], self.source)

    def test_correction_cancellation_incomplete_and_address_change(self):
        from . import oci_correction as fix
        from datetime import datetime
        from unittest.mock import patch
        now = datetime(2026, 12, 23, 10)
        self.configure_daily()
        def change(_):
            self.configure_daily("changed@example.com")
            return "YES"
        def run(confirm):
            fix.correction(self.service, now, self.service.root, confirm=confirm, show=lambda _:None)
        with (patch.object(fix.daily.market, "china_now", return_value=now),
              patch.object(fix, "recalculate") as recalc):
            recalc.return_value = (self.request["mail"].copy(), [])
            run(lambda _: "no")
            with self.assertRaisesRegex(ValueError, "变化"):
                run(change)
            recalc.return_value = (self.request["mail"].copy(), ["缺图"])
            with self.assertRaisesRegex(ValueError, "缺图"):
                run(lambda _:self.fail("incomplete"))
            self.service.finish_mail(self.source, "uncertain")
            with self.assertRaisesRegex(ValueError, "uncertain"):
                run(lambda _:self.fail("uncertain"))
        self.assertEqual(len(self.messages()), 1)
