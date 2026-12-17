#!/usr/bin/env python3
"""Record one explicit Linux command for Orbit. No SSH, scheduler or shell interpolation."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import signal
import stat
import subprocess
import sys
import time

DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
WRITE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
RECIPE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
MAX_JSON = 16384


def utc():
    return datetime.now(timezone.utc).isoformat()


def private_dir(parent, name):
    try:
        os.mkdir(name, 0o700, dir_fd=parent)
    except FileExistsError:
        pass
    fd = os.open(name, DIR_FLAGS, dir_fd=parent)
    info = os.fstat(fd)
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        os.close(fd)
        raise ValueError(f"Directory {name!r} is not owner-controlled")
    return fd


def encoded(value):
    data = (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
    if len(data) >= MAX_JSON:
        raise ValueError("Record exceeds the protocol limit")
    return data


def new_file(folder, name, data):
    with os.fdopen(os.open(name, WRITE_FLAGS, 0o600, dir_fd=folder), "wb") as stream:
        stream.write(data)


def update(folder, name, value):
    tmp = ".record-" + secrets.token_hex(8)
    new_file(folder, tmp, encoded(value))
    try:
        os.replace(tmp, name, src_dir_fd=folder, dst_dir_fd=folder)
    finally:
        try:
            os.unlink(tmp, dir_fd=folder)
        except FileNotFoundError:
            pass


def small_file(folder, name, limit=MAX_JSON):
    with os.fdopen(os.open(name, READ_FLAGS, dir_fd=folder), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise ValueError("Expected a private regular file")
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("File exceeds the protocol limit")
        return data, info


def progress(folder):
    try:
        data, _ = small_file(folder, "progress.json")
        value = json.loads(data.decode())
        if not isinstance(value, dict):
            return None
        current, total, unit = value.get("current"), value.get("total"), value.get("unit")
        number = lambda x: type(x) in (int, float) and 0 <= x <= 1e18 and math.isfinite(x)
        if not number(current) or (total is not None and (not number(total) or total <= 0 or current > total)):
            return None
        return {"current": current, "total": total, "unit": unit[:32] if isinstance(unit, str) else ""}
    except (OSError, ValueError, RecursionError):
        return None


def register(home, recipe_id, project, cwd, argv):
    args_bytes = [len(x.encode()) for x in argv]
    if len(argv) > 48 or any(n == 0 or n > 1024 for n in args_bytes) or sum(args_bytes) > 8192 or len(cwd.encode()) > 1024:
        raise ValueError("Recipe arguments or working directory exceed the app limits")
    if any(not char.isprintable() for x in [cwd] + argv for char in x):
        raise ValueError("Recipe contains nonprintable characters")
    data = encoded(dict(schema_version=1, project=project, argv=argv, cwd=cwd))
    filename = recipe_id + ".json"
    info = os.fstat(home)
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError("Home directory is not owner-controlled")
    c = private_dir(home, ".config")
    try:
        d = private_dir(c, "orbit-run")
        try:
            recipes = private_dir(d, "recipes")
            try:
                if os.fstat(recipes).st_mode & 0o077:
                    raise ValueError("Recipes directory permissions must be private")
                try:
                    new_file(recipes, filename, data)
                except FileExistsError:
                    old, info = small_file(recipes, filename)
                    if old != data or stat.S_IMODE(info.st_mode) != 0o600:
                        raise ValueError("Recipe ID already exists with different contents or permissions; choose a new ID")
            finally:
                os.close(recipes)
        finally:
            os.close(d)
    finally:
        os.close(c)
    return {"rerun": "recipe-v1", "recipe_id": recipe_id, "recipe_sha256": hashlib.sha256(data).hexdigest()}


def parse():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--project", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--purpose", default="")
    p.add_argument("--kind", choices=["training", "sweep", "evaluation", "data", "other"], default="other")
    p.add_argument("--cwd", required=True, type=Path)
    p.add_argument("--recipe-id", help="Opt in to confirmed asynchronous rerun; use only with explicit authorization")
    p.add_argument("command", nargs=argparse.REMAINDER)
    a = p.parse_args()
    a.command = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not a.command or not os.path.isabs(a.command[0]):
        p.error("pass an absolute executable and separate arguments after --")
    if not SAFE_ID.fullmatch(a.project):
        p.error("project must start with a letter/digit and use 1–64 letters, digits, dots, dashes or underscores")
    if a.recipe_id and not RECIPE_ID.fullmatch(a.recipe_id):
        p.error("recipe ID must start with a letter/digit and use 1–64 letters, digits, dashes or underscores")
    if not sys.platform.startswith("linux"):
        p.error("this launcher runs on Linux")
    return a


def launch(home, root, args, cwd):
    controls = {"stop": "stop-file-v1"}
    if args.recipe_id:
        controls.update(register(home, args.recipe_id, args.project, cwd, args.command))
    p = private_dir(root, args.project)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(6)
    try:
        os.mkdir(run_id, 0o700, dir_fd=p)
        fd = os.open(run_id, DIR_FLAGS, dir_fd=p)
        try:
            return supervise(fd, run_id, controls, args, cwd)
        finally:
            os.close(fd)
    finally:
        os.close(p)


def supervise(fd, run_id, controls, args, cwd):
    for subdir in ("logs", "artifacts"):
        os.mkdir(subdir, 0o700, dir_fd=fd)
    root_path = Path(os.path.expanduser("~"), "Orbit-Runs", args.project, run_id)
    env = {**os.environ, "ORBIT_RUN_ID": run_id, "ORBIT_RUN_DIR": str(root_path),
           "ORBIT_ARTIFACT_DIR": str(root_path / "artifacts")}
    started = utc()
    status = dict(schema_version=1, run_id=run_id, state="starting", updated_at=started,
                  started_at=started, finished_at=None, exit_code=None, pid=os.getpid(),
                  uid=os.getuid(), boot_id=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                  start_ticks=int(Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19]))
    new_file(fd, "run.json", encoded(dict(schema_version=1, project=args.project, run_id=run_id,
             name=args.name[:100], purpose=args.purpose[:200], kind=args.kind, created_at=started,
             log_path="logs/run.log", artifact_dir="artifacts", controls=controls)))
    update(fd, "status.json", status)
    print(f"Run: {run_id}\nLog: {root_path / 'logs/run.log'}\nArtifacts: {root_path / 'artifacts'}", flush=True)
    stop = False

    def request_stop(_signum, _frame):
        nonlocal stop
        stop = True

    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, request_stop)
    logs = os.open("logs", DIR_FLAGS, dir_fd=fd)
    try:
        with os.fdopen(os.open("run.log", WRITE_FLAGS, 0o600, dir_fd=logs), "wb", buffering=0) as out:
            try:
                child = subprocess.Popen(args.command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                         stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
            except OSError as exc:
                out.write(f"Could not start command (errno {exc.errno}).\n".encode())
                return finish(fd, status, "failed", 127)
            sent = False
            next_heartbeat = 0
            while child.poll() is None:
                if not stop:
                    try:
                        marker, info = small_file(fd, "STOP", limit=0)
                        stop = not marker and stat.S_IMODE(info.st_mode) == 0o600
                    except (OSError, ValueError):
                        pass
                if stop and not sent:
                    try:
                        os.killpg(child.pid, signal.SIGTERM)
                        sent = True
                        out.write(b"Stop requested; sent SIGTERM.\n")
                    except ProcessLookupError:
                        pass
                if time.monotonic() >= next_heartbeat:
                    status.update(state="running", updated_at=utc())
                    if (value := progress(fd)) is not None:
                        status["progress"] = value
                    update(fd, "status.json", status)
                    next_heartbeat = time.monotonic() + 5
                time.sleep(0.25)
            code = child.returncode
            return finish(fd, status, "cancelled" if sent else "succeeded" if code == 0 else "failed", code)
    finally:
        os.close(logs)


def finish(fd, status, state, code):
    end = utc()
    status.update(state=state, exit_code=code, finished_at=end, updated_at=end)
    if (value := progress(fd)) is not None:
        status["progress"] = value
    update(fd, "status.json", status)
    return 128 - code if code < 0 else code


def main():
    args = parse()
    cwd = str(args.cwd.resolve(strict=True))
    if not os.path.isdir(cwd):
        raise ValueError("Working directory is not a directory")
    home = os.open(os.path.expanduser("~"), DIR_FLAGS)
    try:
        root = private_dir(home, "Orbit-Runs")
        try:
            return launch(home, root, args, cwd)
        finally:
            os.close(root)
    finally:
        os.close(home)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as error:
        sys.exit(f"Orbit run: {error}")
