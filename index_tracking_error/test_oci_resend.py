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
