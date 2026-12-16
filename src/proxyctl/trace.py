"""proxyctl trace — 域名链路诊断 (DNS → 规则预测 → 连通性 → 实际连接)"""

import ipaddress
from pathlib import Path

import yaml
import json
import re
import subprocess
import time
import urllib.parse
import urllib.request


RED    = "\033[0;31m"
GREEN  = "\033[0;32m"
YELLOW = "\033[0;33m"
CYAN   = "\033[0;36m"
BOLD   = "\033[1m"
DIM    = "\033[2m"
NC     = "\033[0m"

from proxyctl._io import maybe_disable_module_colors as _pc_maybe_disable
_pc_maybe_disable(__name__)


def _detect_mode() -> dict:
    """
    读取 mihomo 配置文件，返回当前代理模式信息。
    返回: {"tun_enabled": bool, "enhanced_mode": str, "mixed_port": int}
    """
    import os, re
    config_path = os.path.expanduser("~/.config/mihomo/config.yaml")
    result = {"tun_enabled": False, "enhanced_mode": "redir-host", "mixed_port": 7890}
    try:
        text = open(config_path).read()
        m = re.search(r'tun:\s*\n(?:\s*#[^\n]*\n)*\s*enable:\s*(true|false)', text)
        if m:
            result["tun_enabled"] = (m.group(1) == "true")
        m = re.search(r'enhanced-mode:\s*(\S+)', text)
        if m:
            result["enhanced_mode"] = m.group(1)
        m = re.search(r'mixed-port:\s*(\d+)', text)
        if m:
            result["mixed_port"] = int(m.group(1))
    except Exception:
        pass
    return result


def _api_get(api: str, path: str, secret: str) -> dict:
    """通过 Clash API 获取数据（绕过系统代理）。"""
    req = urllib.request.Request(f"{api}{path}")
    req.add_header("Authorization", f"Bearer {secret}")
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=5) as r:
            return json.loads(r.read())
    except Exception:
        return {}


def _parse_input(raw: str) -> tuple:
    """
    从输入解析 (scheme, domain, port, path)。
    支持: domain / domain:port / scheme://domain:port/path
    """
    scheme = "https"
    port   = None
    path   = "/"

    # ws/wss 与 http/https 同端口同 TLS，统一映射
    _SCHEME_MAP = {"ws": "http", "wss": "https"}
    m = re.match(r'^(https?|wss?)://(.*)', raw)
    if m:
        scheme = _SCHEME_MAP.get(m.group(1), m.group(1))
        raw    = m.group(2)
    if "/" in raw:
        raw, rest = raw.split("/", 1)
        path = "/" + rest
    if ":" in raw:
        raw, port_str = raw.rsplit(":", 1)
        try:
            port = int(port_str)
        except ValueError:
            pass
    return scheme, raw, port, path


def _is_ip(s: str) -> bool:
    """判断字符串是否为 IP 地址（IPv4 或 IPv6）。"""
    try:
        ipaddress.ip_address(s)
        return True
    except ValueError:
        return False


def _cidr_contains_any(cidr: str, ips: list) -> bool:
    """resolved_ips 里是否有任一 IP 落在 cidr 网段内。"""
    try:
        net = ipaddress.ip_network(cidr, strict=False)
    except ValueError:
        return False
    for ip in ips:
        try:
            if ipaddress.ip_address(ip) in net:
                return True
        except ValueError:
            pass
    return False


def _load_noresolve_payloads(config_path: str = None) -> set:
    """读取 mihomo 配置 rules 段，返回带 no-resolve 的 IP 规则 payload 集合。

    Clash /rules API 不暴露 no-resolve 标志，预测器只能从配置文件解析。
    这些规则在域名连接（HTTP 代理 / fake-ip）下引擎不会解析域名，故不命中——
    预测器必须据此跳过，否则会误报命中（典型：100.64.0.0/10,DIRECT,no-resolve）。
    """
    import os
    if config_path is None:
        config_path = os.path.expanduser("~/.config/mihomo/config.yaml")
    payloads: set = set()
    try:
        text = open(config_path).read()
    except OSError:
        return payloads
    in_rules = False
    for line in text.splitlines():
        if re.match(r'^rules:\s*$', line):
            in_rules = True
            continue
        if not in_rules:
            continue
        # rules 段结束：遇到顶格的新顶层键（非缩进、非列表项）
        if line and not line[0].isspace() and not line.lstrip().startswith('-'):
            break
        m = re.match(r'\s*-\s*(?:IP-CIDR6?|IP-SUFFIX),([^,]+),[^,]+,\s*no-resolve\b', line)
        if m:
            payloads.add(m.group(1).strip())
    return payloads


def _section_dns(domain: str, api: str, secret: str,
                 fakeip_active: bool = False) -> list:
    """
    [1/4] DNS 解析 — 通过 Clash API 查询域名 A 记录。

    Args:
        fakeip_active: 当前是否处于 fake-ip 模式，影响 IP 标签显示。
    返回已解析的 IP 列表。
    """
    print(f"{BOLD}[1/4] DNS 解析{NC}  {domain}")
    resolved_ips = []

    data = _api_get(api, f"/dns/query?name={urllib.parse.quote(domain)}&type=A", secret)
    if data and data.get("Answer"):
        for a in data["Answer"]:
            if a.get("type") == 5:   # CNAME
                print(f"  CNAME → {a['data']}")
        for a in data["Answer"]:
            if a.get("type") == 1:   # A
                ip = a["data"]
                resolved_ips.append(ip)
                # fakeip 标签只在 fake-ip 模式下才有意义，redir-host 返回的是真实 IP
                is_fake = fakeip_active and (ip.startswith("198.18.") or ip.startswith("198.19."))
                tag = f"{RED}fakeip{NC}" if is_fake else f"{GREEN}real{NC}"
                print(f"  A → {ip}  [{tag}]  TTL={a.get('TTL', '?')}")
    elif data and data.get("message"):
        print(f"  {YELLOW}API 超时 (可能是 fakeip 域名)，尝试系统 DNS...{NC}")
        try:
            r = subprocess.run(["nslookup", domain, "127.0.0.1"],
                               capture_output=True, text=True, timeout=5)
            for line in r.stdout.splitlines():
                if "Address:" in line and "127.0.0.1" not in line:
                    ip = line.split("Address:")[-1].strip()
                    resolved_ips.append(ip)
                    is_fake = ip.startswith("198.18.") or ip.startswith("198.19.")
                    tag = f"{RED}fakeip{NC}" if is_fake else f"{GREEN}real{NC}"
                    print(f"  A → {ip}  [{tag}]")
        except Exception:
            print(f"  {RED}DNS 查询失败{NC}")
    elif data is not None:
        # Clash API /dns/query 无结果，尝试其他 DNS 解析路径
        fallback_ips = []
        fallback_src = ""

        # 1. 尝试 mihomo DNS listener（仅当 53 端口在监听时）
        import socket as _sock
        dns_listening = False
        try:
            with _sock.create_connection(("127.0.0.1", 53), timeout=0.3):
                dns_listening = True
        except OSError:
            pass

        if dns_listening:
            try:
                r = subprocess.run(
                    ["dig", "@127.0.0.1", "+short", "+timeout=5", domain, "A"],
                    capture_output=True, text=True, timeout=7
                )
                fallback_ips = [l.strip() for l in r.stdout.splitlines()
                                if l.strip() and not l.strip().endswith(".")]
                if fallback_ips:
                    fallback_src = "mihomo DNS"
            except Exception:
                pass

        # 2. mihomo DNS 不可用或无结果，用系统 DNS
        if not fallback_ips:
            try:
                r = subprocess.run(
                    ["dig", "+short", "+timeout=3", domain, "A"],
                    capture_output=True, text=True, timeout=5
                )
                fallback_ips = [l.strip() for l in r.stdout.splitlines()
                                if l.strip() and not l.strip().endswith(".")]
                if fallback_ips:
                    fallback_src = "系统 DNS"
            except Exception:
                pass

        if fallback_ips:
            print(f"  {DIM}(Clash API 无结果，{fallback_src} 解析到:){NC}")
            for ip in fallback_ips:
                resolved_ips.append(ip)
                is_fake = ip.startswith("198.18.") or ip.startswith("198.19.")
                tag = f"{RED}fakeip{NC}" if is_fake else f"{GREEN}real{NC}"
                print(f"  A → {ip}  [{tag}]")
        else:
            print(f"  {YELLOW}无 A 记录{NC}")

    else:
        print(f"  {RED}DNS 查询失败 (API 不可达){NC}")

    return resolved_ips


def _provider_match(provider, domain, ips):
    """Tri-state evaluation. External sources and ambiguous addresses stay unknown."""
    if not isinstance(provider, dict) or provider.get("type") != "inline":
        return None
    entries = provider.get("payload")
    if not isinstance(entries, list) or not all(isinstance(x, str) for x in entries):
        return None
    if provider.get("behavior") == "domain":
        unknown = False
        for value in entries:
            value = value.lower()
            if value.startswith("+."):
                if domain == value[2:] or domain.endswith(value[1:]):
                    return True
            elif "*" in value or value.startswith("."):
                unknown = True
            elif domain == value:
                return True
        return None if unknown else False
    if provider.get("behavior") == "ipcidr" and ips:
        try:
            nets = [ipaddress.ip_network(x, strict=False) for x in entries]
            addresses = [ipaddress.ip_address(x) for x in ips]
            if any(ip in ipaddress.ip_network("198.18.0.0/15") for ip in addresses):
                return None
            results = {any(ip in net for net in nets) for ip in addresses}
            return results.pop() if len(results) == 1 else None
        except ValueError:
            return None
    return None


def _match_sets(kind, payload, providers, domain, ips):
    if kind == "RuleSet":
        return _provider_match(providers.get(payload), domain, ips)
    # The API emits flat expressions like ((RuleSet,a) && (RuleSet,b)).
    op = " && " if kind == "AND" else " || "
    if not (payload.startswith("(") and payload.endswith(")")):
        return None
    terms = payload[1:-1].split(op)
    values = []
    for term in terms:
        match = re.fullmatch(r"\(RuleSet,([^(),]+)\)", term.strip())
        values.append(_provider_match(providers.get(match[1]), domain, ips) if match else None)
    if kind == "AND":
        return False if False in values else None if None in values else True
    return True if True in values else None if None in values else False


def _section_rules(domain: str, resolved_ips: list, api: str, secret: str,
                   noresolve_can_match: bool = True,
                   noresolve_payloads: set = None, providers=None, evidence=None) -> tuple:
    """
    [2/4] 规则匹配 — 按引擎规则顺序逐条预测。

    Args:
        noresolve_can_match: 当前连接是否带真实目的 IP。域名经 HTTP 代理 / fake-ip
            进来时为 False——此时引擎走到 no-resolve 的 IP 规则尚未解析，会跳过它们。
        noresolve_payloads: 配置里带 no-resolve 的 IP 规则 payload 集合（_load_noresolve_payloads）。
    返回 (predicted_rule, predicted_proxy)。
    """
    print(f"\n{BOLD}[2/4] 规则匹配{NC}")
    rules_data = _api_get(api, "/rules", secret)
    if not rules_data:
        print(f"  {RED}无法获取规则列表{NC}")
        return None, None

    noresolve_payloads = noresolve_payloads or set()
    skipped_noresolve: list = []   # 因 no-resolve 被跳过、但本可命中的规则（用于提示）

    predicted_rule = predicted_proxy = None
    uncertain = []
    if evidence is not None:
        evidence["unresolved"] = uncertain
    for rule in rules_data.get("rules", []):
        if rule.get("extra", {}).get("disabled"):
            continue
        rtype   = rule.get("type", "")
        payload = rule.get("payload", "")
        proxy   = rule.get("proxy", "")

        matched = False
        detail  = ""

        if rtype in {"RuleSet", "AND", "OR"}:
            matched = _match_sets(rtype, payload, providers or {}, domain.lower(), resolved_ips)
            if matched is None:
                uncertain.append(f"{rtype}({payload})")
            detail = "内联规则集预测"
        elif rtype == "DomainSuffix":
            if domain == payload or domain.endswith("." + payload):
                matched = True
                detail  = f"域名后缀 {payload}"
        elif rtype == "DomainKeyword":
            if payload in domain:
                matched = True
                detail  = f"域名关键词 {payload}"
        elif rtype == "Domain":
            if domain == payload:
                matched = True
                detail  = f"精确域名 {payload}"
        elif rtype == "IPCIDR" and resolved_ips:
            # no-resolve 的 IP 规则只在连接本身带真实目的 IP 时才会被引擎匹配。
            # 域名经 HTTP 代理 / fake-ip 进来时，引擎走到这条还没解析 → 跳过，
            # 否则误报命中（典型坑：100.64.0.0/10,DIRECT,no-resolve 被预测成 DIRECT，
            # 实际却落兜底走 proxy）。
            if (not noresolve_can_match) and payload in noresolve_payloads:
                if _cidr_contains_any(payload, resolved_ips):
                    skipped_noresolve.append((rtype, payload, proxy))
                continue
            try:
                net = ipaddress.ip_network(payload, strict=False)
                for ip in resolved_ips:
                    if ipaddress.ip_address(ip) in net:
                        matched = True
                        detail  = f"IP {ip} ∈ {payload}"
                        break
            except ValueError:
                pass
        elif rtype == "Match":
            matched = True
            detail  = "兜底规则"
        else:
            uncertain.append(f"{rtype}({payload})")

        if matched:
            predicted_rule  = rule
            predicted_proxy = proxy
            idx       = rule.get("index", "?")
            hit_count = rule.get("extra", {}).get("hitCount", 0)
            print(f"  规则 #{idx}: {CYAN}{rtype}({payload}){NC} → {BOLD}{proxy}{NC}")
            print(f"  匹配原因: {detail}")
            print(f"  历史命中: {hit_count} 次")

            if uncertain:
                print(f"  {YELLOW}仅为候选，前面有 {len(uncertain)} 条规则无法判断"
                      f"（{', '.join(uncertain[-3:])}）{NC}")

            if skipped_noresolve:
                nr_str = ", ".join(
                    f"{t}({p})→{pr}" for t, p, pr in skipped_noresolve[-3:]
                )
                print(f"  {YELLOW}注: 跳过了 {len(skipped_noresolve)} 条 no-resolve IP 规则 "
                      f"(域名连接下引擎不解析，本应命中却不命中): {nr_str}{NC}")
            break

    if not predicted_rule:
        print(f"  {YELLOW}未找到可确认的规则{NC}" if uncertain else f"  {YELLOW}未匹配任何规则{NC}")

    return predicted_rule, None if uncertain else predicted_proxy


def _section_connectivity(scheme: str, domain: str, port, path: str,
                          mode: dict | None = None, result=None) -> tuple:
    """[3/4] 连通性测试 — 走真实路径测试（经系统代理或 TUN）。

    Args:
        mode: _detect_mode() 的返回值，用于标注流量实际走向。
    返回 (lines, remote_ip)，由调用方负责打印，支持后台并发执行。
    """
    if port:
        test_url = f"{scheme}://{domain}:{port}{path}"
    else:
        test_url = f"{scheme}://{domain}{path}"
    lines = [f"\n{BOLD}[3/4] 连通性测试{NC}  {test_url}"]

    cmd = ["curl", "-sS", "-o", "/dev/null", "-w",
           "%{http_code} %{time_connect} %{time_total} %{remote_ip}",
           "--max-time", "8", "--connect-timeout", "5"]
    if scheme == "https":
        cmd.append("-k")   # 内网自签证书常见
    cmd.append(test_url)

    remote_ip = ""
    if result is None:
        result = {}
    result.update(ok=False, curl_exit=None, http_status=None)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=12)
        parts = r.stdout.strip().split()
        result["curl_exit"] = r.returncode
        if parts and parts[0].isdigit():
            result["http_status"] = int(parts[0]) or None
        if len(parts) >= 4 and not r.returncode:
            http_code, t_conn, t_total, remote_ip = parts
            result["ok"] = http_code[0] in "23"
            cc = GREEN if result["ok"] else RED

            # remote_ip == 127.0.0.1 说明 curl 连到了本地代理/TUN，不是目标服务器
            # 根据当前模式标注实际走向，避免误导
            if remote_ip == "127.0.0.1" and mode:
                if mode["tun_enabled"]:
                    via = f"{DIM}via TUN{NC}"
                else:
                    via = f"{DIM}via HTTP 代理 :{mode['mixed_port']}{NC}"
                lines.append(f"  HTTP {cc}{http_code}{NC}  "
                             f"连接 {float(t_conn)*1000:.0f}ms  "
                             f"总计 {float(t_total)*1000:.0f}ms  "
                             f"[{via}]")
            else:
                lines.append(f"  HTTP {cc}{http_code}{NC}  "
                             f"连接 {float(t_conn)*1000:.0f}ms  "
                             f"总计 {float(t_total)*1000:.0f}ms  "
                             f"目标IP {remote_ip}")
        elif r.returncode != 0:
            lines.append(f"  {RED}✗ 连接失败{NC} (exit {r.returncode})")
            for line in r.stderr.strip().splitlines():
                if line.strip():
                    lines.append(f"  {RED}{line.strip()}{NC}")
        else:
            lines.append(f"  {YELLOW}? 无输出 (curl exit {r.returncode}){NC}")
    except subprocess.TimeoutExpired:
        lines.append(f"  {RED}✗ 超时 (>8s){NC}")
    except Exception as e:
        lines.append(f"  {RED}✗ {e}{NC}")

    return lines, remote_ip


def _grep_log_connections(domain: str, max_entries: int = 5) -> list:
    """从 mihomo/sing-box 日志中 grep 域名的最近连接记录。

    解析格式：[TCP] src --> domain:port match Rule(payload) using group[node]

    Args:
        domain: 目标域名
        max_entries: 最多返回几条（去重后）

    Returns:
        [{"time": "07:42:13", "proto": "TCP", "rule": "DomainSuffix(github.com)",
          "chain": "proxy[日本4(IP)(直连)]"}, ...]
    """
    import os as _os
    home = _os.path.expanduser("~")
    log_candidates = [
        f"{home}/.config/mihomo/mihomo.log",
        f"{home}/.config/sing-box/sing-box.log",
    ]
    # 尝试从日志文件 grep
    lines = []
    for f in log_candidates:
        if not _os.path.isfile(f):
            continue
        try:
            r = subprocess.run(
                ["grep", "--text", "-F", "--", f"--> {domain}:", f],
                capture_output=True, text=True, timeout=5
            )
            if r.stdout.strip():
                lines = r.stdout.strip().splitlines()
                break
        except Exception:
            pass

    # 日志文件没结果（可能被 systemd journal 截走），尝试 journalctl
    if not lines:
        import platform as _plat
        if _plat.system() == "Linux":
            try:
                r = subprocess.run(
                    ["journalctl", "--user", "--no-pager", "-u", "mihomo.service",
                     "-u", "sing-box.service", "--since", "24 hours ago",
                     "--grep", f"-- {domain}:"],
                    capture_output=True, text=True, timeout=5
                )
                if r.stdout.strip():
                    lines = r.stdout.strip().splitlines()
            except Exception:
                pass

    if not lines:
        return []

    # 解析并去重（按 rule+chain 去重，保留最近的）
    results = []
    seen = set()
    for line in reversed(lines):
        # time="2026-04-25T07:42:13..." ... [TCP] ... match Rule using chain
        t_match = re.search(r'(\d{4}-\d{2}-\d{2}T[\d:.]+(?:Z|[+-]\d\d:\d\d)?)', line)
        p_match = re.search(r'\[(TCP|UDP)\]', line)
        r_match = re.search(r'match\s+(.+?)\s+using\s+', line)
        c_match = re.search(r'using\s+(.+?)(?:\s*$|")', line)

        if r_match and c_match:
            entry_time = t_match.group(1) if t_match else "?"
            proto = p_match.group(1) if p_match else "?"
            rule = r_match.group(1)
            chain = c_match.group(1)
            key = f"{rule}|{chain}"
            if key not in seen:
                seen.add(key)
                results.append({
                    "time": entry_time, "proto": proto,
                    "rule": rule, "chain": chain,
                })
            if len(results) >= max_entries:
                break

    results.reverse()  # 时间正序
    return results


def _section_connections(domain: str, resolved_ips: list,
                         predicted_proxy: str, api: str, secret: str):
    """[4/4] 实际连接验证 — 从 Clash API 活跃连接 + 日志历史中取路由信息。"""
    print(f"\n{BOLD}[4/4] 实际连接{NC}")

    host_conns = []
    ip_conns = []
    for _ in range(3):
        data = _api_get(api, "/connections", secret)
        if data and isinstance(data, dict):
            for c in (data.get("connections") or []):
                m  = c.get("metadata", {})
                di = m.get("destinationIP", "")
                # sniffer/TUN 模式下 host 可能是目的 IP 或为空，真实域名落在
                # sniffHost（嗅探到的 SNI / HTTP Host）。两字段独立判断、不互相
                # 遮蔽：任一匹配即纳入；只有两者都缺失（纯 IP）才按目的 IP 回退
                hosts = [x for x in (m.get("host", ""), m.get("sniffHost", "")) if x]
                if any(x == domain or x.endswith("." + domain) for x in hosts):
                    host_conns.append(c)
                elif not hosts and di and di in resolved_ips:
                    # host/sniffHost 都没有的纯 IP 连接才回退；任一字段非空但
                    # 指向别的域名的连接，即使同 IP 也不算进来——否则共享 IP 下
                    # 会把同 IP 别站的活跃连接误算成本域名
                    ip_conns.append(c)
        if host_conns or ip_conns:
            break
        time.sleep(0.3)
    # host 精确匹配优先；只有全是无 host 的连接时才回退到按 IP 匹配的那批
    domain_conns = host_conns if host_conns else ip_conns

    if not domain_conns:
        # 没有活跃连接，从引擎日志中捞历史记录
        log_conns = _grep_log_connections(domain)
        if log_conns:
            print(f"  {DIM}(无活跃连接，以下仅为历史记录，无法验证本次路径){NC}")
            for entry in log_conns:
                print(f"  {entry['time']}  {entry['proto']} → "
                      f"{CYAN}{entry['rule']}{NC} using "
                      f"{GREEN}{entry['chain']}{NC}")
        else:
            print(f"  {DIM}无活跃连接，日志中也无记录{NC}")
            if predicted_proxy:
                print(f"  {DIM}基于规则预测，该域名应走: {BOLD}{predicted_proxy}{NC}")
        return {"recent": log_conns, "source": "history" if log_conns else "none"}

    def fmt_bytes(b: int) -> str:
        if b < 1024:        return f"{b}B"
        if b < 1024 * 1024: return f"{b/1024:.1f}K"
        return f"{b/1024/1024:.1f}M"

    # 按完整链路聚合：相同链路的连接合并计数、流量累加，不再逐条平铺
    groups: dict = {}
    for c in domain_conns:
        chains = c.get("chains", [])
        chain_str = " → ".join(reversed(chains)) if chains else "?"
        g = groups.setdefault(chain_str, {"chains": chains, "count": 0,
                                          "up": 0, "down": 0})
        g["count"] += 1
        g["up"]   += c.get("upload", 0)
        g["down"] += c.get("download", 0)

    # 是否符合预测：预测的组名出现在链路任意一跳即算命中。
    #   proxy 链 chains=[节点, proxy-tuic, proxy] → 含 'proxy' → 符合
    #   DIRECT 链 chains=['DIRECT']              → 不含       → 不符合
    # （不再纠结 chains[0] 是末端节点还是 chains[-1] 是入口组——用集合判定消除歧义）
    def _matches(chains: list):
        if not predicted_proxy:
            return None
        return any(ch.lower() == predicted_proxy.lower() for ch in chains)

    total = len(domain_conns)
    print(f"  {DIM}(mihomo 当前活跃连接 {total} 条){NC}")
    if predicted_proxy:
        print(f"  应走(规则预测): {BOLD}{predicted_proxy}{NC}")
    print("  实走:")

    items = [(_matches(g["chains"]), s, g) for s, g in groups.items()]
    items.sort(key=lambda x: (x[0] is not True, -x[2]["count"]))  # 符合在前，多的在前

    match_n = mismatch_n = 0
    for ok, chain_str, g in items:
        if ok is True:
            mark = f"{GREEN}✓{NC}"; match_n += g["count"]
        elif ok is False:
            mark = f"{YELLOW}✗{NC}"; mismatch_n += g["count"]
        else:
            mark = " "
        flow = f"↑{fmt_bytes(g['up'])} ↓{fmt_bytes(g['down'])}"
        print(f"    {mark} {chain_str}  {DIM}·{NC}  {g['count']} 条  {DIM}{flow}{NC}")

    active = {"source": "active", "groups": groups, "recent": []}
    if not predicted_proxy:
        return active
    if mismatch_n == 0:
        print(f"  {GREEN}✓ 结论: 全部 {total} 条都走 {predicted_proxy}，与规则一致{NC}")
    elif match_n == 0:
        print(f"  {YELLOW}✗ 结论: {total} 条都没走 {predicted_proxy}；"
              f"规则可能未生效，或被前置规则截胡{NC}")
    else:
        print(f"  {YELLOW}⚠ 结论: {match_n} 条新连接已走 {predicted_proxy}，"
              f"另 {mismatch_n} 条仍走旧链路{NC}")
        print(f"  {DIM}     旧链路是改规则前建立的连接（建连时已定死，不随规则切换），"
              f"会随超时自然断开；{NC}")
        print(f"  {DIM}     刷新页面后即全部走 {predicted_proxy}。{NC}")
    return active


def cmd_trace(raw_input: str, api: str, secret: str, config: dict = None):
    """proxyctl trace — 诊断域名的完整访问链路。

    --json 模式：丢弃人类打印；末尾输出 envelope。
    """
    import io as _io_mod
    import sys as _sys
    import threading
    try:
        from proxyctl.explain import GLOBAL_FLAGS_REF as _gf
        as_json = bool(_gf().get("json"))
    except Exception:
        as_json = False

    _real_stdout = _sys.stdout
    if as_json:
        _sys.stdout = _io_mod.StringIO()

    scheme, domain, port, path = _parse_input(raw_input)
    mode = _detect_mode()
    fakeip_active = mode["enhanced_mode"] == "fake-ip"
    tun_label = f"{GREEN}TUN on{NC}" if mode["tun_enabled"] else f"{DIM}TUN off{NC}"
    dns_label  = f"{CYAN}{mode['enhanced_mode']}{NC}"
    print(f"{DIM}模式: {tun_label}  DNS: {dns_label}  代理端口: {mode['mixed_port']}{NC}\n")

    collector: dict = {
        "input": raw_input,
        "parsed": {"scheme": scheme, "domain": domain, "port": port, "path": path},
        "mode": mode,
        "stages": {
            "dns": {"resolved": [], "skipped": False},
            "rules": {"predicted_rule": None, "predicted_proxy": None},
            "connectivity": {"lines": []},
            "connections": {"recent": []},
        },
    }

    connectivity_result = [None]
    probe = {}
    def _run_connectivity():
        connectivity_result[0] = _section_connectivity(scheme, domain, port, path, mode, result=probe)

    t = threading.Thread(target=_run_connectivity)
    t.start()

    if _is_ip(domain):
        print(f"{BOLD}[1/4] DNS 解析{NC}  {domain}  {DIM}(IP 地址，跳过){NC}")
        resolved_ips = [domain]
        collector["stages"]["dns"] = {"resolved": [domain], "skipped": True}
    else:
        resolved_ips = _section_dns(domain, api, secret, fakeip_active)
        collector["stages"]["dns"] = {"resolved": list(resolved_ips), "skipped": False}

    # no-resolve 的 IP 规则只在连接带真实目的 IP 时才会被引擎匹配：
    #   - 目标输入就是 IP
    #   - redir-host + TUN on（内核按真实 IP 路由）
    # 域名经 HTTP 代理 / fake-ip 进来时尚未解析 → 这些规则被引擎跳过
    noresolve_can_match = _is_ip(domain) or (
        mode["enhanced_mode"] != "fake-ip" and mode["tun_enabled"]
    )
    directory = Path((config or {}).get("config_dir") or Path.home() / ".config")
    path_cfg = directory / "mihomo/config.yaml"
    try:
        providers = yaml.safe_load(path_cfg.read_text()).get("rule-providers", {})
        if not isinstance(providers, dict):
            providers = {}
    except (OSError, yaml.YAMLError, AttributeError):
        providers = {}
    evidence = {}
    predicted_rule, predicted_proxy = _section_rules(
        domain, resolved_ips, api, secret,
        noresolve_can_match, _load_noresolve_payloads(path_cfg), providers, evidence,
    )
    collector["stages"]["rules"] = {
        **evidence,
        "predicted_rule": predicted_rule,
        "predicted_proxy": predicted_proxy,
    }

    t.join()
    lines, remote_ip = connectivity_result[0]
    for line in lines:
        print(line)
    collector["stages"]["connectivity"] = {
        **probe,
        "remote_ip": remote_ip,
        "lines": [_strip_ansi(line) for line in lines],
    }

    connections = _section_connections(domain, resolved_ips, predicted_proxy, api, secret)
    collector["stages"]["connections"] = connections or {"source": "active", "recent": []}
    from proxyctl._io import emit_json, envelope, OK, NETWORK_ERR
    ok = probe.get("ok", False)
    code = OK if ok else NETWORK_ERR

    if as_json:
        _sys.stdout = _real_stdout
        emit_json(envelope("trace", data=collector, ok=ok, code=code))
    if as_json or not ok:
        _sys.exit(code)


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
def _strip_ansi(s: str) -> str:
    return _ANSI_RE.sub("", s).strip()
