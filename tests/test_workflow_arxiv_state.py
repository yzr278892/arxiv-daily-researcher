"""Exercise the state and collector inputs declared by research workflows."""

from pathlib import Path
import re
import shutil
from types import SimpleNamespace

import pytest

from test_arxiv_cache import atom_page
from test_arxiv_cache_integration import Clock, Response, Upstream, controller
from utils.arxiv_client import create_arxiv_transport
from utils.arxiv_collector import ArxivCollectorClient
from utils.arxiv_request import ArxivRequestController, ArxivRequestDeferred


WORKFLOWS = ("daily-run.yml", "trend-research.yml")
ROOT = Path(__file__).resolve().parents[1]
TOKEN = "synthetic-collector-token-0123456789abcdef"
URL = "https://export.arxiv.org/api/query?search_query=cat%3Aquant-ph&max_results=1"


def _workflow(name):
    return (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")


def _cache_step(text, action):
    # Read just the literal cache settings used by these two workflows. The
    # behavioral tests below migrate real state through the declared paths.
    blocks = text.split("      - name:")
    selected = [block for block in blocks if re.search(r"uses:\s*actions/cache/" + action + r"@\S+", block)]
    assert len(selected) == 1
    block = selected[0]
    paths = re.search(r"(?m)^          path: \|\n((?:            [^\n]+\n)+)", block)
    assert paths is not None
    key = re.search(r"(?m)^          key:\s*(.+)$", block)
    assert key is not None
    return [line.strip() for line in paths[1].splitlines()], key[1].strip()


def _copy_paths(paths, source, destination):
    for value in paths:
        relative = Path(value.rstrip("/"))
        assert not relative.is_absolute() and ".." not in relative.parts
        origin = source / relative
        target = destination / relative
        if origin.is_dir():
            shutil.copytree(origin, target, dirs_exist_ok=True)
        elif origin.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(origin, target)


def _job_collector_env(text, variables, secrets):
    match = re.search(r"(?m)^    env:\n((?:      [A-Z_]+: .+\n)+)", text)
    assert match is not None
    result = {}
    for key, expression in re.findall(r"(?m)^      ([A-Z_]+): (.+)$", match[1]):
        if not key.startswith("ARXIV_COLLECTOR_"):
            continue
        expression = expression.removeprefix("${{").removesuffix("}}").strip()
        value = ""
        for reference in expression.split("||"):
            namespace, name = reference.strip().split(".", 1)
            assert namespace in {"vars", "secrets"}
            value = {"vars": variables, "secrets": secrets}[namespace].get(name, "")
            if value:
                break
        result[key] = value
    return result


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_declared_cache_roundtrip_keeps_cooldown_and_successful_pages(tmp_path, workflow):
    before, snapshot, after = [tmp_path / part for part in ("first", "cache", "restored")]
    clock = Clock()
    first_upstream = Upstream([
        Response(atom_page(["2611.00001v1"], items_per_page=1)),
        Response(status=429, headers={"Retry-After": "3600"}),
    ])
    first = controller(before / "data", clock, first_upstream)
    first.get(URL)
    with pytest.raises(ArxivRequestDeferred) as failure:
        first.get(URL.replace("quant-ph", "cs.AI"))
    restore_paths, _ = _cache_step(_workflow(workflow), "restore")
    save_paths, _ = _cache_step(_workflow(workflow), "save")
    _copy_paths(save_paths, before, snapshot)
    _copy_paths(restore_paths, snapshot, after)
    second_upstream = Upstream([])
    second = controller(after / "data", clock, second_upstream)
    assert second.status()["cooldown_until"] == failure.value.retry_at
    assert second.get(URL).status_code == 200
    with pytest.raises(ArxivRequestDeferred) as restored:
        second.get(URL.replace("quant-ph", "cs.AI"))
    assert restored.value.retry_at == failure.value.retry_at
    assert second_upstream.calls == []


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_rerunning_the_same_actions_run_can_save_new_state(workflow):
    text = _workflow(workflow)
    _, restore = _cache_step(text, "restore")
    _, save = _cache_step(text, "save")
    assert restore == save
    render = lambda attempt: save.replace("${{ github.run_id }}", "12345").replace("${{ github.run_attempt }}", str(attempt))
    # Actions caches are immutable: a retry needs a different key to save the
    # state it changed rather than reusing the first attempt's snapshot.
    assert render(1) != render(2)


@pytest.mark.parametrize("workflow", WORKFLOWS)
@pytest.mark.parametrize("mode", ["variables", "secrets", "local"])
def test_declared_job_environment_selects_the_requested_collector(tmp_path, workflow, mode):
    variables = {"ARXIV_COLLECTOR_URL": "https://collector.example.com"} if mode == "variables" else {}
    secrets = {"ARXIV_COLLECTOR_TOKEN": TOKEN} if mode != "local" else {}
    if mode == "secrets":
        secrets["ARXIV_COLLECTOR_URL"] = "https://collector.example.com"
    values = _job_collector_env(_workflow(workflow), variables, secrets)
    settings = SimpleNamespace(DATA_DIR=tmp_path, get_proxy_dict=lambda _: None, **values)
    transport = create_arxiv_transport(settings)
    try:
        if mode == "local":
            assert isinstance(transport.controller, ArxivRequestController)
        else:
            assert isinstance(transport.controller, ArxivCollectorClient)
            assert transport.controller.base_url == "https://collector.example.com"
    finally:
        transport.close()


def test_both_workflows_serialize_the_same_shared_state():
    concurrency = []
    for workflow in WORKFLOWS:
        match = re.search(r"(?m)^concurrency:\n  group: ([^\n]+)\n  cancel-in-progress: ([^\n]+)", _workflow(workflow))
        assert match is not None
        assert "${{" not in match[1]
        assert match[2].strip() == "false"
        concurrency.append(match[1].strip())
    assert len(set(concurrency)) == 1
