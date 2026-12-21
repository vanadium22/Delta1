"""Synthetic only. No SDK import, GUI or network."""
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock

from .. import ufx_check as ui, ufx_offline as u


def image(deps):
    data = bytearray(4096)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 128)
    struct.pack_into("<4sHH", data, 128, b"PE\0\0", 0x8664, 1)
    struct.pack_into("<HHH", data, 148, 240, 0, 0x20B)
    struct.pack_into("<I", data, 272, 4096)
    struct.pack_into("<III", data, 404, 4096, 2048, 512)
    for i, dep in enumerate(deps):
        struct.pack_into("<I", data, 524 + i*20, 4608 + i*64)
        pos = 1024 + i*64
        data[pos:pos+len(dep)] = dep
    return data


class Offline(unittest.TestCase):
    def setUp(self):
        parent = Path(__file__).absolute().parents[2] / "local_artifacts/validation/20261221"
        parent.mkdir(parents=True, exist_ok=True)
        temp = TemporaryDirectory(dir=parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_only_known_read_steps(self):
        self.assertEqual({i for i, _, _ in u.QUERIES.values()},
                         {10000,10001,30001,30002,30003,30004,30010,30011,31001,31003,
                          31017,31018,32001,32003,33001,33003,34001,34003})
        req = dict(step="login", version="offline-1", folder="")
        for extra in ({"step": "91001"}, {"step": 91119}, {"version": "live"},
                      {"payload": {}}, {"step": "transfer"}):
            self.assertEqual(u.dispatch({**req, **extra}), "worker")

    def test_all_workers(self):
        for key in u.STEPS:
            with self.subTest(key=key):
                code = ui.finish(ui.launch(key, ""))
                if key == "host":
                    self.assertIn(code, {"ok", "host"})
                else:
                    self.assertEqual(code, "skip" if key in u.LOCAL else "sample")

    def test_binaries(self):
        for name in (*u.BINARY, "MSVCP140.dll", "VCRUNTIME140.dll", "ucrtbase.dll"):
            (self.root / name).write_bytes(image([b"python37.dll", b"T2SDK.DLL"]))
        self.assertEqual(u.static_check("sdk", self.root), "missing_license.dat")
        (self.root / "license.dat").write_bytes(b"fixture")
        for key in ("sdk", "runtime"):
            self.assertEqual(u.static_check(key, self.root), "ok")
        (self.root / "ucrtbase.dll").write_bytes(b"bad")
        self.assertEqual(u.static_check("runtime", self.root), "vc")
        (self.root / u.PYD).write_bytes(image([b"python313.dll"]))
        self.assertEqual(u.static_check("sdk", self.root), "abi")
        bad = image([b"python37.dll"])
        struct.pack_into("<H", bad, 132, 0x14c)
        for invalid in (bad, b"MZ", bytes(320)):
            (self.root / u.PYD).write_bytes(invalid)
            self.assertEqual(u.static_check("sdk", self.root), "pe")

    def test_bad_paths(self):
        for path in ("relative", "../fake", str(self.root / "..")):
            self.assertEqual(u.static_check("business", path), "path")

    def test_ini(self):
        text = "[t2sdk]\nservers=FAKE_PRIVATE\nlicense_file=license.dat\n"
        sub = ("[subscribe]\nbiz_name=测试\ntopic_name=secret\nis_rebulid=1\nis_replace=0\n"
               "send_interval=1\nfilter_count=1\nfilter_name1=operator_no\nfilter_value1=private")
        self.assertEqual(u.check_ini(text.encode(), True), "missing_biz_name")
        for encoding in ("gbk", "utf-8-sig"):
            self.assertEqual(u.check_ini((text+sub).encode(encoding), True), "ok")
        self.assertEqual(u.check_ini((text+sub.replace("replace=0","replace=1")).encode(), True), "replace")
        self.assertEqual(u.check_ini((text+sub.replace("count=1","count=2")).encode(), True), "filters")
        (self.root / "t2sdk.ini").write_text(text + "servers=secret", encoding="utf8")
        self.assertEqual(ui.finish(ui.launch("business", str(self.root))), "ini")

    def test_report_whitelist(self):
        results = {"sdk": ("fake.password", "FAKE_PRIVATE"), "secret": ("ok", 1),
                   "login": ("sample", 25)}
        with patch.object(ui, "OUT", self.root):
            ui.export(results)
        files = list(self.root.iterdir())
        self.assertEqual(len(files), 2)
        for file in files:
            content = file.read_text("utf8")
            for private in ("fake.password", "FAKE_PRIVATE", "secret", str(self.root)):
                self.assertNotIn(private, content)
            self.assertIn("worker", content)
            self.assertIn("模拟通过", content)
            if file.suffix == ".json":
                self.assertEqual(len(json.loads(content)["检查"]), 2)

    def test_reply(self):
        for code, expected in [(0, "empty"), (-1000, "expired"), (4003, "permission"),
                               (2001, "unknown"), (3, "review"), (False, "schema")]:
            self.assertEqual(u.parse_response("fills", {"ErrorCode": code}, []), expected)
        self.assertEqual(u.parse_response("shares", {"ErrorCode": 0}, [{"current_amount": 1}]), "schema")
        self.assertEqual(u.parse_response("shares", {"ErrorCode": 0},
                                          [{"current_amount": 0, "enable_amount": 0}]), "ok")

    def test_conflict(self):
        replay = u.Replay()
        for qty, result in [(3, "accepted"), (3, "duplicate"), (4, "conflict")]:
            self.assertEqual(replay.receive({"deal_no": "a", "deal_amount": qty}), result)
        self.assertEqual(replay.deals, {"a": 3})

    def test_cancel_timeout_bad_worker(self):
        for reason in ("stopped", "timeout"):
            proc = Mock()
            proc.poll.return_value = None
            proc.communicate.return_value = (b"", None)
            self.assertEqual(ui.finish(proc, reason), reason)
            proc.kill.assert_called_once()
        proc = Mock(returncode=0)
        proc.communicate.return_value = (b'{"result":"private"}', None)
        self.assertEqual(ui.finish(proc), "worker")
