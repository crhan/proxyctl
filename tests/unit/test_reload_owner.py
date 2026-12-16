from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from proxyctl import cli


@pytest.mark.parametrize("phase", ["fix", "recover"])
@pytest.mark.parametrize("case", ["ok", "missing", "failed"])
def test_exclusive_reload(monkeypatch, phase, case):
    backend = SimpleNamespace(name="mihomo", label="example", config_file="/tmp/base")
    owner = SimpleNamespace(name="example", reload_config=Mock())
    if case == "failed":
        owner.reload_config.side_effect = RuntimeError("unverified")
    registry = SimpleNamespace(plugins=[] if case == "missing" else [owner])
    run = Mock()
    monkeypatch.setattr(cli.subprocess, "run", run)
    args = backend, {"reload_plugin": "example"}, registry, phase
    if case == "ok":
        cli._reload_config(*args)
        owner.reload_config.assert_called_once_with(dict(engine="mihomo", label="example",
                                                         path="/tmp/base", phase=phase))
    else:
        with pytest.raises(SystemExit):
            cli._reload_config(*args)
    run.assert_not_called()
