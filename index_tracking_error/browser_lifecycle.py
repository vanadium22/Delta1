"""Keep the loopback desktop server alive while an app tab is open."""

from contextlib import contextmanager
from threading import Event, Lock, Timer
from time import monotonic


class BrowserLifecycle:
    def __init__(self, shutdown, *, grace=5, lease=180):
        self.shutdown = shutdown
        self.grace = grace
        self.lease = lease
        self.lock = Lock()
        self.pages = {}
        self.workers = set()
        self.timer = None
        self.generation = 0
        self.stopped = False
        self.exiting = Event()

    def update(self, page, action):
        with self.lock:
            if self.stopped:
                return
            now = monotonic()
            self.pages = {key: deadline for key, deadline in self.pages.items() if deadline > now}
            if action == "open" or (action == "ping" and page in self.pages):
                self.pages[page] = now + self.lease
            elif action == "close":
                self.pages.pop(page, None)
            else:
                return
            self.generation += 1
            if self.timer:
                self.timer.cancel()
            delay = max(self.pages.values()) - now if self.pages else self.grace
            self.timer = Timer(delay, self.stop, args=(self.generation,))
            self.timer.daemon = True
            self.timer.start()

    @contextmanager
    def market_worker(self, process):
        with self.lock:
            if self.stopped:
                process.kill()
                raise ValueError("应用正在退出")
            self.workers.add(process)
        try:
            yield
        finally:
            with self.lock:
                self.workers.discard(process)

    def stop(self, generation=None, *, shutdown=True):
        with self.lock:
            if self.stopped or (generation is not None and generation != self.generation):
                return
            self.stopped = True
            self.exiting.set()
            if self.timer:
                self.timer.cancel()
            workers = tuple(self.workers)
        for process in workers:
            try:
                process.kill()
            except OSError:
                pass
        if shutdown:
            self.shutdown()
