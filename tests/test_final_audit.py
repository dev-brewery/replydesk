"""Unit tests for the final_audit pattern scanner (T18).

All patterns and planted text here are synthetic; no real pattern
values are reproduced.
"""
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import final_audit  # noqa: E402


class TestPatternScanner(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def write(self, rel: str, text: str) -> Path:
        p = self.dir / rel
        p.write_text(text, encoding="utf-8")
        return p

    def test_planted_pattern_caught(self):
        f = self.write("leak.md", "The planted pattern is in this line.\n")
        pats = final_audit.load_patterns(self.write(
            ".privacy-patterns", "# comment\nplanted.pattern\n"))
        hits = final_audit.scan_files(pats, [f.relative_to(self.dir)], self.dir)
        self.assertIn(f.relative_to(self.dir), hits)
        self.assertEqual(hits[f.relative_to(self.dir)], ["planted.pattern"])

    def test_clean_file_passes(self):
        f = self.write("clean.md", "Ridgeline Plumbing, Cedar Falls.\n")
        pats = final_audit.load_patterns(self.write(
            ".privacy-patterns", "nowhere-town\nlan\\.prefix\\.\n"))
        self.assertEqual(final_audit.scan_files(pats, [f.relative_to(self.dir)],
                                                self.dir), {})

    def test_case_insensitive_and_multiline(self):
        f = self.write("cfg.txt", "host = lan.prefix.77\nok\n")
        hits = final_audit.scan_text(["lan\\.prefix\\."], f.read_text())
        self.assertEqual(hits, ["lan\\.prefix\\."])

    def test_comments_and_blanks_stripped(self):
        pats = final_audit.load_patterns(self.write(
            ".privacy-patterns", "# note\n\n  \npattern-one\n"))
        self.assertEqual(pats, ["pattern-one"])

    def test_missing_pattern_file_means_no_patterns(self):
        self.assertEqual(final_audit.load_patterns(self.dir / "nope"), [])


class TestHistoryScan(unittest.TestCase):
    """History leg runs against a synthetic temp git repo."""

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.git("init", "-q")

    def git(self, *args):
        identity = ["-c", "user.name=test", "-c",
                    "user.email=test@example.invalid"]
        subprocess.run(["git", "-C", str(self.dir), *identity, *args],
                       check=True, capture_output=True)

    def commit(self, name: str, text: str):
        (self.dir / name).write_text(text, encoding="utf-8")
        self.git("add", name)
        self.git("commit", "-q", "-m", f"add {name}")

    def test_planted_commit_detected(self):
        self.commit("leak.txt", "harmless line\nplanted pattern here\n")
        hits = final_audit.scan_history(["planted.pattern"], self.dir)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[list(hits)[0]], ["planted.pattern"])

    def test_clean_history_clean(self):
        self.commit("clean.txt", "Ridgeline Plumbing, Cedar Falls.\n")
        self.assertEqual(
            final_audit.scan_history(["planted.pattern"], self.dir), {})

    def test_no_patterns_means_no_scan(self):
        self.assertEqual(final_audit.scan_history([], self.dir), {})

    def test_commit_message_hit_detected(self):
        self.git("commit", "-q", "--allow-empty", "-m", "planted pattern")
        hits = final_audit.scan_history(["planted.pattern"], self.dir)
        self.assertEqual(len(hits), 1)


class TestPatternFileInUse(unittest.TestCase):
    """The pattern file in use never flags itself; every other file counts."""

    EXAMPLE = Path(".privacy-patterns.example")
    REAL = Path(".privacy-patterns")

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.git("init", "-q")
        # The shipped example file, read at runtime so its patterns are
        # never spelled out in this (tracked, scanned) test file.
        self.commit(str(self.EXAMPLE), (final_audit.REPO / self.EXAMPLE)
                    .read_text(encoding="utf-8"))

    def git(self, *args):
        identity = ["-c", "user.name=test", "-c",
                    "user.email=test@example.invalid"]
        subprocess.run(["git", "-C", str(self.dir), *identity, *args],
                       check=True, capture_output=True)

    def commit(self, name: str, text: str):
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        self.git("add", "-f", name)
        self.git("commit", "-q", "-m", "synthetic commit")

    def scan(self):
        """Both scans with the pattern file main() would pick."""
        used = final_audit.select_pattern_file(self.dir)
        pats = final_audit.load_patterns(self.dir / used)
        self.assertTrue(pats)
        files = final_audit.tracked_files(self.dir)
        return (final_audit.scan_files(pats, files, self.dir, used),
                final_audit.scan_history(pats, self.dir, used))

    def example_literal(self) -> str:
        """A shipped example pattern that is plain text, so matches itself."""
        pats = final_audit.load_patterns(self.dir / self.EXAMPLE)
        return next(p for p in pats if p.replace("-", "").isalpha())

    def test_fresh_clone_example_file_is_clean(self):
        self.assertEqual(final_audit.select_pattern_file(self.dir),
                         self.EXAMPLE)
        self.assertEqual(self.scan(), ({}, {}))

    def test_example_in_use_still_catches_other_files(self):
        lit = self.example_literal()
        # Same basename in a subdirectory, and .env, are not the file in use.
        planted = ["leak.md", "sub/.privacy-patterns.example", ".env"]
        for name in planted:
            self.commit(name, f"see {lit} here\n")
        tree, history = self.scan()
        self.assertEqual(set(tree), {Path(n) for n in planted})
        self.assertEqual(len(history), len(planted))

    def test_leak_deleted_from_tree_still_caught_in_history(self):
        self.commit("leak.md", f"see {self.example_literal()} here\n")
        self.git("rm", "-q", "leak.md")
        self.git("commit", "-q", "-m", "remove file")
        tree, history = self.scan()
        self.assertEqual(tree, {})
        self.assertEqual(len(history), 1)

    def test_real_file_in_use_is_left_out_of_both_scans(self):
        self.commit(str(self.REAL), "planted-pattern\n")
        self.assertEqual(final_audit.select_pattern_file(self.dir), self.REAL)
        self.assertEqual(self.scan(), ({}, {}))
        # The scans skip it, so the path check has to report it.
        tracked, revs = self.leaks()
        self.assertEqual(tracked, [self.REAL])
        self.assertEqual(len(revs), 1)

    def leaks(self):
        return final_audit.real_pattern_file_leaks(
            final_audit.tracked_files(self.dir), self.dir)

    def test_local_only_real_file_is_not_a_leak(self):
        (self.dir / self.REAL).write_text("planted-pattern\n", encoding="utf-8")
        self.assertEqual(self.leaks(), ([], []))

    def test_untracked_real_file_still_caught_in_history(self):
        self.commit(str(self.REAL), "planted-pattern\n")
        self.git("rm", "-q", "--cached", str(self.REAL))
        self.git("commit", "-q", "-m", "untrack file")
        tracked, revs = self.leaks()
        self.assertEqual(tracked, [])
        self.assertEqual(len(revs), 1)

    def test_real_file_added_by_merge_commit_is_caught(self):
        self.git("checkout", "-q", "-b", "side")
        self.commit("side.md", "ok\n")
        self.git("checkout", "-q", "-")
        self.commit("main.md", "ok\n")
        self.git("merge", "-q", "--no-commit", "--no-ff", "side")
        self.commit(str(self.REAL), "planted-pattern\n")
        self.git("rm", "-q", "--cached", str(self.REAL))
        self.git("commit", "-q", "-m", "untrack file")
        tracked, revs = self.leaks()
        self.assertEqual(tracked, [])
        self.assertEqual(len(revs), 1)

    def test_real_file_in_subdirectory_is_caught(self):
        self.commit("sub/.privacy-patterns", "planted-pattern\n")
        tracked, revs = self.leaks()
        self.assertEqual(tracked, [Path("sub/.privacy-patterns")])
        self.assertEqual(len(revs), 1)

    def test_main_fails_only_when_real_file_was_committed(self):
        for leaks, code in ((([], []), 0), (([self.REAL], []), 1),
                            (([], ["abc123"]), 1)):
            with self.subTest(leaks=leaks), \
                    mock.patch.multiple(
                        final_audit,
                        tracked_files=mock.Mock(return_value=[]),
                        run_suite=mock.Mock(return_value=0),
                        scan_history=mock.Mock(return_value={}),
                        real_pattern_file_leaks=mock.Mock(return_value=leaks),
                    ), mock.patch("builtins.print"):
                self.assertEqual(final_audit.main(), code)

    def test_real_pattern_in_example_file_is_caught(self):
        self.commit(str(self.REAL), "planted-pattern\n")
        self.commit(str(self.EXAMPLE), "planted-pattern\n")
        tree, history = self.scan()
        self.assertEqual(set(tree), {self.EXAMPLE})
        self.assertEqual(len(history), 1)


if __name__ == "__main__":
    unittest.main()
