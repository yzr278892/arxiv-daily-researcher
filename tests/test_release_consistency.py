"""A tag cannot publish server images with stale public deployment references."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


CHECK_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_release_consistency.py"


class ReleaseConsistencyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.worker = "ghcr.io/example/researcher:5.0"
        self.webui = "ghcr.io/example/researcher-config-panel:5.0"
        (self.root / "VERSION").write_text("5.0\n", encoding="utf-8")
        (self.root / "CHANGELOG.md").write_text("# Changelog\n\n## v5.0 — 开发中，未发布\n", encoding="utf-8")
        (self.root / "docker-compose.yml").write_text(
            f"services:\n  worker:\n    image: {self.worker}\n  panel:\n    image: '{self.webui}'\n",
            encoding="utf-8",
        )
        self.release_notes = self.root / "docs" / "release-v5.0.md"
        self.release_notes.parent.mkdir()
        images = f"| Worker | `{self.worker}` |\n| WebUI | `{self.webui}` |\n"
        self.release_notes.write_text(
            f"## v5.0\n\n{images}\n"
            "[Guide](https://github.com/example/researcher/blob/v5.0/docs/guides/deployment.md#upgrade)\n",
            encoding="utf-8",
        )
        for filename in ("README.md", "README_EN.md"):
            (self.root / filename).write_text(
                "```bash\ngit clone --branch v5.0 https://github.com/example/researcher.git\n```\n\n"
                + images,
                encoding="utf-8",
            )

    def check(self, *, tag="v5.0", repository="example/researcher"):
        return subprocess.run(
            [sys.executable, str(CHECK_SCRIPT), "--root", str(self.root),
             "--tag", tag, "--repository", repository],
            capture_output=True, text=True, check=False,
        )

    def test_matching_release_accepts_quoted_compose_images_and_repeated_examples(self):
        with (self.root / "README_EN.md").open("a", encoding="utf-8") as handle:
            handle.write(f"\n```bash\ndocker pull {self.worker}\n```\n")
        result = self.check(repository="Example/Researcher")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Release v5.0", result.stdout)

    def test_tag_mismatch_is_rejected(self):
        result = self.check(tag="v4.7")
        self.assertEqual(result.returncode, 1)
        self.assertIn("does not match VERSION", result.stderr)

    def test_optional_collector_can_reuse_the_pinned_worker_image(self):
        with (self.root / "docker-compose.yml").open("a", encoding="utf-8") as handle:
            handle.write(f"  arxiv-collector:\n    profiles: [arxiv-collector]\n    image: {self.worker}\n")
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_additional_service_rejects_stale_floating_and_unrelated_images(self):
        path = self.root / "docker-compose.yml"
        original = path.read_text(encoding="utf-8")
        for image in (self.worker.replace(":5.0", ":4.7"), self.worker.replace(":5.0", ":latest"), "example/other:5.0"):
            with self.subTest(image=image):
                path.write_text(original + f"  arxiv-collector:\n    profiles: [arxiv-collector]\n    image: {image}\n", encoding="utf-8")
                result = self.check()
                self.assertEqual(result.returncode, 1)
                self.assertIn("docker-compose.yml", result.stderr)

    def test_reused_worker_does_not_replace_required_webui_image(self):
        path = self.root / "docker-compose.yml"
        path.write_text(path.read_text(encoding="utf-8").replace(self.webui, self.worker), encoding="utf-8")
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("include both", result.stderr)

    def test_changelog_first_version_must_match_even_if_matching_version_appears_later(self):
        (self.root / "CHANGELOG.md").write_text(
            "# Changelog\n\n## 🚀 v4.7 — Earlier release\n\n## v5.0\n", encoding="utf-8"
        )
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("CHANGELOG.md first version entry is v4.7; expected v5.0", result.stderr)

    def test_missing_changelog_file_or_version_entry_is_rejected(self):
        path = self.root / "CHANGELOG.md"
        path.write_text("# Changelog\n\nNo version entry yet.\n", encoding="utf-8")
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("CHANGELOG.md has no version entry", result.stderr)
        path.unlink()
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("CHANGELOG.md: could not read", result.stderr)

    def test_each_compose_image_must_match_the_version(self):
        path = self.root / "docker-compose.yml"
        original = path.read_text(encoding="utf-8")
        for image in (self.worker, self.webui):
            with self.subTest(image=image):
                path.write_text(original.replace(image, image.replace(":5.0", ":4.7")), encoding="utf-8")
                result = self.check()
                self.assertEqual(result.returncode, 1)
                self.assertIn("docker-compose.yml", result.stderr)

    def test_each_readme_rejects_stale_missing_or_floating_image_references(self):
        for filename in ("README.md", "README_EN.md"):
            path = self.root / filename
            original = path.read_text(encoding="utf-8")
            for replacement in (self.webui.replace(":5.0", ":4.7"), "", self.webui.replace(":5.0", ":latest")):
                with self.subTest(filename=filename, replacement=replacement):
                    path.write_text(original.replace(self.webui, replacement), encoding="utf-8")
                    result = self.check()
                    self.assertEqual(result.returncode, 1)
                    self.assertIn(filename, result.stderr)
            path.write_text(original, encoding="utf-8")

    def test_readme_rejects_clone_tag_different_from_the_image_version(self):
        path = self.root / "README_EN.md"
        original = path.read_text(encoding="utf-8")
        for command in (
            "git clone --branch v4.7",
            "git clone --branch='v4.7'",
            "git clone \\\n  -b v4.7",
        ):
            with self.subTest(command=command):
                path.write_text(original.replace("git clone --branch v5.0", command), encoding="utf-8")
                result = self.check()
                self.assertEqual(result.returncode, 1)
                self.assertIn("README_EN.md git clone refers to v4.7. Expected v5.0.", result.stderr)

    def test_release_notes_must_match_the_version_and_both_images(self):
        original = self.release_notes.read_text(encoding="utf-8")
        self.release_notes.write_text(
            original.replace("## v5.0", "## v4.7").replace(self.webui, self.webui.replace(":5.0", ":4.7")),
            encoding="utf-8",
        )
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("docs/release-v5.0.md first version entry is v4.7", result.stderr)
        self.assertIn("docs/release-v5.0.md GHCR references must match both release images", result.stderr)
        self.release_notes.unlink()
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("docs/release-v5.0.md: could not read the release file", result.stderr)

    def test_release_notes_reject_stale_versioned_links_to_project_guides(self):
        original = self.release_notes.read_text(encoding="utf-8")
        self.release_notes.write_text(original.replace("/blob/v5.0/", "/blob/v4.7/"), encoding="utf-8")
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("docs/release-v5.0.md user guide links refer to v4.7. Expected v5.0.", result.stderr)

    def test_image_repository_must_match_publication_destination(self):
        result = self.check(repository="another-owner/researcher")
        self.assertEqual(result.returncode, 1)
        self.assertIn("docker-compose.yml", result.stderr)
        self.assertIn("README.md", result.stderr)
        self.assertIn("README_EN.md", result.stderr)

    def test_missing_release_file_has_an_actionable_error(self):
        (self.root / "README_EN.md").unlink()
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("README_EN.md: could not read", result.stderr)

    def test_source_build_is_not_a_valid_public_deployment(self):
        path = self.root / "docker-compose.yml"
        path.write_text(path.read_text(encoding="utf-8").replace(
            "  worker:\n", "  worker:\n    build: .\n"
        ), encoding="utf-8")
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn("keep source builds in tests/docker-compose.yml", result.stderr)


if __name__ == "__main__":
    unittest.main()
