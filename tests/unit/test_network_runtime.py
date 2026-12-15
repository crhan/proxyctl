import pytest


def test_real_event_loop_with_simulated_route_output(monkeypatch):
    import subprocess
    import sys
    from proxyctl.core import network
    original = subprocess.Popen
    def fake_monitor(argv, stdout):
        return original([sys.executable, "-c",
                         "import time; print('RTM_NEWADDR: sample', flush=True); time.sleep(5)"],
                        stdout=stdout)
    monkeypatch.setattr(network.subprocess, "Popen", fake_monitor)
    events = network.events(2)
    try:
        assert next(events) == "startup"
        assert next(events) == "network"
        assert next(events) == "periodic"
    finally:
        events.close()


def test_privileged_job_has_no_user_paths():
    import plistlib
    from proxyctl.cli import _render_dns_lock_plist, DNS_HELPER
    data = plistlib.loads(_render_dns_lock_plist(None, {"api_secret": "secret"}).encode())
    assert data["ProgramArguments"] == ["/bin/bash", DNS_HELPER]
    assert "EnvironmentVariables" not in data
    assert "secret" not in str(data)

from proxyctl.core.plugin import build_registry
from proxyctl.core.extension_tools import scaffold, validate


def test_scaffold_and_replay(tmp_path):
    scaffold(tmp_path, "demo")
    with pytest.raises(FileExistsError):
        scaffold(tmp_path, "demo")
    with pytest.raises(ValueError):
        scaffold(tmp_path, "../demo")
    registry = build_registry({}, str(tmp_path))
    assert validate(registry, "demo", True)["passed"] == 2


def test_shared_observations(tmp_path):
    scaffold(tmp_path, "demo")
    def sample(config, fresh=False):
        reg = build_registry(config, str(tmp_path))
        reg.state_dir = tmp_path / "state"
        return reg.diagnostic_snapshot({"config": config}, fresh)
    cfg = {"api_secret":"not-public"}
    assert sample(cfg)["version"] == sample(cfg)["version"] == 1
    assert sample(cfg, True)["version"] == 2
    assert sample({})["version"] == 3
    assert "not-public" not in (tmp_path / "state/network.json").read_text()
