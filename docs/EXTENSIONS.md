# Network plugins

Use `check --plugin ID` for target-only checks. For `recover --plugin ID`, implement plan_recovery(ctx) returning Recovery(resource, desired, apply, verify, requires_sudo). Planning must be read-only. A dry run serializes public descriptions only. A real run checks all planners for conflicts, revalidates before each write and stops on failed verification. Earlier successful operations are not rolled back. Legacy callbacks do not participate in conflict detection.

Install trusted Python modules in ~/.config/proxyctl/plugins/*.py. Name each Plugin subclass uniquely. Use proxyctl plugins --json to inspect discovery and load errors. Store private settings below extensions.<plugin-id>.

```python
from proxyctl.core.plugin import Plugin, CheckTarget

class Lab(Plugin):
    name = "lab"

    def observe(self, ctx):
        return {"ready": self.config["extensions"]["lab"]["ready"]}

    def before_trace(self, ctx):
        if ctx["domain"] == "storage.example" and not ctx["extensions"][self.name]["data"]["ready"]:
            return "Connect to the lab first"

    def check_targets(self, ctx):
        if ctx["extensions"][self.name].get("data", {}).get("ready"):
            return [CheckTarget("storage", "tcp:storage.example:443", "tcp")]
        return []
```

Set required_trace_plugins to [lab] to block trace if the guard cannot load. Guards receive domain, scheme and port before DNS and connectivity. Return None to allow or a reason to stop all trace probes. This does not filter other programs or commands.

observe returns JSON facts. A snapshot is shared by sections or targets within a diagnostic invocation. Observations may fail, in which case the entry contains error instead of data. New commands and DNS/route phases sample again. Keep observations read-only and never return secrets.

For migration, replace corp_dns with plugin settings and supply check_targets, observe and before_trace. Use dns_hooks returning DnsHook(name, activate, deactivate) for service-specific DNS and route_hooks for routes. on_start follows start/restart route activation, on_stop runs during teardown, on_recover follows recovery. Treat these callbacks as trusted, idempotent operations. Legacy callbacks are not simulated by dry-run.

## User-session runtime

Run `proxyctl plugins scaffold lab` to create a new module without replacing existing files. On macOS use `proxyctl plugins validate lab` for hook signatures and `proxyctl plugins test lab` for offline scenarios. Each scenarios() entry contains a host, simulated observation dict and expected denial boolean. Both commands import modules in a restricted subprocess. Plugins remain trusted local code during normal operation.

Run `proxyctl plugins watch` in a macOS LaunchAgent under the login user. on_network(ctx) receives startup, network (coalesced route changes) and periodic (30s fallback) events with a fresh versioned snapshot. Keep callbacks idempotent, bounded and conditional on engine state. status can reuse the latest snapshot for three seconds. check refreshes it. Trace guards and writes always sample independently. Never include credentials in observation data.

The root DNS job no longer sources shell extensions. Install the reviewed generic script with `sudo install -o root -g wheel -m 755 scripts/dns-watchdog /Library/PrivilegedHelperTools/proxyctl-dns-watchdog` and refresh the daemon plist with `proxyctl dns-lock --reload`. Move local policies to user callbacks before switching. Python WatchdogLayer snippets are deprecated. Privileged operations must use separate narrowly scoped helpers installed by the administrator.
