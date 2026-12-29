#!/usr/bin/env python3
"""Check a resolved Compose configuration for mounts that shadow release code."""

from __future__ import annotations

import json
import sys
from pathlib import PurePosixPath


_SERVICES = {"arxiv-daily-researcher", "config-panel", "arxiv-collector"}
_IMAGES = {"arxiv-daily-researcher", "arxiv-daily-researcher-config-panel"}
_CODE_PATHS = tuple(map(PurePosixPath, (
    "/app/sitecustomize.py",
    "/app/src/utils/history_report_patch.py",
    "/usr/local/lib/python3.12/site-packages/sitecustomize.py",
)))


def main() -> int:
    try:
        services = json.load(sys.stdin)["services"]
        if not isinstance(services, dict) or not services:
            raise ValueError
    except (ValueError, KeyError, TypeError):
        print("Supply the JSON output of docker compose config --format json.", file=sys.stderr)
        return 2

    conflicts = []
    for name, service in services.items():
        image = service.get("image", "").rsplit("/", 1)[-1].split("@", 1)[0].split(":", 1)[0]
        if name not in _SERVICES and image not in _IMAGES:
            continue
        for mount in service.get("volumes", []):
            target = PurePosixPath(mount["target"])
            if any(code_path.is_relative_to(target) for code_path in _CODE_PATHS):
                conflicts.append((name, str(target)))

    if conflicts:
        for service, target in conflicts:
            print(f"Remove the legacy code mount from {service}: {target}", file=sys.stderr)
        return 1
    print("No release code is shadowed by legacy mounts.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
