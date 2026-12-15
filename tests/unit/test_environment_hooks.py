"""Network-independent extension contracts."""
import pytest

from proxyctl import cli, trace
from proxyctl.core.plugin import PluginRegistry, Plugin


class Lab(Plugin):
    name = "lab"

    def observe(self, ctx):
        return {"ready": False}

    def before_trace(self, ctx):
        if ctx["domain"] == "storage.example" and not ctx["extensions"]["lab"]["data"]["ready"]:
            return "unavailable"
        return None


def test_trace_guard_precedes_every_probe(monkeypatch):
    registry = PluginRegistry()
    registry.register(Lab())
    monkeypatch.setattr(trace, "cmd_trace", lambda *a: pytest.fail("unexpected probe"))
    with pytest.raises(SystemExit) as err:
        cli._h_trace({"args": ["https://Storage.Example./a"], "registry": registry,
                      "config": {}, "api_base": "", "api_secret": ""})
    assert err.value.code == cli._io.CONFIG_ERR


def test_missing_and_failed_guards(monkeypatch):
    registry = PluginRegistry()
    ctx = {"config": {"required_trace_plugins": ["lab"]}}
    assert registry.trace_denial(registry.snapshot(ctx))
    plugin = Lab()
    registry.register(plugin)
    monkeypatch.setattr(plugin, "observe", lambda ctx: 1 / 0)
    assert registry.trace_denial(registry.snapshot(ctx))
    with pytest.raises(ValueError):
        registry.register(Lab())


def test_without_plugins():
    registry = PluginRegistry()
    ctx = registry.snapshot({"config": {}})
    assert ctx["extensions"] == {}
    assert registry.trace_denial(ctx) is None


def test_recovery_conflict_and_dedup():
    from proxyctl.core.plugin import Recovery
    class Owner(Plugin):
        name = "one"
        desired = "a"

        def plan_recovery(self, ctx):
            op = Recovery("resource", self.desired, lambda: pytest.fail("write"), lambda: True)
            return [op, op]

    registry = PluginRegistry()
    registry.register(Owner())
    assert list(registry.recovery("one", {})) == ["resource"]
    other = Owner()
    other.name, other.desired = "two", "b"
    registry.register(other)
    with pytest.raises(ValueError, match="conflict"):
        registry.recovery("one", {})


def test_selected_checks(monkeypatch, capsys):
    from proxyctl import check
    from proxyctl.core.plugin import CheckTarget
    plugin = Lab()
    monkeypatch.setattr(plugin, "check_targets",
                        lambda ctx: [CheckTarget("sample", "tcp:example.org:443", "tcp")])
    monkeypatch.setattr(check, "_test_tcp", lambda *args: (True, "reachable"))
    check.check_plugin(plugin, {"config": {}, "extensions": {}}, "", "", {"json": True})
    import json
    rows = json.loads(capsys.readouterr().out)["data"]["stages"]["connectivity"]
    assert [r["name"] for r in rows] == ["sample"]


def test_dns_and_lifecycle_dispatch(monkeypatch):
    from proxyctl.core.plugin import DnsHook
    calls = []

    class Integration(Lab):
        def dns_hooks(self):
            return [DnsHook("example", lambda ctx: calls.append(ctx["phase"]),
                            lambda ctx: calls.append(ctx["phase"]))]

        def on_start(self, ctx):
            calls.append(ctx["phase"])

        def on_stop(self, ctx):
            calls.append(ctx["phase"])

    registry = PluginRegistry()
    registry.register(Integration())
    monkeypatch.setattr(cli, "load_plugins", lambda config: registry)
    cli._dns_hooks({}, "activate")
    cli._apply_route_hooks(registry, {"phase": "start"}, "activate")
    cli._apply_route_hooks(registry, {"phase": "stop"}, "deactivate")
    cli._dns_hooks({}, "deactivate")
    assert calls == ["activate", "start", "stop", "deactivate"]
