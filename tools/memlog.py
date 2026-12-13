"""Memory log for tracking down out-of-memory restarts on Render.

Every MEMLOG_MINUTES (default 15) each process that imports the app prints one line to the Render logs:

  [mem] pid=45 container=372MB anon=301MB file=64MB | 43 gunicorn 58MB, 45 gunicorn 296MB | threads=3

- container: what Render counts against the 512 MB limit (the cgroup total), split into anon (program memory)
  and file (cached files, which the system can drop when it needs room).
- Then every process in the container, biggest first, with its resident memory.

Search the logs for "[mem]" to see which process grows. Set MEMLOG_MINUTES=0 to turn it off.
"""
import os, threading, time

MB = 1024 * 1024


def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


def _container():
    out = {}
    total = _read("/sys/fs/cgroup/memory.current").strip()            # cgroup v2
    if total.isdigit():
        out["container"] = int(total) // MB
        for line in _read("/sys/fs/cgroup/memory.stat").splitlines():
            k, _, v = line.partition(" ")
            if k in ("anon", "file") and v.strip().isdigit():
                out[k] = int(v) // MB
    else:
        total = _read("/sys/fs/cgroup/memory/memory.usage_in_bytes").strip()   # cgroup v1
        if total.isdigit():
            out["container"] = int(total) // MB
    return out


def _processes():
    procs = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        name, rss = "", 0
        for line in _read("/proc/%s/status" % pid).splitlines():
            if line.startswith("Name:"):
                name = line.split(None, 1)[1].strip() if len(line.split()) > 1 else ""
            elif line.startswith("VmRSS:"):
                try:
                    rss = int(line.split()[1]) // 1024
                except (IndexError, ValueError):
                    rss = 0
        if rss:
            procs.append((rss, int(pid), name))
    procs.sort(reverse=True)
    return procs


def snapshot():
    c = _container()
    head = " ".join("%s=%dMB" % (k, c[k]) for k in ("container", "anon", "file") if k in c)
    procs = ", ".join("%d %s %dMB" % (pid, name, rss) for rss, pid, name in _processes()[:6])
    return "[mem] pid=%d %s | %s | threads=%d" % (os.getpid(), head, procs, threading.active_count())


_started_pid = None


def start():
    """Start the logging thread in this process (once per process: a forked worker gets its own)."""
    global _started_pid
    if _started_pid == os.getpid():
        return
    _started_pid = os.getpid()
    try:
        minutes = float(os.getenv("MEMLOG_MINUTES", "15") or 15)
    except ValueError:
        minutes = 15
    if minutes <= 0:
        return

    def loop():
        while True:
            try:
                print(snapshot(), flush=True)
            except Exception:
                pass
            time.sleep(minutes * 60)

    threading.Thread(target=loop, daemon=True, name="memlog").start()
