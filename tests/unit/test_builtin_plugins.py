"""测试 builtin_plugins.connectivity_basic。

插件是纯配置驱动，无副作用，可直接断言返回值。
"""

from __future__ import annotations

from proxyctl.builtin_plugins.connectivity_basic import ConnectivityBasic


# ────────────────────────────────────────────────────────────────────────────
# ConnectivityBasic
# ────────────────────────────────────────────────────────────────────────────

def test_connectivity_basic_metadata():
    p = ConnectivityBasic()
    assert p.name == "connectivity-basic"
    assert p.check_groups() == ["proxy"]


def test_connectivity_basic_targets():
    p = ConnectivityBasic()
    targets = p.check_targets({})
    names = {t.name for t in targets}
    assert names == {"google", "github", "openai", "baidu", "anthropic"}
    modes = {t.name: t.mode for t in targets}
    assert modes["google"] == "proxy"
    assert modes["github"] == "proxy"
    assert modes["openai"] == "proxy"
    assert modes["baidu"] == "direct"
    urls = {t.name: t.url for t in targets}
    assert urls["openai"] == "https://api.openai.com/v1/models"
    assert urls["anthropic"] == "https://api.anthropic.com/v1/models"
    # 通用基线插件不得 hardcode 个人代理组名（如 "claude"）作为 expected_proxy；
    # 命名组校验是本机特例，属用户插件。
    expected = {t.name: t.expected_proxy for t in targets}
    assert expected["openai"] == ""
    assert expected["anthropic"] == ""
    assert all(t.expected_proxy == "" for t in targets)


def test_connectivity_basic_probes_cover_proxy_direct_only():
    """内置出口探测只含通用的 proxy / direct 两路，不含个人命名组（如 claude）。"""
    p = ConnectivityBasic()
    probes = p.check_outbound_probes({})
    modes = {probe.name: probe.mode for probe in probes}
    assert modes == {
        "proxy": "proxy",
        "direct": "direct",
    }
    assert "claude" not in modes
    direct = next(probe for probe in probes if probe.name == "direct")
    assert direct.extract_re
