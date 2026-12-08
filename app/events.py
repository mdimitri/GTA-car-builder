"""What is happening right now, for the status bar: running tasks, the model worker and the newest log lines.

Everything is held in memory and read by the /api/events stream. The log lines come from the same calls that
write the log files (see logs.py), so the bar never says something the logs do not.
"""
import threading
import time
from collections import OrderedDict, deque

MAX_LINES = 50
KEEP_FINISHED = 8.0        # seconds a finished task stays visible


class Hub:
    def __init__(self):
        self.lock = threading.Lock()
        self.tasks = OrderedDict()
        self.lines = deque(maxlen=MAX_LINES)
        self.line_number = 0
        self.version = 0
        self.model = {"state": "off", "text": "Shape model not loaded."}

    def update(self, key, title=None, text=None, fraction=None):
        """Start or advance a task. fraction is 0..1, or None while the length is unknown."""
        with self.lock:
            task = self.tasks.get(key)
            if not task or task["state"] != "running":
                task = self.tasks[key] = {"key": key, "title": title or key, "text": "", "state": "running",
                                          "started": time.time()}
            if title:
                task["title"] = title
            if text is not None:
                task["text"] = text
            task["fraction"] = None if fraction is None else round(min(1.0, max(0.0, float(fraction))), 4)
            task["updated"] = time.time()
            self.version += 1

    def finish(self, key, text, ok=True):
        with self.lock:
            task = self.tasks.get(key)
            if not task:
                return
            task.update(state="done" if ok else "failed", text=text, fraction=1.0 if ok else task.get("fraction"),
                        updated=time.time())
            self.version += 1

    def remove(self, key):
        with self.lock:
            if self.tasks.pop(key, None):
                self.version += 1

    def worker(self, state, text):
        """State of the shape model worker: off, loading, ready, busy or failed."""
        with self.lock:
            if self.model != {"state": state, "text": text}:
                self.model = {"state": state, "text": text}
                self.version += 1

    def line(self, text):
        with self.lock:
            for part in str(text).splitlines():
                if part.strip():
                    self.line_number += 1
                    self.lines.append((self.line_number, part[:600]))
                    self.version += 1

    def snapshot(self, after_line=0):
        """Tasks, worker state and the log lines newer than after_line."""
        with self.lock:
            now = time.time()
            for key in [k for k, t in self.tasks.items()
                        if t["state"] != "running" and now - t["updated"] > KEEP_FINISHED]:
                del self.tasks[key]
                self.version += 1
            return {"version": self.version, "now": now, "model": dict(self.model),
                    "tasks": [dict(t) for t in self.tasks.values()],
                    "line": self.line_number,
                    "lines": [text for number, text in self.lines if number > after_line]}

    def clear(self):
        with self.lock:
            self.tasks.clear()
            self.model = {"state": "off", "text": "Shape model not loaded."}
            self.version += 1


hub = Hub()
