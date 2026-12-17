"""Tests for scripts/changelog.py against throwaway git repositories.

Run from the repository root: python3 -B -m unittest discover -s scripts/tests
"""

import importlib.util
import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "changelog.py"
spec = importlib.util.spec_from_file_location("changelog", SCRIPT)
changelog = importlib.util.module_from_spec(spec)
sys.modules["changelog"] = changelog  # dataclasses look the module up
spec.loader.exec_module(changelog)

ENV = {
    "GIT_AUTHOR_NAME": "Demo",
    "GIT_AUTHOR_EMAIL": "demo@example.test",
    "GIT_COMMITTER_NAME": "Demo",
    "GIT_COMMITTER_EMAIL": "demo@example.test",
    "GIT_AUTHOR_DATE": "2026-12-01T10:00:00Z",
    "GIT_COMMITTER_DATE": "2026-12-01T10:00:00Z",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "PATH": "/usr/bin:/bin",
}


class Repo:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.n = 0
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.path), *args],
            env=ENV,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def commit(self, subject: str) -> str:
        self.n += 1
        (self.path / f"f{self.n}.txt").write_text(subject)
        self.git("add", ".")
        self.git("commit", "-q", "-m", subject, "-m", "Body line that is not in the changelog.")
        return self.git("rev-parse", "--short=7", "HEAD")

    def branch_and_merge(
        self, name: str, *subjects: str, merge_subject: str | None = None
    ) -> list[str]:
        self.git("checkout", "-q", "-b", name)
        shas = [self.commit(s) for s in subjects]
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", name, "-m", merge_subject or f"Merge branch '{name}'")
        return shas


class ChangelogTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Repo(Path(tmp.name))
        self.root = self.repo.commit("Initial commit")
        self.readme = self.repo.branch_and_merge("docs/project-readme", "docs: add project README")
        self.feature = self.repo.branch_and_merge(
            "feat/ledger", "feat(ledger): add accounts", "test(ledger): cover posting"
        )

    def render(self, rev: str = "HEAD") -> str:
        return changelog.render("1.0.0-rc.1", changelog.sections(self.repo.path, rev))

    def test_one_section_per_merged_branch_newest_first(self) -> None:
        text = self.render()
        self.assertIn("## 1.0.0-rc.1", text)
        ledger = text.index("### 2026-12-01 · `feat/ledger`")
        readme = text.index("### 2026-12-01 · `docs/project-readme`")
        direct = text.index("### 2026-12-01 · `Direct commits`")
        self.assertLess(ledger, readme)
        self.assertLess(readme, direct)
        # Branch commits in git log order (newest first), subjects only.
        self.assertIn(
            f"- test(ledger): cover posting ({self.feature[1]})\n- feat(ledger): add accounts ({self.feature[0]})",
            text,
        )
        self.assertIn(f"- Initial commit ({self.root})", text)
        self.assertNotIn("Body line", text)
        self.assertNotIn("Merge branch", text)

    def test_open_branch_commits_are_listed_as_not_merged_yet(self) -> None:
        self.repo.git("checkout", "-q", "-b", "feat/open")
        sha = self.repo.commit("feat(api): half done")
        text = self.render()
        self.assertTrue(
            text.split("## 1.0.0-rc.1\n\n", 1)[1].startswith("### 2026-12-01 · `Not merged yet`")
        )
        self.assertIn(f"- feat(api): half done ({sha})", text)
        # main itself has nothing unmerged.
        self.assertNotIn("Not merged yet", self.render("main"))

    def test_same_history_gives_identical_output(self) -> None:
        self.assertEqual(self.render(), self.render())

    def test_merges_with_other_subjects_are_refused(self) -> None:
        self.repo.branch_and_merge("fix/x", "fix: y", merge_subject="Merge pull request #1")
        with self.assertRaises(changelog.GitError):
            self.render()

    def test_check_mode_exit_codes(self) -> None:
        out = self.repo.path / "CHANGELOG.md"
        (self.repo.path / "VERSION").write_text("1.0.0-rc.1\n")
        args = ["--repo", str(self.repo.path)]
        self.assertEqual(changelog.main([*args, "--output", str(out)]), 0)
        self.assertEqual(changelog.main([*args, "--check", str(out)]), 0)
        self.repo.branch_and_merge("feat/more", "feat: more")
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(changelog.main([*args, "--check", str(out)]), 1)
        self.assertIn("out of date", err.getvalue())

    def test_git_errors_exit_2(self) -> None:
        with redirect_stderr(io.StringIO()):
            self.assertEqual(
                changelog.main(
                    ["--repo", str(self.repo.path), "--rev", "no-such-ref", "--version", "x"]
                ),
                2,
            )


if __name__ == "__main__":
    unittest.main()
