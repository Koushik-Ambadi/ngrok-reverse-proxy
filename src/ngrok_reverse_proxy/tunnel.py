"""Supervise the edge reverse proxy and ngrok tunnel with bounded retries and quota guards."""

from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
from dotenv import dotenv_values

from ngrok_reverse_proxy.config import ProxySettings
from ngrok_reverse_proxy.proxy import UsageBudget, public_url

ROOT = Path(__file__).resolve().parents[2]


def proxy_source_revision(root: Path = ROOT) -> tuple[tuple[str, int, int], ...]:
    """Return a cheap revision fingerprint for Python source and route config."""

    source = root / "src" / "ngrok_reverse_proxy"
    files = list(sorted(source.rglob("*.py")))
    routes = root / "routes.json"
    if routes.exists():
        files.append(routes)
    return tuple(
        (path.relative_to(root).as_posix(), path.stat().st_mtime_ns, path.stat().st_size)
        for path in files
    )


def singleton_lock(path: Path):
    import msvcrt

    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    if os.fstat(handle.fileno()).st_size == 0:
        handle.write(b"0")
        handle.flush()
    handle.seek(0)
    try:
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        handle.close()
        return None
    return handle


class ManagedChild:
    """Own the complete Windows child process tree."""

    def __init__(self, command, **kwargs):
        import win32job

        self.job = win32job.CreateJobObject(None, "")
        info = win32job.QueryInformationJobObject(
            self.job, win32job.JobObjectExtendedLimitInformation
        )
        info["BasicLimitInformation"]["LimitFlags"] = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation, info)
        self.process = subprocess.Popen(command, **kwargs)
        try:
            win32job.AssignProcessToJobObject(self.job, self.process._handle)
        except Exception:
            self.process.kill()
            self.job.Close()
            raise

    def __getattr__(self, name):
        return getattr(self.process, name)

    def terminate(self):
        import win32job

        win32job.TerminateJobObject(self.job, 1)

    kill = terminate


def initialize(root: Path = ROOT) -> ProxySettings:
    env_path = root / ".env"
    if not env_path.exists():
        raise ValueError("Missing .env configuration file")
    values = dotenv_values(env_path)
    if not values.get("NGROK_URL") or not values.get("NGROK_AUTH_TOKEN"):
        raise ValueError("NGROK_URL and NGROK_AUTH_TOKEN are required in .env")
    return ProxySettings(_env_file=env_path)


def ngrok_executable(root: Path = ROOT) -> str:
    local = root / ".runtime" / "ngrok" / "ngrok.exe"
    if local.exists():
        return str(local)
    found = shutil.which("ngrok")
    if found:
        return found
    raise ValueError("Install the official ngrok agent under .runtime/ngrok/ngrok.exe")


def child_command(settings: ProxySettings, kind: str, root: Path = ROOT) -> list[str]:
    if kind == "proxy":
        return [sys.executable, "-m", "ngrok_reverse_proxy.proxy"]
    target = f"http://{settings.proxy_bind_host}:{settings.proxy_port}"
    return [
        ngrok_executable(root),
        "http",
        target,
        "--url",
        public_url(settings.ngrok_url),
        "--inspect=false",
        "--log=stdout",
        "--log-format=json",
    ]


def stop_child(child) -> None:
    if child and child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=10)


def run(root: Path = ROOT) -> None:
    os.chdir(root)
    settings = initialize(root)
    base = public_url(settings.ngrok_url)
    if not settings.ngrok_auth_token.get_secret_value():
        raise ValueError("NGROK_AUTH_TOKEN is missing")
    runtime = settings.resolved_runtime(root)
    runtime.mkdir(parents=True, exist_ok=True)
    lock = singleton_lock(runtime / "supervisor.lock")
    if lock is None:
        return

    logger = logging.getLogger("ngrok-reverse-proxy")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = logging.handlers.RotatingFileHandler(
            runtime / "supervisor.log", maxBytes=256000, backupCount=3, encoding="utf-8"
        )
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        logger.addHandler(handler)

    environment = dict(os.environ)
    environment["NGROK_AUTHTOKEN"] = settings.ngrok_auth_token.get_secret_value()
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    children, failures, next_start, started = {}, {}, {}, {}
    budget = UsageBudget(
        runtime / "traffic.sqlite3",
        settings.ngrok_request_budget,
        settings.ngrok_transfer_budget,
        settings.ngrok_requests_per_minute,
    )
    agent_error = {"code": None}
    env_revision = (root / ".env").stat().st_mtime_ns
    source_revision = proxy_source_revision(root)

    def drain(pipe):
        for raw in iter(pipe.readline, b""):
            match = re.search(rb"ERR_NGROK_\d+", raw)
            if match:
                agent_error["code"] = match[0].decode()
        pipe.close()

    def launch(kind: str):
        child = ManagedChild(
            child_command(settings, kind, root),
            cwd=root,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE if kind == "ngrok" else subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        children[kind] = child
        started[kind] = time.monotonic()
        if child.stdout:
            threading.Thread(target=drain, args=(child.stdout,), daemon=True).start()
        logger.info("Started %s", kind)

    unhealthy = 0
    logger.info("Reverse-proxy supervisor started for configured ngrok origin")
    try:
        with httpx.Client(timeout=3, trust_env=False) as client:
            while True:
                revision = (root / ".env").stat().st_mtime_ns
                if revision != env_revision:
                    env_revision = revision
                    try:
                        updated = ProxySettings(_env_file=root / ".env")
                        updated_base = public_url(updated.ngrok_url)
                        if not updated.ngrok_auth_token.get_secret_value():
                            raise ValueError("Missing token")
                        if len(updated.mcp_owner_password.get_secret_value()) < 24:
                            raise ValueError("Missing owner password")
                    except ValueError:
                        logger.info("Configuration update incomplete; keeping previous settings")
                    else:
                        for child in children.values():
                            stop_child(child)
                        children.clear()
                        failures.clear()
                        next_start.clear()
                        settings, base = updated, updated_base
                        runtime = settings.resolved_runtime(root)
                        budget = UsageBudget(
                            runtime / "traffic.sqlite3",
                            settings.ngrok_request_budget,
                            settings.ngrok_transfer_budget,
                            settings.ngrok_requests_per_minute,
                        )
                        environment["NGROK_AUTHTOKEN"] = (
                            settings.ngrok_auth_token.get_secret_value()
                        )
                        agent_error["code"] = None
                        logger.info("Configuration reloaded; restarting proxy and tunnel")

                updated_source_revision = proxy_source_revision(root)
                if updated_source_revision != source_revision:
                    source_revision = updated_source_revision
                    stop_child(children.pop("proxy", None))
                    failures.pop("proxy", None)
                    next_start["proxy"] = 0
                    unhealthy = 0
                    logger.info("Proxy source changed; restarting proxy")

                usage = budget.totals()
                health_url = f"http://{settings.proxy_bind_host}:{settings.proxy_port}/healthz"
                try:
                    response = client.get(
                        health_url,
                        headers={"X-Local-Health": settings.mcp_owner_password.get_secret_value()},
                    )
                    healthy = (
                        response.status_code == 200
                        and response.json().get("service") == "ngrok-reverse-proxy"
                    )
                except (httpx.HTTPError, ValueError):
                    healthy = False
                unhealthy = 0 if healthy else unhealthy + 1
                if unhealthy >= 6 and children.get("proxy"):
                    stop_child(children["proxy"])
                    unhealthy = 0

                for kind in ("proxy", "ngrok"):
                    child = children.get(kind)
                    if child and child.poll() is not None:
                        duration = time.monotonic() - started[kind]
                        failures[kind] = 1 if duration > 300 else failures.get(kind, 0) + 1
                        next_start[kind] = time.monotonic() + min(
                            300, 5 * 2 ** min(failures[kind], 6)
                        )
                        logger.info(
                            "%s exited; bounded retry scheduled; agent_code=%s",
                            kind,
                            agent_error["code"] if kind == "ngrok" else "none",
                        )
                        children.pop(kind)
                    if kind == "ngrok" and (
                        usage["paused"]
                        or not healthy
                        or agent_error["code"]
                        in {"ERR_NGROK_105", "ERR_NGROK_107", "ERR_NGROK_108", "ERR_NGROK_201"}
                    ):
                        if children.get(kind):
                            stop_child(children[kind])
                        continue
                    if kind not in children and time.monotonic() >= next_start.get(kind, 0):
                        launch(kind)

                state = {
                    "supervisor_pid": os.getpid(),
                    "child_pids": {kind: child.pid for kind, child in children.items()},
                    "public_url": base,
                    "proxy_listen": f"http://{settings.proxy_bind_host}:{settings.proxy_port}",
                    "primary_upstream": settings.primary_upstream_url,
                    "finance_upstream": settings.finance_upstream_url,
                    "finance_mcp_upstream": settings.finance_mcp_upstream_url,
                    "proxy_healthy": healthy,
                    "proxy_running": "proxy" in children,
                    "agent_running": "ngrok" in children and children["ngrok"].poll() is None,
                    "agent_error": agent_error["code"],
                    "usage": usage,
                    "updated_at": time.time(),
                }
                temp = runtime / "status.tmp"
                temp.write_text(json.dumps(state, indent=2), encoding="utf-8")
                temp.replace(runtime / "status.json")
                time.sleep(5)
    finally:
        for child in children.values():
            stop_child(child)
        lock.close()


def watch(root: Path = ROOT) -> None:
    os.chdir(root)
    settings = initialize(root)
    runtime = settings.resolved_runtime(root)
    runtime.mkdir(parents=True, exist_ok=True)
    lock = singleton_lock(runtime / "watch.lock")
    if lock is None:
        return
    with lock:
        (runtime / "watch.pid").write_text(str(os.getpid()), encoding="utf-8")
        failures = 0
        while True:
            if (runtime / "paused").exists():
                time.sleep(5)
                continue
            started = time.monotonic()
            with (runtime / "launch-errors.log").open("ab") as error_log:
                child = ManagedChild(
                    [sys.executable, "-m", "ngrok_reverse_proxy.tunnel", "run"],
                    cwd=root,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=error_log,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                while child.poll() is None:
                    if (runtime / "paused").exists():
                        stop_child(child)
                        break
                    time.sleep(5)
            failures = 0 if time.monotonic() - started > 300 else min(failures + 1, 6)
            time.sleep(min(300, 5 * 2**failures))


def deployment_status(path: Path, now: float | None = None) -> dict[str, object]:
    if not path.exists():
        return {"state": "not_started"}
    state = json.loads(path.read_text(encoding="utf-8"))
    age_seconds = max(0, int((now or time.time()) - state.get("updated_at", 0)))
    state["age_seconds"] = age_seconds
    if age_seconds > 30:
        state["state"] = "stale"
        state["proxy_healthy"] = False
        state["proxy_running"] = False
        state["agent_running"] = False
    elif state.get("proxy_healthy") and state.get("agent_running"):
        state["state"] = "healthy"
    else:
        state["state"] = "degraded"
    return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=["run", "watch", "initialize", "status"], default="run", nargs="?"
    )
    args = parser.parse_args()
    if args.action == "watch":
        settings = ProxySettings(_env_file=ROOT / ".env")
        runtime = settings.resolved_runtime(ROOT)
        runtime.mkdir(parents=True, exist_ok=True)
        logger = logging.getLogger("ngrok-proxy-watch")
        logger.setLevel(logging.INFO)
        if not logger.handlers:
            handler = logging.handlers.RotatingFileHandler(
                runtime / "watch.log", maxBytes=128000, backupCount=2, encoding="utf-8"
            )
            handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
            logger.addHandler(handler)
        logger.info("Watcher invoked pid=%s", os.getpid())
        try:
            watch(ROOT)
        except BaseException as exc:
            logger.error("Watcher exited type=%s", type(exc).__name__)
            raise
        finally:
            logger.info("Watcher returned pid=%s", os.getpid())
    elif args.action == "initialize":
        initialize(ROOT)
        print("Reverse proxy configuration verified.")
    elif args.action == "status":
        settings = ProxySettings(_env_file=ROOT / ".env")
        path = settings.resolved_runtime(ROOT) / "status.json"
        print(json.dumps(deployment_status(path), indent=2))
    else:
        run(ROOT)


if __name__ == "__main__":
    main()
