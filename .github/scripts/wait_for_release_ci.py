"""Require successful main push CI for the exact commit being released."""

import json
import os
import subprocess
import sys
import time


class GateError(RuntimeError):
    """The release does not have verified successful CI."""


def main_ci_runs(repo, sha):
    result = subprocess.run(
        [
            "gh", "api", "--method", "GET",
            f"repos/{repo}/actions/workflows/ci.yml/runs",
            "-f", "branch=main", "-f", "event=push",
            "-f", f"head_sha={sha}", "-F", "per_page=1",
        ],
        check=True, capture_output=True, text=True, timeout=30,
    )
    return json.loads(result.stdout)["workflow_runs"]


def wait_for_ci(repo, sha, *, timeout=1500, interval=30):
    deadline = time.monotonic() + timeout
    last_status = None
    while True:
        runs = main_ci_runs(repo, sha)
        status = "no matching main push CI run yet"
        if runs:
            run = runs[0]
            if (run["head_sha"], run["head_branch"], run["event"]) != (
                sha, "main", "push"
            ):
                raise GateError("GitHub returned CI for a different commit, branch or event")

            status = f'CI {run["html_url"]}: {run["status"]}'
            if run["status"] == "completed":
                if run["conclusion"] != "success":
                    raise GateError(
                        f'{status} ({run["conclusion"]}); fix/re-run main CI before retrying release'
                    )
                print(f"{status} (success)", flush=True)
                return

        if status != last_status:
            print(status, flush=True)
            last_status = status
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise GateError(f"Timed out waiting for successful main push CI for {sha}")
        time.sleep(min(interval, remaining))


def main():
    if os.environ.get("GITHUB_REF_TYPE") != "tag":
        raise GateError("Release verification must run on a tag, not a branch")

    sha = subprocess.check_output(
        ["git", "rev-parse", "HEAD^{commit}"], text=True, timeout=10,
    ).strip()
    wait_for_ci(os.environ["GITHUB_REPOSITORY"], sha)


if __name__ == "__main__":
    try:
        main()
    except (GateError, subprocess.SubprocessError, OSError, ValueError, KeyError) as exc:
        print(f"Release blocked: {exc}", file=sys.stderr)
        sys.exit(1)
