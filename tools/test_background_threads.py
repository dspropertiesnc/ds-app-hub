"""python -m tools.test_background_threads

Background threads must not start when the app is imported (the gunicorn master imports it on
Render and is never recycled), only on the first request in each process, including a forked worker.
"""
import os, threading, tempfile, sys, time
os.environ.setdefault("MAKEREADY_DIR", tempfile.mkdtemp())
os.environ["MEMLOG_MINUTES"] = "15"

names = lambda: {t.name for t in threading.enumerate()}
from app import app
assert "memlog" not in names() and "inspections-scheduler" not in names(), names()

r, w = os.pipe()
pid = os.fork()
if pid == 0:                                   # a "worker" forked from the importing "master"
    os.close(r)
    app.test_client().get("/healthz")
    time.sleep(0.2)
    ok = {"memlog", "inspections-scheduler"} <= names()
    os.write(w, b"1" if ok else b"0"); os._exit(0)
os.close(w)
child_ok = os.read(r, 1) == b"1"; os.waitpid(pid, 0)
assert child_ok, "worker didn't start its background threads on its first request"
assert "inspections-scheduler" not in names(), "the parent (master) must stay thread-free"

c = app.test_client()
c.get("/healthz"); c.get("/healthz")
assert sum(t.name == "inspections-scheduler" for t in threading.enumerate()) == 1
assert sum(t.name == "memlog" for t in threading.enumerate()) == 1
print("BACKGROUND THREAD TESTS PASS")
