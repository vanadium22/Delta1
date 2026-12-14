"""Track exact missing DDB closes and the progress of the last browser synchronizations."""

from collections import defaultdict
from contextlib import contextmanager
from threading import Event, Lock, Thread
from time import monotonic
from uuid import uuid4

from .market import DDBSyncPaused


def quote_key(row):
    return row["asset"], row["symbol"], row["day"]


def date_ranges(days, positions):
    start = previous = days[0]
    ranges = []
    for day in days[1:]:
        if positions[day] != positions[previous] + 1:
            ranges.append([start, previous])
            start = day
        previous = day
    return [*ranges, [start, previous]]


class DDBDownload:
    def __init__(self, index, stocks, days, cached):
        self.lock = Lock()
        self.index = index
        self.days = days
        self.positions = {day: position for position, day in enumerate(days)}
        self.pending = {key: set(days) for key in [("index", index), *(("stock", code) for code in stocks)]}
        self.expected = len(days) * len(self.pending)
        self.downloaded = 0
        self.index_rows = 0
        self.through = None
        self.sources = set()
        self.unlisted = []
        self._record(cached)
        self.reused = self.expected - sum(map(len, self.pending.values()))

    def exclude_unlisted(self, listings):
        with self.lock:
            for code, listed in listings.items():
                key = "stock", code
                dates = self.pending.get(key)
                if not dates:
                    continue
                before = {day for day in dates if day < listed}
                if before:
                    self.expected -= len(before)
                    self.unlisted.append({"symbol": code, "listed": listed, "count": len(before)})
                    dates.difference_update(before)
                    if not dates:
                        del self.pending[key]

    def _record(self, rows):
        matched = set()
        for row in rows:
            asset, code, day = quote_key(row)
            instrument = asset, code
            dates = self.pending.get(instrument)
            if dates is not None and day in dates:
                dates.remove(day)
                if not dates:
                    del self.pending[instrument]
                matched.add((asset, code, day))
                self.through = max(self.through or day, day)
                self.sources.add(row["source"])
        return matched

    def save_batch(self, rows, store_rows):
        with self.lock:
            eligible = [row for row in rows if row["day"] in self.pending.get((row["asset"], row["symbol"]), ())]
        if not eligible:
            return 0
        store_rows(eligible)
        with self.lock:
            matched = self._record(eligible)
            self.downloaded += len(matched)
            self.index_rows += sum(asset == "index" for asset, _, _ in matched)
            return len(matched)

    def requests(self):
        groups = defaultdict(list)
        for (asset, code), dates in self.pending.items():
            if dates:
                groups[(asset, tuple(sorted(dates)))].append(code)
        return [{"asset": asset, "symbols": codes, "days": list(dates)} for (asset, dates), codes in groups.items()]

    def snapshot(self):
        with self.lock:
            covered = self.reused + self.downloaded
            return {
                "unlisted": self.unlisted.copy(), "excluded": sum(item["count"] for item in self.unlisted),
                "expected": self.expected, "reused": self.reused, "downloaded": self.downloaded,
                "remaining": self.expected - covered, "count": self.downloaded, "covered": covered,
                "start": self.days[0], "end": self.days[-1], "through": self.through,
                "index_rows": self.index_rows, "stock_rows": self.downloaded - self.index_rows,
                "index_missing": sorted(self.pending.get(("index", self.index), ())),
                "stocks_missing": sum(asset == "stock" for asset, _ in self.pending),
                "sources": sorted(self.sources), "checked": False, "sample": [],
            }

    def missing(self, offset, limit):
        with self.lock:
            keys = list(self.pending)
            if offset >= len(keys):
                offset = max(0, (len(keys) - 1) // limit * limit)
            page = [(key, sorted(self.pending[key])) for key in keys[offset:offset + limit]]
        return {"offset": offset, "total": len(keys), "rows": [
            {"asset": asset, "symbol": code, "count": len(days), "ranges": date_ranges(days, self.positions)}
            for (asset, code), days in page]}


class DDBJob:
    def __init__(self, basket, benchmark, source="DDB"):
        self.id = uuid4().hex
        self.source = source
        self.cancel = Event()
        self.started = monotonic()
        self.ended = None
        self.current = ""
        self.completed = self.total = 0
        self.failures = []
        self.basket = basket
        self.benchmark = benchmark
        self.lock = Lock()
        self.stage = "preparing"
        self.download = None
        self.error = ""

    def prepared(self, download):
        with self.lock:
            self.download = download
            self.stage = "downloading"

    def progress(self, *, current="", completed=False, error="", total=None):
        with self.lock:
            if total is not None:
                self.total = total
            self.current = current
            self.completed += int(completed)
            if error:
                self.failures.append(error)

    def finish(self, stage, error):
        with self.lock:
            self.ended = monotonic()
            self.stage = stage
            self.error = error

    def snapshot(self):
        with self.lock:
            counts = self.download.snapshot() if self.download else {}
            return {**counts, "id": self.id, "basket": self.basket, "benchmark": self.benchmark,
                    "source": self.source, "elapsed": int((self.ended or monotonic()) - self.started),
                    "current": self.current, "completed": self.completed, "total": self.total,
                    "failures": self.failures.copy(), "stage": self.stage, "error": self.error}

    def missing(self, offset, limit):
        with self.lock:
            download = self.download
        return download.missing(offset, limit) if download else {"offset": 0, "total": 0, "rows": []}


class DDBJobs:
    def __init__(self):
        self.gate = Lock()
        self.lock = Lock()
        self.jobs = {}

    def acquire(self):
        if not self.gate.acquire(blocking=False):
            raise ValueError("已有行情同步正在运行，请等本次同步结束")

    @contextmanager
    def exclusive(self):
        self.acquire()
        try:
            yield
        finally:
            self.gate.release()

    def start(self, basket, benchmark, run, *, source="DDB"):
        self.acquire()
        try:
            job = DDBJob(basket, benchmark, source)
            with self.lock:
                if len(self.jobs) >= 8:
                    del self.jobs[next(iter(self.jobs))]
                self.jobs[job.id] = job
            Thread(target=self._run, args=(job, run), daemon=True).start()
        except BaseException:
            self.gate.release()
            raise
        return job

    def _run(self, job, run):
        stage = "finished"
        failure = ""
        try:
            run(job=job)
        except DDBSyncPaused as error:
            stage, failure = "paused", str(error)
        except ValueError as error:
            stage, failure = "failed", str(error)
        except Exception as error:
            stage = "failed"
            failure = f"{job.source} 同步遇到异常（{type(error).__name__}），已保留已下载的行情"
        finally:
            self.gate.release()
            if job.cancel.is_set() and job.source == "Wind":
                stage, failure = "paused", "已停止 Wind 补数，保留已保存的日线。"
            job.finish(stage, failure)

    def find(self, identifier):
        with self.lock:
            return self.jobs.get(identifier)
