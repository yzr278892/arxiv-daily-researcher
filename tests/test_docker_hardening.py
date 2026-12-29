"""Regression checks for Docker entrypoint crontab and compose hardening."""

from __future__ import annotations

from pathlib import Path
import re


REPO_ROOT = Path(__file__).resolve().parents[1]


def test_entrypoint_installs_crontab_via_temp_file_without_writing_etc_cron_d():
    script = (REPO_ROOT / "docker/entrypoint.sh").read_text(encoding="utf-8")
    assert "rm -f /etc/cron.d/arxiv-daily" in script
    assert "> /etc/cron.d/arxiv-daily" not in script
    assert "mktemp /tmp/arxiv-daily-cron." in script
    assert 'crontab -u "$ADR_APP_USER" "$cron_tmp"' in script


def test_compose_arxiv_collector_omits_env_file_and_brackets_ipv6_healthcheck():
    for rel in ("docker-compose.yml", "tests/docker-compose.yml"):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        section = text[text.index("  arxiv-collector:"):]
        assert "env_file:" not in section, f"{rel} still injects full .env via env_file"
        assert "f'[{h}]'" in section, f"{rel} healthcheck must bracket IPv6 hosts"
        assert "h='::1' if h=='::'" in section


def test_dockerfile_webui_stage_copies_every_imported_utils_module():
    import ast

    dockerfile = (REPO_ROOT / "docker/Dockerfile").read_text(encoding="utf-8")
    webui_stage = dockerfile[dockerfile.index("FROM webui-deps AS webui"):]
    copied_utils = set(re.findall(r"src/utils/([A-Za-z0-9_]+)\.py", webui_stage))

    def imported_utils(path: Path) -> set[str]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module == "utils":
                    for alias in node.names:
                        if (REPO_ROOT / "src/utils" / f"{alias.name}.py").is_file():
                            found.add(alias.name)
                elif node.module.startswith("utils."):
                    mod = node.module.split(".", 2)[1]
                    if (REPO_ROOT / "src/utils" / f"{mod}.py").is_file():
                        found.add(mod)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("utils."):
                        mod = alias.name.split(".", 2)[1]
                        if (REPO_ROOT / "src/utils" / f"{mod}.py").is_file():
                            found.add(mod)
        return found

    queue = set()
    for py_file in (REPO_ROOT / "src/modern_webui").glob("*.py"):
        queue |= imported_utils(py_file)
    visited = set()
    while queue:
        mod = queue.pop()
        if mod in visited:
            continue
        visited.add(mod)
        mod_path = REPO_ROOT / "src/utils" / f"{mod}.py"
        if mod_path.is_file():
            queue |= imported_utils(mod_path) - visited

    missing = sorted(visited - copied_utils)
    assert not missing, f"Dockerfile webui stage missing utils modules: {missing}"
