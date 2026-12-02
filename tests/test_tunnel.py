"""Tests for the standalone ngrok and reverse-proxy supervisor."""

import json
import os
import subprocess
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from ngrok_reverse_proxy import recovery
from ngrok_reverse_proxy import tunnel as deployment
from ngrok_reverse_proxy.config import ProxySettings


def test_ngrok_command_hides_authtoken_from_arguments(monkeypatch, tmp_path):
    monkeypatch.setattr(deployment, "ngrok_executable", lambda root=None: "ngrok.exe")
    settings = ProxySettings(
        _env_file=None,
        ngrok_url="https://example.ngrok-free.dev",
        ngrok_auth_token=SecretStr("super-secret-token"),
        proxy_port=8766,
    )
    cmd = deployment.child_command(settings, "ngrok", root=tmp_path)
    assert "http://127.0.0.1:8766" in cmd
    assert "--inspect=false" in cmd
    assert cmd[cmd.index("--url") + 1] == settings.ngrok_url
    assert settings.ngrok_auth_token.get_secret_value() not in " ".join(cmd)


def test_proxy_source_revision_tracks_py_and_routes(tmp_path):
    pkg = tmp_path / "src" / "ngrok_reverse_proxy"
    pkg.mkdir(parents=True)
    mod = pkg / "proxy.py"
    mod.write_text("X = 1\n", encoding="utf-8")
    routes = tmp_path / "routes.json"
    routes.write_text("{}", encoding="utf-8")

    rev1 = deployment.proxy_source_revision(tmp_path)
    (tmp_path / "notes.txt").write_text("ignored", encoding="utf-8")
    assert deployment.proxy_source_revision(tmp_path) == rev1

    mod.write_text("X = 22\n# updated\n", encoding="utf-8")
    assert deployment.proxy_source_revision(tmp_path) != rev1


def test_status_marks_stale_and_healthy(tmp_path):
    path = tmp_path / "status.json"
    path.write_text(
        json.dumps(
            {
                "updated_at": 100,
                "proxy_healthy": True,
                "proxy_running": True,
                "agent_running": True,
            }
        ),
        encoding="utf-8",
    )
    assert deployment.deployment_status(path, now=131)["state"] == "stale"
    assert deployment.deployment_status(path, now=110)["state"] == "healthy"


def test_startup_scripts_configure_limited_non_admin_recovery():
    root = deployment.ROOT
    start_ps1 = (root / "scripts/start-proxy.ps1").read_text(encoding="utf-8")
    install_ps1 = (root / "scripts/install-startup.ps1").read_text(encoding="utf-8")
    assert "ngrok_reverse_proxy.tunnel" in start_ps1
    assert "STRUCTURAL EVALUATION ENGINE" in start_ps1
    assert "RunLevel Limited" in install_ps1
    assert "RunLevel Highest" not in install_ps1


@pytest.mark.skipif(os.name != "nt", reason="Windows singleton lock contract")
def test_singleton_lock_exclusive(tmp_path):
    lock_path = tmp_path / "watch.lock"
    first = deployment.singleton_lock(lock_path)
    assert first is not None
    try:
        assert deployment.singleton_lock(lock_path) is None
    finally:
        first.close()
    second = deployment.singleton_lock(lock_path)
    assert second is not None
    second.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows windowless recovery contract")
def test_recovery_hides_console_and_invokes_start_script(tmp_path, monkeypatch):
    monkeypatch.setattr(
        recovery, "__file__", str(tmp_path / "src/ngrok_reverse_proxy/recovery.py")
    )
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(recovery.subprocess, "run", fake_run)
    assert recovery.main() == 0
    cmd, opts = calls[0]
    assert cmd[-1] == str(tmp_path / "scripts/start-proxy.ps1")
    assert opts["creationflags"] == subprocess.CREATE_NO_WINDOW
