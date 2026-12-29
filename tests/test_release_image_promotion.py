"""Exercise the image release gate without a Docker daemon or registry."""

import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "promote_release_images.sh"
pytestmark = pytest.mark.skipif(not shutil.which("bash") or not shutil.which("jq"), reason="requires bash and jq")
WORKER = "ghcr.io/example/project"
WEBUI = WORKER + "-config-panel"


@pytest.fixture
def promote(tmp_path):
    docker = tmp_path / "docker"
    docker.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
log = Path(os.environ["DOCKER_COMMANDS"])
with log.open("a", encoding="utf-8") as stream:
    stream.write(json.dumps(args) + "\\n")
registry_file = Path(os.environ["DOCKER_REGISTRY"])
registry = json.loads(registry_file.read_text())
failure = os.environ["FAILURE"]

if args[2] == "inspect":
    ref = args[3]
    if ref not in registry:
        sys.exit("ERROR: " + ref + ": not found")
    print(json.dumps(registry[ref]))
elif "--dry-run" in args or args[args.index("-t") + 1].endswith(":5.0"):
    webui = "-config-panel@" in args[-1]
    version = "sha256:" + ("2" if webui else "1") * 64
    entries = [
        {"platform": {"os": "linux", "architecture": architecture}, "digest": ref.split("@")[1]}
        for architecture, ref in zip(("amd64", "arm64"), args[-2:])
    ]
    if failure == "webui-manifest" and webui:
        entries.pop()
    manifest = {"digest": version, "manifests": entries + [
        {"platform": {"os": "unknown", "architecture": "unknown"}, "digest": "sha256:" + "7" * 64}
    ]}
    if "--dry-run" in args:
        print(json.dumps(manifest))
    else:
        tag = args[args.index("-t") + 1]
        if failure == "webui-tag" and webui:
            sys.exit(1)
        if failure == "bad-fixed-tag" and webui:
            entries[0]["digest"] = "sha256:" + "6" * 64
        registry[tag] = manifest
        registry[tag.removesuffix(":5.0") + "@" + version] = manifest
else:
    tag = args[args.index("-t") + 1]
    ref = args[-1]
    webui_advance = tag.endswith("-config-panel:latest") and ref.endswith("2" * 64)
    if webui_advance and failure == "webui-latest":
        sys.exit(1)
    if webui_advance and failure == "webui-latest-once" and log.read_text().count(json.dumps(args)) == 1:
        sys.exit(1)
    registry[tag] = registry[ref]
    if webui_advance and failure == "webui-reply-lost":
        registry_file.write_text(json.dumps(registry))
        sys.exit(1)

registry_file.write_text(json.dumps(registry))
""",
        encoding="utf-8",
    )
    docker.chmod(0o755)
    for index, arch in enumerate(("amd64", "arm64")):
        path = tmp_path / f"release-image-digests-{arch}"
        path.mkdir()
        for target, char in zip(("worker", "webui"), ("ab", "cd")[index]):
            (path / target).write_text("sha256:" + char * 64 + "\n", encoding="ascii")

    def run(failure="", *, first_release=False, reuse_registry=False):
        calls = tmp_path / "docker-calls.jsonl"
        registry = tmp_path / "docker-registry.json"
        state = {}
        if not first_release:
            for image, char in ((WORKER, "9"), (WEBUI, "8")):
                digest = "sha256:" + char * 64
                state[image + ":latest"] = {"digest": digest}
                state[image + "@" + digest] = state[image + ":latest"]
        if not reuse_registry:
            registry.write_text(json.dumps(state), encoding="utf-8")
        calls.write_text("", encoding="utf-8")
        environment = dict(os.environ, DOCKER_COMMANDS=str(calls), DOCKER_REGISTRY=str(registry), FAILURE=failure)
        environment["PATH"] = str(tmp_path) + os.pathsep + environment["PATH"]
        result = subprocess.run(
            ["bash", str(SCRIPT), "example/project", "5.0", str(tmp_path)],
            cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=10,
        )
        log = [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines()]
        return result, log, json.loads(registry.read_text(encoding="utf-8"))

    return run


def test_both_manifests_are_validated_before_version_and_latest_tags(promote):
    result, calls, state = promote()
    assert result.returncode == 0, result.stderr
    assert all("--dry-run" in command for command in calls[:2])
    assert [command[command.index("-t") + 1] for command in calls if "-t" in command] == [
        WORKER + ":5.0", WEBUI + ":5.0", WORKER + ":latest", WEBUI + ":latest",
    ]
    for image in (WORKER, WEBUI):
        assert state[image + ":latest"]["digest"] == state[image + ":5.0"]["digest"]


def test_bad_webui_manifest_prevents_any_tag_publication(promote):
    result, calls, _ = promote("webui-manifest")
    assert result.returncode == 1
    assert "both Linux platforms" in result.stderr
    assert len(calls) == 2 and all("--dry-run" in command for command in calls)


def test_error_publishing_second_version_leaves_latest_untouched(promote):
    result, calls, state = promote("webui-tag")
    assert result.returncode == 1
    assert [command[command.index("-t") + 1] for command in calls if "-t" in command] == [
        WORKER + ":5.0", WEBUI + ":5.0",
    ]
    assert WEBUI + ":5.0" not in state

    result, calls, retried_state = promote(reuse_registry=True)
    assert result.returncode == 0, result.stderr
    assert [command[command.index("-t") + 1] for command in calls if "-t" in command] == [
        WEBUI + ":5.0", WORKER + ":latest", WEBUI + ":latest",
    ]
    assert retried_state[WORKER + ":5.0"] == state[WORKER + ":5.0"]


def test_wrong_fixed_platform_digest_blocks_latest_promotion(promote):
    result, calls, state = promote("bad-fixed-tag")
    assert result.returncode != 0
    assert "does not match the verified platform digests" in result.stderr
    assert not any("-t" in command and any(value.endswith(":latest") for value in command) for command in calls)
    assert state[WORKER + ":latest"]["digest"] == "sha256:" + "9" * 64
    assert state[WEBUI + ":latest"]["digest"] == "sha256:" + "8" * 64

    result, calls, retried_state = promote(reuse_registry=True)
    assert result.returncode == 1
    assert f"{WEBUI}:5.0 does not match the verified platform digests" in result.stderr
    assert not any("-t" in command for command in calls)
    assert retried_state == state


def test_repeating_successful_promotion_leaves_all_tags_untouched(promote):
    result, _, state = promote()
    assert result.returncode == 0, result.stderr
    result, calls, retried_state = promote(reuse_registry=True)
    assert result.returncode == 0, result.stderr
    assert not any("-t" in command for command in calls)
    assert retried_state == state


def test_error_updating_second_latest_restores_both_previous_tags(promote):
    result, calls, state = promote("webui-latest")
    assert result.returncode != 0
    assert sum("-t" in command and WEBUI + ":latest" in command for command in calls) == 3
    assert state[WORKER + ":latest"]["digest"] == "sha256:" + "9" * 64
    assert state[WEBUI + ":latest"]["digest"] == "sha256:" + "8" * 64
    assert "Rerun with these verified image digests" in result.stderr


@pytest.mark.parametrize("failure", ["webui-latest-once", "webui-reply-lost"])
def test_latest_promotion_recovers_transient_or_ambiguous_write(promote, failure):
    result, _, state = promote(failure, first_release=True)
    assert result.returncode == 0, result.stderr
    assert state[WORKER + ":latest"] == state[WORKER + ":5.0"]
    assert state[WEBUI + ":latest"] == state[WEBUI + ":5.0"]


def test_first_release_provides_a_verified_rerun_after_permanent_failure(promote):
    result, _, state = promote("webui-latest", first_release=True)
    assert result.returncode != 0
    assert "had no previous digest to restore" in result.stderr
    assert "Rerun with these verified image digests" in result.stderr
    assert {WORKER + ":5.0", WEBUI + ":5.0"} <= state.keys()
    result, _, state = promote(reuse_registry=True)
    assert result.returncode == 0, result.stderr
    for image in (WORKER, WEBUI):
        assert state[image + ":latest"] == state[image + ":5.0"]
