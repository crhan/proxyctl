"""测试 check._proxy_groups_section, cmd_bench, _fetch_probe — 涉及 Clash API。

这些函数都是 API + 打印，重点验证：
- API 不可达/响应错误时不抛异常
- group 类型分支不抛异常
- bench 的 group/member 过滤
- _fetch_probe 的 extract_re / mode 分支
"""

from __future__ import annotations

import json

import pytest

from proxyctl import check
from proxyctl.core.plugin import CheckTarget, OutboundProbe


# ────────────────────────────────────────────────────────────────────────────
# _proxy_groups_section
# ────────────────────────────────────────────────────────────────────────────

def test_proxy_groups_section_api_unreachable(fake_subprocess, capsys):
    fake_subprocess.set_default(stdout="", returncode=0)
    out = check._proxy_groups_section("http://x", "secret")
    assert out is False
    assert "不可达" in capsys.readouterr().out


def test_proxy_groups_section_bad_json(fake_subprocess, capsys):
    fake_subprocess.set_default(stdout="not json")
    out = check._proxy_groups_section("http://x", "secret")
    assert out is False
    assert "解析失败" in capsys.readouterr().out


def test_proxy_groups_section_selector_with_subgroups(fake_subprocess, capsys):
    """完整的多组+子组结构，跑过所有分支不报错。"""
    payload = {"proxies": {
        "proxy": {
            "type": "Selector", "now": "auto",
            "all": ["auto", "node-direct"],
        },
        "auto": {
            "type": "URLTest", "now": "hk1",
            "all": ["hk1", "us1"],
        },
        "hk1": {
            "type": "Shadowsocks",
            "history": [{"delay": 50, "time": "2026-05-14T03:00:00Z"}],
        },
        "us1": {
            "type": "Shadowsocks",
            "history": [{"delay": 0, "time": "2026-05-14T03:00:00Z"}],
        },
        "node-direct": {"type": "Direct", "history": []},
    }}
    fake_subprocess.set_default(stdout=json.dumps(payload))
    assert check._proxy_groups_section("http://x", "s", groups=["proxy"]) is True
    out = capsys.readouterr().out
    assert "proxy" in out
    assert "hk1" in out


def test_proxy_groups_section_unknown_group_skipped(fake_subprocess, capsys):
    payload = {"proxies": {}}
    fake_subprocess.set_default(stdout=json.dumps(payload))
    assert check._proxy_groups_section("http://x", "s", groups=["ghost"]) is True


def test_proxy_groups_section_fallback_type(fake_subprocess):
    payload = {"proxies": {
        "fb": {"type": "Fallback", "now": "n1", "all": ["n1"]},
        "n1": {"type": "Shadowsocks",
               "history": [{"delay": 100, "time": "bad-time"}]},
    }}
    fake_subprocess.set_default(stdout=json.dumps(payload))
    assert check._proxy_groups_section("http://x", "s", groups=["fb"]) is True


def test_proxy_groups_section_default_group_when_none(fake_subprocess):
    """groups=None 时回落 ["proxy"]。"""
    payload = {"proxies": {
        "proxy": {"type": "Selector", "now": "n", "all": ["n"]},
        "n": {"type": "Direct", "history": []},
    }}
    fake_subprocess.set_default(stdout=json.dumps(payload))
    assert check._proxy_groups_section("http://x", "s") is True


def test_rule_target_groups_from_mihomo_config(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        """
proxy-groups:
  - name: proxy
    type: select
  - name: claude
    type: fallback
  - name: residential-sg
    type: url-test
rules:
  - DOMAIN-SUFFIX,anthropic.com,claude
  - DOMAIN-SUFFIX,github.com,proxy
  - IP-CIDR,1.1.1.1/32,DIRECT,no-resolve
  - MATCH,proxy
""",
        encoding="utf-8",
    )

    assert check._rule_target_groups_from_config(str(cfg)) == ["claude", "proxy"]


def test_merge_check_groups_adds_rule_targets():
    assert check._merge_check_groups(["proxy"], ["claude", "proxy"]) == [
        "proxy",
        "claude",
    ]


def test_proxy_groups_section_shows_sibling_subgroups(fake_subprocess, capsys):
    """v0.5.5：fallback/selector 含多个子组时，每个子组都要打 summary 行
    （让用户看到 now 之外的兄弟子组存在），但只对 now 子组展开叶子。
    混在子组里的真节点成员也要打出来。"""
    payload = {"proxies": {
        "claude": {
            "type": "Fallback", "now": "rsi-us",
            "all": ["rsi-sg", "rsi-us", "local-13659"],
        },
        "rsi-sg": {"type": "URLTest", "now": "SG-01",
                   "all": ["SG-01", "SG-02"]},
        "rsi-us": {"type": "URLTest", "now": "US-01",
                   "all": ["US-01", "US-02"]},
        "SG-01": {"type": "Shadowsocks",
                  "history": [{"delay": 80, "time": "2026-05-21T00:00:00Z"}]},
        "SG-02": {"type": "Shadowsocks",
                  "history": [{"delay": 0, "time": "2026-05-21T00:00:00Z"}]},
        "US-01": {"type": "Shadowsocks",
                  "history": [{"delay": 200, "time": "2026-05-21T00:00:00Z"}]},
        "US-02": {"type": "Shadowsocks",
                  "history": [{"delay": 0, "time": "2026-05-21T00:00:00Z"}]},
        "local-13659": {"type": "Direct", "history": []},
    }}
    fake_subprocess.set_default(stdout=json.dumps(payload))
    assert check._proxy_groups_section("http://x", "s",
                                       groups=["claude"]) is True
    import re
    plain = re.sub(r"\x1b\[[0-9;]*m", "", capsys.readouterr().out)
    # 兄弟子组必须可见
    assert "rsi-sg(url)" in plain, "兄弟子组 summary 行缺失"
    assert "rsi-us(url)" in plain
    # now 子组的叶子展开
    assert "US-01:200" in plain
    assert "US-02:✗" in plain
    # 非 now 子组的叶子不应该展开（精简意图保留）
    assert "SG-01:80" not in plain
    assert "SG-02:✗" not in plain
    # 真节点成员也要可见
    assert "local-13659" in plain


def test_proxy_groups_section_dedup_subgroup_across_groups(fake_subprocess, capsys):
    """v0.5.4：多个组的 now 指向同一子组时，该子组节点列表只展开一次。"""
    payload = {"proxies": {
        "GA": {"type": "Selector", "now": "SHARED", "all": ["SHARED"]},
        "GB": {"type": "Selector", "now": "SHARED", "all": ["SHARED"]},
        "SHARED": {"type": "URLTest", "now": "n1", "all": ["n1", "n2", "n3"]},
        "n1": {"type": "Shadowsocks",
                "history": [{"delay": 100, "time": "2026-05-19T00:00:00Z"}]},
        "n2": {"type": "Shadowsocks",
                "history": [{"delay": 120, "time": "2026-05-19T00:00:00Z"}]},
        "n3": {"type": "Shadowsocks",
                "history": [{"delay": 140, "time": "2026-05-19T00:00:00Z"}]},
    }}
    fake_subprocess.set_default(stdout=json.dumps(payload))
    assert check._proxy_groups_section("http://x", "s", groups=["GA", "GB"]) is True
    out = capsys.readouterr().out
    # 节点 n1 只在 SHARED 第一次展开时出现，第二次折叠成 (详见上方)
    import re
    plain = re.sub(r"\x1b\[[0-9;]*m", "", out)
    assert plain.count("n1:100") == 1
    assert "(详见上方)" in plain


def test_proxy_groups_section_non_now_subgroup_printed_as_top_level(
        fake_subprocess, capsys):
    """回归：selector 的非 now 子组只打 summary 不展开叶子，但它同时是
    check_groups 顶层组时必须完整打印自己的成员——旧逻辑把它标记成
    "已展开"并跳过顶层打印，成员列表永远不显示（或被误读成上一个组的
    平铺节点）。"""
    payload = {"proxies": {
        "proxy": {"type": "Selector", "now": "proxy-tuic",
                  "all": ["proxy-tuic", "proxy-http", "n-leaf", "DIRECT"]},
        "proxy-tuic": {"type": "URLTest", "now": "t1", "all": ["t1"]},
        "proxy-http": {"type": "URLTest", "now": "h1", "all": ["h1", "h2"]},
        "t1": {"type": "Tuic",
               "history": [{"delay": 67, "time": "2026-12-14T00:00:00Z"}]},
        "h1": {"type": "HTTP",
               "history": [{"delay": 71, "time": "2026-12-14T00:00:00Z"}]},
        "h2": {"type": "HTTP",
               "history": [{"delay": 78, "time": "2026-12-14T00:00:00Z"}]},
        "n-leaf": {"type": "Shadowsocks",
                   "history": [{"delay": 90, "time": "2026-12-14T00:00:00Z"}]},
        "DIRECT": {"type": "Direct", "history": []},
    }}
    fake_subprocess.set_default(stdout=json.dumps(payload))
    assert check._proxy_groups_section(
        "http://x", "s", groups=["proxy", "proxy-tuic", "proxy-http"]) is True
    import re
    plain = re.sub(r"\x1b\[[0-9;]*m", "", capsys.readouterr().out)
    # proxy-http 作为顶层组必须展开自己的叶子
    assert "h1:71" in plain, "非 now 子组的顶层成员列表被吞"
    assert "h2:78" in plain
    # now 子组 proxy-tuic 的叶子仍只展开一次，顶层不重复打印（dedup 语义保留）
    assert plain.count("t1:67") == 1
    assert "proxy-tuic(url)" in plain
    # selector 自己的真节点必须先于子组 summary 打印，避免表格被误读成
    # 最后一个子组的成员
    assert plain.index("n-leaf:90") < plain.index("proxy-tuic(url)")


# ────────────────────────────────────────────────────────────────────────────
# cmd_bench
# ────────────────────────────────────────────────────────────────────────────

def test_cmd_bench_api_unreachable(fake_subprocess, capsys):
    fake_subprocess.set_default(stdout="", returncode=0)
    # 应该平静返回（不抛错）
    check.cmd_bench("http://x", "secret")
    assert "不可达" in capsys.readouterr().out


def test_cmd_bench_api_bad_json(fake_subprocess, capsys):
    fake_subprocess.set_default(stdout="bad", returncode=0)
    check.cmd_bench("http://x", "secret")
    assert "解析失败" in capsys.readouterr().out


def test_cmd_bench_no_groups_match(fake_subprocess, capsys):
    """指定的组都不存在。"""
    payload = {"proxies": {"other": {"type": "Direct", "all": ["n"]}}}
    fake_subprocess.set_default(stdout=json.dumps(payload))
    check.cmd_bench("http://x", "secret", groups=["nonexistent"])
    out = capsys.readouterr().out
    assert "不存在" in out or "无可测组" in out


def test_cmd_bench_empty_group(fake_subprocess, capsys):
    """空组或穿透叶子后仍为空 → 报"无可测叶子节点"（v0.5.3 文案变化）。"""
    payload = {"proxies": {"empty": {"type": "Selector", "all": []}}}
    fake_subprocess.set_default(stdout=json.dumps(payload))
    check.cmd_bench("http://x", "secret", groups=["empty"])
    out = capsys.readouterr().out
    assert "无可测叶子节点" in out


def test_cmd_bench_pseudo_only_group_skipped(fake_subprocess, capsys):
    """v0.5.3：只含 DIRECT/REJECT 的组应跳过（穿透后无可测叶子）。"""
    payload = {"proxies": {
        "proxy": {"type": "Selector", "now": "DIRECT", "all": ["DIRECT", "REJECT"]},
        "DIRECT": {"type": "Direct", "history": []},
        "REJECT": {"type": "Reject", "history": []},
    }}
    fake_subprocess.set_default(stdout=json.dumps(payload))
    check.cmd_bench("http://x", "secret", groups=["proxy"])
    assert "无可测叶子节点" in capsys.readouterr().out


def test_cmd_bench_dispatches_to_proxy_section(fake_subprocess, capsys, monkeypatch):
    """有可测组时应该走完测速 + 调用 _proxy_groups_section。"""
    payload = {"proxies": {
        "proxy": {"type": "Selector", "now": "n1", "all": ["n1", "n2"]},
        "n1": {"type": "Shadowsocks",
                "history": [{"delay": 50, "time": "2026-05-14T03:00:00Z"}]},
        "n2": {"type": "Shadowsocks",
                "history": [{"delay": 0, "time": "2026-05-14T03:00:00Z"}]},
    }}
    fake_subprocess.set_default(stdout=json.dumps(payload), returncode=0)

    called = {"count": 0}

    def fake_section(*a, **kw):
        called["count"] += 1
        return True

    monkeypatch.setattr(check, "_proxy_groups_section", fake_section)
    check.cmd_bench("http://x", "secret", groups=["proxy"])
    assert called["count"] == 1


def test_cmd_bench_dedup_across_groups(fake_subprocess, capsys, monkeypatch):
    """v0.5.3：多组共享同一节点时只测一次，输出含"去重省 N 次"。"""
    payload = {"proxies": {
        # GA / GB 都含 n1,n2,n3；GB 还有 n4
        "GA": {"type": "Selector", "now": "n1", "all": ["n1", "n2", "n3"]},
        "GB": {"type": "Selector", "now": "n1", "all": ["n1", "n2", "n3", "n4"]},
        "n1": {"type": "Shadowsocks", "history": []},
        "n2": {"type": "Shadowsocks", "history": []},
        "n3": {"type": "Shadowsocks", "history": []},
        "n4": {"type": "Shadowsocks", "history": []},
    }}
    fake_subprocess.set_default(stdout=json.dumps(payload), returncode=0)
    monkeypatch.setattr(check, "_proxy_groups_section", lambda *a, **k: True)
    check.cmd_bench("http://x", "secret", groups=["GA", "GB"])
    out = capsys.readouterr().out
    # 应该 4 个唯一节点（n1,n2,n3,n4），去重前 7 个，省 3 次
    assert "节点: " in out and "4" in out
    assert "去重省 3 次" in out


# ────────────────────────────────────────────────────────────────────────────
# _fetch_probe
# ────────────────────────────────────────────────────────────────────────────

def test_fetch_probe_proxy_mode(fake_subprocess):
    fake_subprocess.set_default(stdout="1.2.3.4\n", returncode=0)
    out = check._fetch_probe(OutboundProbe(name="x", mode="proxy"), {})
    assert out == "1.2.3.4"
    last = fake_subprocess.calls[-1]
    assert "--proxy" in last


def test_fetch_probe_direct_mode(fake_subprocess):
    fake_subprocess.set_default(stdout="5.6.7.8\n")
    check._fetch_probe(OutboundProbe(name="x", mode="direct"), {})
    last = fake_subprocess.calls[-1]
    assert "--noproxy" in last


def test_fetch_probe_extract_re(fake_subprocess):
    fake_subprocess.set_default(stdout='{"ip": "9.9.9.9", "other": "x"}')
    out = check._fetch_probe(
        OutboundProbe(name="x", extract_re=r"\d+\.\d+\.\d+\.\d+"),
        {})
    assert out == "9.9.9.9"


def test_fetch_probe_extract_re_no_match(fake_subprocess):
    fake_subprocess.set_default(stdout="nothing")
    out = check._fetch_probe(
        OutboundProbe(name="x", extract_re=r"\d+\.\d+\.\d+\.\d+"),
        {})
    assert out == ""


def test_fetch_probe_timeout(monkeypatch):
    import subprocess as _sp

    def boom(*a, **kw):
        raise _sp.TimeoutExpired("curl", 5)

    monkeypatch.setattr(_sp, "run", boom)
    out = check._fetch_probe(OutboundProbe(name="x"), {})
    assert out == ""


def test_capture_route_with_retry_catches_fast_target(monkeypatch):
    """回归：内网 302 这类快响应连接表抓不到，重试探测期间应能抓到。"""
    from types import SimpleNamespace
    calls = {"n": 0}

    def fake_conns(api, secret):
        calls["n"] += 1
        if calls["n"] < 2:
            return []
        return [{"metadata": {"host": "wiki.example.org"},
                 "chains": ["DIRECT"], "start": "2026-12-14T10:00:00Z"}]

    monkeypatch.setattr(check, "_api_connections", fake_conns)
    monkeypatch.setattr(check, "_route_from_log",
                        lambda *a, **k: {"found": False})
    monkeypatch.setattr(check, "_test_url",
                        lambda *a, **k: (True, "ok"))
    target = SimpleNamespace(url="https://wiki.example.org", name="wiki",
                             mode="proxy", timeout=8)
    route = check._capture_route_with_retry("http://x", "s", target,
                                            "wiki.example.org", 7890)
    assert route.get("found") is True
    assert route["group"] == "DIRECT"


def test_capture_route_with_retry_falls_back_to_log(monkeypatch):
    """回归：连接表永远抓不到快请求（tracker 注册时机），日志兜底必须生效。"""
    from types import SimpleNamespace
    monkeypatch.setattr(check, "_api_connections", lambda *a: [])
    monkeypatch.setattr(check, "_test_url", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(check, "_route_from_log",
                        lambda host, since: {"found": True, "line": "DIRECT",
                                             "group": "DIRECT",
                                             "chain": "DIRECT"})
    target = SimpleNamespace(url="https://wiki.example.org", name="wiki",
                             mode="proxy", timeout=8)
    route = check._capture_route_with_retry("http://x", "s", target,
                                            "wiki.example.org", 7890)
    assert route.get("found") is True
    assert route["group"] == "DIRECT"


def test_capture_route_with_retry_gives_up_after_attempts(monkeypatch):
    from types import SimpleNamespace
    probes = {"n": 0}

    def count_probe(*a, **k):
        probes["n"] += 1
        return (True, "ok")

    monkeypatch.setattr(check, "_api_connections", lambda *a: [])
    monkeypatch.setattr(check, "_route_from_log",
                        lambda *a, **k: {"found": False})
    monkeypatch.setattr(check, "_test_url", count_probe)
    target = SimpleNamespace(url="https://wiki.example.org", name="wiki",
                             mode="proxy", timeout=8)
    route = check._capture_route_with_retry("http://x", "s", target,
                                            "wiki.example.org", 7890,
                                            attempts=2)
    assert route.get("found") is False
    assert probes["n"] == 2


def test_route_from_log_parses_direct_and_proxy_chains(monkeypatch, tmp_path):
    """日志兜底解析：DIRECT 行与 proxy[节点] 行都要正确拆出 group/chain。"""
    import time as _time
    from datetime import datetime
    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    (tmp_path / ".config" / "mihomo").mkdir(parents=True)
    log = tmp_path / ".config" / "mihomo" / "mihomo.log"
    log.write_text(
        f'time="{now}.123+08:00" level=info msg="[TCP] 127.0.0.1:1 --> old.example.com:443 match Match using proxy[日本1]"\n'
        f'time="{now}.456+08:00" level=info msg="[TCP] 127.0.0.1:2 --> wiki.example.org:443 match DomainSuffix(example.org) using DIRECT"\n'
        f'time="{now}.789+08:00" level=info msg="[TCP] 127.0.0.1:3 --> github.com:443 match DomainSuffix(github.com) using proxy[新加坡2(TUIC)]"\n',
        encoding="utf-8")
    monkeypatch.setattr(check.os.path, "expanduser", lambda p: str(tmp_path))
    since = _time.time() - 2
    r = check._route_from_log("wiki.example.org", since)
    assert r["found"] and r["group"] == "DIRECT" and r["chain"] == "DIRECT"
    r = check._route_from_log("github.com", since)
    assert r["found"] and r["group"] == "proxy"
    assert r["chain"] == "proxy → 新加坡2(TUIC)"
    # since 之前的行不认
    assert check._route_from_log("old.example.com", _time.time() + 5)["found"] is False


def test_test_url_clears_no_proxy_env(monkeypatch):
    """回归：显式 --proxy 时 curl 仍尊重 NO_PROXY，内网域名会绕过代理直连，
    check 的路由校验就永远抓不到连接。_test_url 必须把 no_proxy 一并清掉。"""
    captured = {}

    def fake_run(cmd, **kw):
        captured["cmd"] = cmd
        captured["env"] = kw.get("env", {})
        import subprocess
        return subprocess.CompletedProcess(cmd, 0, "302", "")

    monkeypatch.setattr(check.subprocess, "run", fake_run)
    monkeypatch.setenv("no_proxy", ".example.org,.example.net")
    monkeypatch.setenv("NO_PROXY", ".example.org,.example.net")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:7890")
    ok, _ = check._test_url("https://wiki.example.org", "wiki", "proxy", 8)
    assert ok
    assert "--proxy" in captured["cmd"]
    env = captured["env"]
    assert not any(k.lower() == "no_proxy" for k in env), \
        "no_proxy 未清除，内网域名会绕过代理"
    assert not any(k.lower() == "http_proxy" for k in env)


def test_target_uses_expected_proxy(fake_subprocess):
    fake_subprocess.set_default(stdout=json.dumps({
        "connections": [{
            "metadata": {"host": "api.anthropic.com"},
            "chains": ["SG-Residential-01", "residential-sg", "claude"],
        }]
    }))
    ok, msg = check._target_uses_expected_proxy(
        "http://127.0.0.1:9090", "", "https://api.anthropic.com", "claude")
    assert ok is True
    assert msg == ""


def test_target_route_extracts_leaf_line(fake_subprocess):
    fake_subprocess.set_default(stdout=json.dumps({
        "connections": [{
            "metadata": {"host": "api.anthropic.com"},
            "chains": ["TW-Residential-01", "residential-tw", "claude"],
        }]
    }))
    route = check._target_route(
        "http://127.0.0.1:9090", "", "https://api.anthropic.com/v1/models")
    assert route["found"] is True
    assert route["line"] == "TW-Residential-01"
    assert route["group"] == "claude"
    assert route["chain"] == "claude → residential-tw → TW-Residential-01"


def test_target_route_prefers_newest_connection(fake_subprocess):
    # 热 reload 后旧 keep-alive 连接还挂着旧路由链；/connections 顺序任意，
    # 反查必须按 start 取最新一条，否则 via 显示残影（stale chain）。
    fake_subprocess.set_default(stdout=json.dumps({
        "connections": [
            {
                "metadata": {"host": "api.anthropic.com"},
                "chains": ["TW-Residential-01", "residential-tw", "claude"],
                "start": "2026-07-17T09:53:44.773897+08:00",
            },
            {
                "metadata": {"host": "api.anthropic.com"},
                "chains": ["电信专用(直连)", "proxy-tuic", "proxy"],
                "start": "2026-07-17T10:38:33.950507+08:00",
            },
        ]
    }))
    route = check._target_route(
        "http://127.0.0.1:9090", "", "https://api.anthropic.com/v1/models")
    assert route["found"] is True
    assert route["group"] == "proxy"
    assert route["chain"] == "proxy → proxy-tuic → 电信专用(直连)"


def test_target_route_no_active_connection(fake_subprocess):
    fake_subprocess.set_default(stdout=json.dumps({"connections": []}))
    route = check._target_route(
        "http://127.0.0.1:9090", "", "https://api.anthropic.com")
    assert route == {"found": False, "line": "?", "group": "", "chain": ""}


def test_dedupe_check_targets_drops_exact_duplicates():
    targets = [
        CheckTarget(name="anthropic",
                    url="https://api.anthropic.com/v1/models",
                    mode="proxy",
                    expected_proxy="claude"),
        CheckTarget(name="anthropic",
                    url="https://api.anthropic.com/v1/models",
                    mode="proxy"),
        CheckTarget(name="anthropic-alt",
                    url="https://api.anthropic.com/v1/models",
                    mode="proxy"),
    ]
    out = check._dedupe_check_targets(targets)
    assert [target.name for target in out] == ["anthropic", "anthropic-alt"]
    assert out[0].expected_proxy == "claude"


def test_dedupe_check_targets_merges_expected_proxy_from_duplicate():
    targets = [
        CheckTarget(name="anthropic",
                    url="https://api.anthropic.com/v1/models",
                    mode="proxy"),
        CheckTarget(name="anthropic",
                    url="https://api.anthropic.com/v1/models",
                    mode="proxy",
                    expected_proxy="claude"),
    ]
    out = check._dedupe_check_targets(targets)
    assert len(out) == 1
    assert out[0].expected_proxy == "claude"


def test_dedupe_outbound_probes_collapses_by_name_mode():
    # 同 (name, mode) 视为同一出口行；不同 mode 各占一行。
    probes = [
        OutboundProbe(name="direct", mode="direct",
                      url="https://myip.ipip.net",
                      extract_re=r"\d+\.\d+\.\d+\.\d+"),
        OutboundProbe(name="direct", mode="direct",
                      url="https://myip.ipip.net",
                      extract_re=r"\d+\.\d+\.\d+\.\d+"),
        OutboundProbe(name="direct", mode="proxy",
                      url="https://myip.ipip.net",
                      extract_re=r"\d+\.\d+\.\d+\.\d+"),
    ]
    out = check._dedupe_outbound_probes(probes)
    assert [(probe.name, probe.mode) for probe in out] == [
        ("direct", "direct"),
        ("direct", "proxy"),
    ]


def test_dedupe_outbound_probes_collapses_http_vs_https():
    # builtin 'direct' (https) 与 user plugin 'direct' (http) 只差协议，
    # 是同一出口探测，必须折叠成一行——这是出口 IP 重复显示的真实根因。
    builtin = OutboundProbe(name="direct", mode="direct",
                            url="https://myip.ipip.net",
                            extract_re=r"\d+\.\d+\.\d+\.\d+")
    user = OutboundProbe(name="direct", mode="direct",
                         url="http://myip.ipip.net",
                         extract_re=r"\d+\.\d+\.\d+\.\d+")
    out = check._dedupe_outbound_probes([builtin, user])
    assert len(out) == 1
    # 用户插件后加载，应覆盖内置（本机特例优先），但显示位置不变。
    assert out[0].url == "http://myip.ipip.net"


def test_dedupe_outbound_probes_user_overrides_builtin_preserves_order():
    # builtin proxy/direct 先加载，user 覆盖 proxy 探测；顺序保持 proxy, direct。
    probes = [
        OutboundProbe(name="proxy", mode="proxy", url="https://api.ipify.org"),
        OutboundProbe(name="direct", mode="direct", url="https://myip.ipip.net"),
        OutboundProbe(name="proxy", mode="proxy", url="https://ifconfig.me/ip"),
    ]
    out = check._dedupe_outbound_probes(probes)
    assert [(p.name, p.mode) for p in out] == [("proxy", "proxy"), ("direct", "direct")]
    proxy = next(p for p in out if p.name == "proxy")
    assert proxy.url == "https://ifconfig.me/ip"


def test_target_uses_expected_proxy_mismatch(fake_subprocess):
    fake_subprocess.set_default(stdout=json.dumps({
        "connections": [{
            "metadata": {"host": "api.anthropic.com"},
            "chains": ["日本1", "proxy"],
        }]
    }))
    ok, msg = check._target_uses_expected_proxy(
        "http://127.0.0.1:9090", "", "https://api.anthropic.com", "claude")
    assert ok is False
    assert "expected claude" in msg
