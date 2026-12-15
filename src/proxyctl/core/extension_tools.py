"""Agent-facing scaffolding, validation and offline replay."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from .plugin import Plugin


def scaffold(directory, name):
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name):
        raise ValueError("Expected a lowercase plugin id")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (name + ".py")
    with path.open("x", encoding="utf8") as stream:
        stream.write(f'''from proxyctl.core.plugin import Plugin


class Extension(Plugin):
    name = "{name}"

    def observe(self, ctx):
        return {{"ready": False}}

    def before_trace(self, ctx):
        if ctx["domain"] == "service.example" and not ctx["extensions"][self.name]["data"]["ready"]:
            return "Unavailable"

    def scenarios(self):
        return [("service.example", {{"ready": False}}, True),
                ("service.example", {{"ready": True}}, False)]
''')
    return {"created": str(path)}


def validate(registry, name, replay=False):
    import inspect
    if registry.errors:
        raise ValueError(str(registry.errors))
    plugin = next((p for p in registry.plugins if p.name == name), None)
    if plugin is None:
        raise ValueError(f"Plugin not loaded: {name}")
    hooks = []
    for key, fn in inspect.getmembers(Plugin, inspect.isfunction):
        if key.startswith("_") or getattr(type(plugin), key) is fn:
            continue
        inspect.signature(getattr(plugin, key)).bind(*[{}] * (len(inspect.signature(fn).parameters)-1))
        hooks.append(key)
    count = 0
    if replay:
        for domain, facts, denied in plugin.scenarios():
            ctx = {"domain": domain, "config": plugin.config,
                   "extensions": {name: {"data": facts}}}
            actual = plugin.before_trace(ctx)
            if (actual is not None) != denied:
                raise ValueError(f"Scenario {count+1} failed")
            count += 1
        if not count:
            raise ValueError("No scenarios declared")
    return {"name": name, "hooks": hooks, "passed": count}


def isolated(action, name, directory, config):
    # Apply restrictions before importing any user code, including module initializers.
    if sys.platform != "darwin":
        raise ValueError("Offline sandbox unavailable on this platform")
    policy = ("(version 1)(allow default)(deny network*)(deny file-write*)"
              "(deny process-fork)(deny process-exec (require-not (literal "
              + json.dumps(os.path.realpath(sys.executable)) + ")))")
    child = subprocess.run(["/usr/bin/sandbox-exec", "-p", policy, sys.executable,
                            "-B", "-m", "proxyctl.core.extension_tools", action, name, str(directory)],
                           input=json.dumps(config), text=True, capture_output=True, timeout=12)
    if child.returncode:
        raise ValueError(child.stderr.strip()[-500:] or "sandbox failed")
    return json.loads(child.stdout)


if __name__ == "__main__":
    from contextlib import redirect_stdout
    from .plugin import build_registry
    with redirect_stdout(sys.stderr):
        registry = build_registry(json.load(sys.stdin), sys.argv[3])
        result = validate(registry, sys.argv[2], sys.argv[1] == "test")
    print(json.dumps(result))
