#!/usr/bin/env python3
"""Check server release tags and public deployment references without I/O side effects."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path


_VERSION_RE = re.compile(r"[0-9][A-Za-z0-9_.-]{0,127}\Z")
_REPOSITORY_RE = re.compile(r"[a-z0-9_.-]+/[a-z0-9_.-]+\Z")
_COMPOSE_IMAGE_RE = re.compile(r"^\s*image:\s*([^\r\n#]*)", re.MULTILINE)
_GHCR_IMAGE_RE = re.compile(
    r"\bghcr\.io/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"
    r"(?::[A-Za-z0-9_.-]+)?(?:@sha256:[A-Fa-f0-9]+)?"
)
_VERSION_HEADING_RE = re.compile(
    r"^##[ \t]+[^\r\n]*?\bv([0-9][A-Za-z0-9_.-]{0,127})(?=$|[^A-Za-z0-9_.-])",
    re.MULTILINE,
)
_CLONE_TAG_RE = re.compile(
    r"\bgit[ \t]+clone[ \t]+[^\r\n]*?(?:--branch(?:[ \t]+|=)|-b[ \t]+)"
    r"['\"]?(v[0-9][A-Za-z0-9_.-]{0,127})(?=$|[\s'\"`])",
)


def _read_release_file(root: Path, filename: str, errors: list[str]) -> str | None:
    try:
        return (root / filename).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        errors.append(f"{filename}: could not read the release file ({type(exc).__name__}).")
        return None


def release_consistency_errors(root: Path, *, tag: str, repository: str) -> list[str]:
    """Require public deployment references and notes to match the server release.

    Development branches may still document the latest published images while
    VERSION names the next release. Call this check for a release candidate,
    before publication; it never rewrites those deployment files itself.
    """
    errors: list[str] = []
    documents: dict[str, str] = {}
    for filename in ("VERSION", "CHANGELOG.md", "docker-compose.yml", "README.md", "README_EN.md"):
        document = _read_release_file(root, filename, errors)
        if document is not None:
            documents[filename] = document

    version = documents.get("VERSION", "").strip()
    if not _VERSION_RE.fullmatch(version):
        errors.append("VERSION must contain one numeric-leading Docker image tag, such as 5.0.")
        return errors
    expected_tag = f"v{version}"
    if tag != expected_tag:
        errors.append(f"Release tag {tag!r} does not match VERSION ({version}); expected {expected_tag}.")

    notes = f"docs/release-{expected_tag}.md"
    notes_document = _read_release_file(root, notes, errors)
    if notes_document is not None:
        documents[notes] = notes_document

    for filename in ("CHANGELOG.md", notes):
        if filename not in documents:
            continue
        first_entry = _VERSION_HEADING_RE.search(documents[filename])
        if first_entry is None:
            errors.append(f"{filename} has no version entry; expected {expected_tag} first.")
        elif first_entry.group(1) != version:
            errors.append(
                f"{filename} first version entry is v{first_entry.group(1)}; expected {expected_tag}."
            )

    normalized_repository = repository.strip().lower()
    if not _REPOSITORY_RE.fullmatch(normalized_repository):
        errors.append("Repository must be an owner/name pair for the GHCR images.")
        return errors
    expected = {
        f"ghcr.io/{normalized_repository}:{version}",
        f"ghcr.io/{normalized_repository}-config-panel:{version}",
    }
    compose = documents.get("docker-compose.yml")
    if compose is not None:
        images = [value.strip().strip("\"'") for value in _COMPOSE_IMAGE_RE.findall(compose)]
        # Optional services, such as the metadata collector, reuse the Worker
        # image. Every referenced image must still be pinned to this release,
        # and both the Worker and WebUI images must be present.
        if set(images) != expected:
            errors.append(
                "docker-compose.yml must use only the release images and include both: "
                + ", ".join(sorted(expected))
                + "; found " + (", ".join(images) or "no literal image references") + "."
            )
        if re.search(r"^\s+build:", compose, re.MULTILINE):
            errors.append("docker-compose.yml must deploy published images; keep source builds in tests/docker-compose.yml.")

    for filename in ("README.md", "README_EN.md", notes):
        if filename not in documents:
            continue
        references = set(_GHCR_IMAGE_RE.findall(documents[filename]))
        if references != expected:
            errors.append(
                f"{filename} GHCR references must match both release images: "
                + ", ".join(sorted(expected))
                + "; found " + (", ".join(sorted(references)) or "none") + "."
            )

    for filename in ("README.md", "README_EN.md"):
        clone_tags = set(_CLONE_TAG_RE.findall(documents.get(filename, "").replace("\\\n", " ")))
        unexpected_tags = sorted(clone_tags - {expected_tag})
        if unexpected_tags:
            errors.append(
                f"{filename} git clone refers to {', '.join(unexpected_tags)}. Expected {expected_tag}."
            )

    if notes_document is not None:
        versioned_guide_links = re.findall(
            rf"\bhttps://github\.com/{re.escape(normalized_repository)}/blob/(v[^/\s]+)/"
            r"(?:docs/guides/|README(?:_EN)?\.md\b|CHANGELOG\.md\b)",
            notes_document,
        )
        unexpected_tags = sorted(set(versioned_guide_links) - {expected_tag})
        if unexpected_tags:
            errors.append(
                f"{notes} user guide links refer to {', '.join(unexpected_tags)}. Expected {expected_tag}."
            )
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True, help="Release Git tag, for example v5.0")
    parser.add_argument("--repository", required=True, help="GitHub owner/repository used for GHCR publication")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    errors = release_consistency_errors(args.root, tag=args.tag, repository=args.repository)
    if errors:
        print("Release consistency check failed:\n- " + "\n- ".join(errors), file=sys.stderr)
        return 1
    print(f"Release {args.tag}: VERSION, CHANGELOG, release notes, Compose and both READMEs agree.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
