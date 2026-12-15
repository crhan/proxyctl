"""Generic observation cache and user-session network events."""
import hashlib
import json
import os
from pathlib import Path
import pty
import re
import select
import subprocess
import sys
import tempfile
import time

from proxyctl import _io


def shared_snapshot(registry, ctx, directory, fresh=False, ttl=3):
    directory = Path(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / "network.json"
    key = hashlib.sha256(json.dumps([ctx.get("config", {}), [
        (p.name, os.stat(sys.modules[type(p).__module__].__file__).st_mtime_ns)
        for p in registry.plugins]], sort_keys=True, default=str).encode()).hexdigest()
    with _io.with_lock("observe", timeout=6, lock_dir=str(directory)):
        try:
            old = json.loads(path.read_text())
            if not isinstance(old.get("version"), int):
                old = {}
        except (OSError, ValueError, AttributeError):
            old = {}
        if (not fresh and old.get("key") == key and isinstance(old.get("extensions"), dict)
                and isinstance(old.get("observed_at"), (int, float))
                and 0 <= time.time() - old.get("observed_at", 0) < ttl):
            return dict(ctx, **old)
        value = registry.snapshot(ctx)
        record = dict(key=key, version=old.get("version", 0) + 1,
                      observed_at=value["observed_at"], extensions=value["extensions"])
        with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as stream:
            json.dump(record, stream)
        os.replace(stream.name, path)
        return dict(ctx, **record)


def events(interval=30):
    """Read macOS route messages via a tty so line buffering stays enabled."""
    master, slave = pty.openpty()
    try:
        with subprocess.Popen(["/sbin/route", "-n", "monitor"], stdout=slave) as proc:
            try:
                deadline = time.monotonic() + interval
                pending = None
                remainder = b""
                yield "startup"
                while proc.poll() is None:
                    now = time.monotonic()
                    if now >= deadline:
                        deadline = now + interval
                        pending = None
                        yield "periodic"
                    elif pending and now >= pending:
                        pending = None
                        yield "network"
                    elif select.select([master], [], [], min(deadline, pending or deadline)-now)[0]:
                        lines = (remainder + os.read(master, 65536)).split(b"\n")
                        remainder = lines.pop()
                        if any(re.search(rb"RTM_(ADD|CHANGE|DELETE|NEWADDR|DELADDR|IFINFO):", line)
                               for line in lines):
                            pending = pending or time.monotonic() + 0.5
            finally:
                if proc.poll() is None:
                    proc.terminate()
    finally:
        os.close(master)
        os.close(slave)


def watch(load, directory):
    if os.geteuid() == 0 or sys.platform != "darwin":
        raise ValueError("Run watch in a macOS user session")
    for event in events():
        try:
            with _io.with_lock("system", timeout=2):
                registry, ctx = load()
                ctx["event"] = event
                current = shared_snapshot(registry, ctx, directory, fresh=True)
                registry.invoke("on_network", current)
                print(f"{event} snapshot={current['version']}", flush=True)
        except Exception as exc:
            print(f"network event failed: {exc}", file=sys.stderr, flush=True)
