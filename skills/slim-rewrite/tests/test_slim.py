"""Tests of slim-rewrite. Checks really run; author and readers are functions, so no test uses a model.

    python -m unittest discover -s tests          (or one class at a time, in parallel)
"""
import _thread
import contextlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import processes
import slim
import worth

CALC = '''def add(a, b):
    result = a + b
    if result == result:
        return result
    else:
        return result


def label(value):
    text = str(value)
    text = "<" + text + ">"
    return text
'''
SMALL = 'def add(a, b):\n    return a + b\n\n\ndef label(value):\n    return f"<{value}>"\n'
SMALL_TOO = SMALL.replace("value", "item")
LOOSE = 'def untested(value):\n    doubled = value * 2\n    return doubled\n'
TESTS = '''import unittest
import calc, loose


class T(unittest.TestCase):
    def test_add(self): self.assertEqual(calc.add(2, 3), 5)
    def test_label(self): self.assertEqual(calc.label(7), "<7>")
    def test_loose(self): self.assertTrue(callable(loose.untested))
'''
ADD_BROKEN = {"file": "calc.py", "find": "result = a + b", "replace": "result = a - b", "breaks": "add"}
LABEL_BROKEN = {"file": "calc.py", "find": 'text = "<" + text', "replace": 'text = "[" + text', "breaks": "label"}
LOOSE_BROKEN = {"file": "loose.py", "find": "value * 2", "replace": "value * 3", "breaks": "untested"}


class Case(unittest.TestCase):
    CHECKS = [{"run": ["python", "-B", "-m", "unittest", "test_calc"], "passed": r"Ran (\d+) tests"}]

    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="slim-rewrite-test-", ignore_cleanup_errors=True)
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()
        self.repo = self.root / "repo"
        self.prompts, self.said, self.allowances = [], "done", []
        self.reader_error, self.installed = None, True
        self.reader_prompts, self.reader_views, self.opinions = [], [], []  # the n-th reader answers with the n-th opinion, after that in favor of the rewrite

    def make(self, files, /, **job):
        for path, content in files.items():
            (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / path).write_bytes(content if isinstance(content, bytes) else content.encode())
        for arguments in (["init", "-q"], ["config", "core.autocrlf", "false"], ["add", "-A"],
                          ["-c", "user.name=t", "-c", "user.email=t@localhost", "-c", "commit.gpgsign=false", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", str(self.repo), *arguments], check=True, capture_output=True)
        self.job = {"repo": str(self.repo), "files": ["calc.py"], "timeout": 60, "anyway": True, "knockouts": [ADD_BROKEN, LABEL_BROKEN],
                    "checks": self.CHECKS} | job

    def go(self, *writers, options=()):
        """Run the job; the n-th author call executes the n-th writer (the last one again when they run out)."""
        def author(agent, prompt, folder, model, budget, timeout):
            self.allowances.append(budget)
            if prompt.startswith("The folders A and B"):
                return {"spent": 0.1, "text": self.read(prompt, Path(folder)), "error": self.reader_error}
            self.prompts.append(prompt)
            self.seen = sorted(path.relative_to(folder).as_posix() for path in Path(folder).rglob("*") if path.is_file())
            writers[min(len(self.prompts), len(writers)) - 1](Path(folder))
            return {"spent": 0.1, "text": self.said, "error": None}
        (self.root / "job.json").write_text(json.dumps(self.job))
        runs = self.root / "runs"
        installed = {agent: (lambda *_: [agent], *rest) for agent, (_, *rest) in processes.AGENTS.items()}
        with mock.patch.object(processes, "session", author), mock.patch.dict(processes.AGENTS, installed if self.installed else {}), \
                mock.patch.object(sys, "argv", ["slim.py", str(self.root / "job.json"), "--runs", str(runs), *options]), \
                contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO(), "utf-8")):
            self.exit = slim.main()
        reports = list(runs.glob("*/report.json"))
        self.run_folder = reports[0].parent
        return json.loads(reports[0].read_text(encoding="utf-8"))

    def read(self, prompt, folder):
        """What a reader says: the whole file must be read for the one change, in both versions, unless its opinion differs."""
        path = self.job["files"][0]
        shown = {side: (folder / side / path).read_text(encoding="utf-8") for side in "AB"}
        old = "A" if slim.text_of((self.repo / path).read_bytes(), path).startswith(shown["A"]) else "B"
        new = "AB".replace(old, "")
        self.reader_prompts.append((new, prompt))
        self.reader_views.append((str(folder), shown, sorted((path.stat().st_mtime, path.relative_to(folder).as_posix())
                                                             for path in folder.rglob("*") if path.is_file())))
        opinion = {"better": "new", "read": 1, "edit": [f"{path}:1"], "lost": []} | (self.opinions.pop(0) if self.opinions else {})
        lines = {side: shown[side].count("\n") for side in "AB"}
        places = {old: {"read": [f"{path}:1-{lines[old]}"], "edit": [f"{path}:1"]},
                  new: {"read": [f"{path}:1-{lines[new]}"] if opinion["read"] == 1 else opinion["read"], "edit": opinion["edit"]}}
        return opinion.get("text") or "I read both.\n" + json.dumps({
            "changes": [{"change": "another operation"} | places] * opinion.get("count", 3), "comments_only_in": {old: opinion["lost"], new: []},
            "better": {"new": new, "old": old}.get(opinion["better"], opinion["better"]), "why": "because of \ud800" + opinion["better"]})

    def report_of(self, **job):
        self.make(self.files(), **job)
        return self.go(writes(SMALL))

    def files(self):
        return {"calc.py": CALC, "loose.py": LOOSE, "test_calc.py": TESTS}


def writes(text, name="calc.py"):
    return lambda folder: (folder / name).write_text(text, newline="\n")


class Accepting(Case):
    def test_accepts_smaller_code_and_leaves_the_repository_alone(self):
        self.make(self.files())
        report = self.go(writes(SMALL))
        self.assertEqual((report["status"], self.exit, report["patch_applies"]), ("accepted", 0, True), report)
        self.assertLess(report["tokens_after"], report["tokens_before"])
        self.assertEqual((self.repo / "calc.py").read_text(), CALC)
        self.assertEqual(self.seen, ["calc.py"])
        subprocess.run(["git", "-C", str(self.repo), "apply", report["patch"]], check=True)
        self.assertEqual((self.repo / "calc.py").read_text(), SMALL)
        self.assertEqual(sorted(path.name for path in self.run_folder.iterdir()), ["author", "report.json", "result.patch"])

    def test_keeps_byte_order_mark_and_line_ends(self):
        self.make(self.files() | {"calc.py": b"\xef\xbb\xbf" + CALC.replace("\n", "\r\n").encode()})
        report = self.go(writes(SMALL))
        self.assertEqual(report["status"], "accepted", report)
        subprocess.run(["git", "-C", str(self.repo), "apply", report["patch"]], check=True)
        self.assertEqual((self.repo / "calc.py").read_bytes(), b"\xef\xbb\xbf" + SMALL.replace("\n", "\r\n").encode())

    def test_the_patch_fits_line_ends_that_git_would_convert(self):
        self.make(self.files())
        subprocess.run(["git", "-C", str(self.repo), "config", "core.autocrlf", "true"], check=True)
        report = self.go(writes(SMALL))
        self.assertEqual((report["status"], report["patch_applies"]), ("accepted", True), report)
        self.assertNotIn(b"\r", Path(report["patch"]).read_bytes())  # else it replaces every line
        subprocess.run(["git", "-C", str(self.repo), "apply", report["patch"]], check=True)
        self.assertEqual((self.repo / "calc.py").read_text(), SMALL)  # with this setting Git itself writes the line ends of Windows

    def test_a_file_that_the_user_changed_meanwhile_is_left_alone(self):
        for change in (lambda path: path.write_text("x = 1\n"), lambda path: path.write_bytes(b"\xff"), Path.unlink):
            self.setUp()
            self.make(self.files())

            def write(folder):
                writes(SMALL)(folder)
                change(self.repo / "calc.py")
            self.read = lambda prompt, folder: json.dumps({"better": "A" if (folder / "A/calc.py").read_text() == SMALL else "B", "why": "", "comments_only_in": {"A": [], "B": []},
                                                           "changes": [{"change": "x"} | {side: {"read": ["calc.py:1-99"], "edit": ["calc.py:1"]} for side in "AB"}] * 3})
            report = self.go(write)
            self.assertEqual((report["status"], report["patch_applies"]), ("accepted", False), report)
            self.assertIn("-    result = a + b", Path(report["patch"]).read_text())

    def test_half_a_character_from_the_author_does_not_stop_the_report(self):
        self.said = "\ud83d"
        self.assertEqual(self.report_of()["status"], "accepted")

    def test_the_patch_of_a_job_on_a_folder_in_the_repository_names_the_right_file(self):
        self.make(self.files() | {f"app 日本/{path}": content for path, content in self.files().items()})
        top, self.repo = self.repo, self.repo / "app 日本"
        self.job["repo"] = str(self.repo)
        report = self.go(writes(SMALL))
        self.assertEqual((report["status"], report["patch_applies"]), ("accepted", True), report)
        for place in (top, self.repo):
            subprocess.run(["git", "-C", str(place), "apply", report["patch"]], check=True)
            self.assertEqual(((self.repo / "calc.py").read_text(), (top / "calc.py").read_text()), (SMALL, CALC))
            subprocess.run(["git", "-C", str(top), "checkout", "-q", "."], check=True)

    def test_lines_that_stay_keep_their_line_ends_where_these_are_mixed(self):
        for setting in ("true", "false"):
            for old, ends in ((CALC.replace("\n", "\r\n", 5), "\n"), (CALC.replace("\n", "\r\n").replace("\r\n", "\n", 2), "\r\n")):
                self.setUp()
                self.make(self.files() | {"calc.py": old.encode()})
                subprocess.run(["git", "-C", str(self.repo), "config", "core.autocrlf", setting], check=True)
                report = self.go(writes(SMALL))
                self.assertEqual((report["status"], report["patch_applies"]), ("accepted", True), report)
                changes = {sign: re.findall(rb"(?m)^\%c(?![-+]{2})([^\r\n]*)(\r?\n)" % sign, Path(report["patch"]).read_bytes()) for sign in b"-+"}
                self.assertFalse({line for line, _ in changes[43] if line} & {line for line, _ in changes[45]}, changes)
                self.assertEqual({end.decode() for _, end in changes[43]}, {ends})
                subprocess.run(["git", "-C", str(self.repo), "apply", report["patch"]], check=True)
                self.assertEqual((self.repo / "calc.py").read_text(), SMALL)

    def test_the_patch_does_not_depend_on_the_users_git_settings(self):
        self.make(self.files())
        (self.root / "gitconfig").write_text("[diff]\n\tnoprefix = true\n[color]\n\tui = always\n")
        with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(self.root / "gitconfig")}):
            report = self.go(writes(SMALL))
        self.assertEqual((report["status"], report["patch_applies"]), ("accepted", True), report)


class Repairing(Case):
    def test_repairs_after_a_failure_and_reports_it_to_the_author(self):
        self.make(self.files())
        report = self.go(writes(SMALL.replace("a + b", "a * b")), writes(SMALL))
        self.assertEqual(([entry["score"] > 0 for entry in report["rounds"]], report["status"]), ([True, False], "accepted"), report)
        self.assertIn("AssertionError", self.prompts[1])

    def test_gives_no_patch_when_repair_stalls(self):
        self.make(self.files())
        report = self.go(writes(SMALL.replace("a + b", "a * b")))
        self.assertEqual((report["status"], len(report["rounds"]), self.exit), ("stalled", 4, 1), report)
        self.assertFalse((self.run_folder / "result.patch").exists())


class Limits(Case):
    def test_stops_at_the_budget(self):
        self.make(self.files(), budget=0.1001)
        report = self.go(writes(SMALL.replace("a + b", "a * b")))
        self.assertEqual((report["status"], len(report["rounds"])), ("budget_spent", 1), report)

    def test_unchanged_code_is_no_gain(self):
        self.make(self.files())
        self.assertEqual(self.go(lambda folder: None)["status"], "no_gain")


class Deciding(Case):
    """A rewrite that passes every check is accepted only when it is worth having."""

    def test_two_readers_in_opposite_order_decide_without_knowing_which_is_new(self):
        report = self.report_of()
        self.assertEqual(report["status"], "accepted", report)
        self.assertEqual([new for new, _ in self.reader_prompts], ["B", "A"])
        self.assertEqual(self.reader_prompts[0][1], self.reader_prompts[1][1])
        self.assertEqual(report["irv"], [6 * worth.tokens(CALC), 6 * worth.tokens(SMALL)])
        self.assertEqual(report["places"], [6, 6])
        first, second = ((Path(folder).name, seen) for folder, _, seen in self.reader_views)
        self.assertEqual((first[0], second[0]), ("1", "2"))  # the session can see its folder: a number tells nothing
        for folder, *_ in self.reader_views:
            self.assertNotRegex(folder, r"(?i)slim|rewrit|reader|repo|tokens")  # nor does the rest of the path tell what this is for
            self.assertFalse(Path(folder).parent.parent.exists())
        self.assertEqual((report["not_removed"], "views" in report), ([], False))
        self.assertEqual(first[1], second[1])  # neither names nor time stamps differ when the versions change places
        self.assertEqual([time for time, _ in first[1]], [0, 0])
        for prompt in (self.prompts[0], self.reader_prompts[0][1]):
            self.assertIn("   - x", prompt)  # the subject of the only commit

    def test_the_versions_are_written_in_the_same_order_whichever_is_new(self):
        written, write = [], Path.write_text
        with mock.patch.object(Path, "write_text", lambda path, *rest, **more: (written.append(path.parts[-2]), write(path, *rest, **more))[1]):
            for new in "AB":
                with self.assertRaises(ValueError):
                    worth.read_once(lambda *_: "", self.root / new, {"a.py": "old\n"}, {"a.py": "new\n"}, "", new)
        self.assertEqual(written, ["A", "B"] * 2)
        self.assertEqual([(self.root / new / side / "a.py").read_text() for new in "AB" for side in "AB"], ["new\n", "old\n", "old\n", "new\n"])

    def test_an_objection_goes_to_the_author_once(self):
        self.make(self.files())
        self.opinions = [{"better": "old"}]
        report = self.go(writes(SMALL_TOO), writes(SMALL))
        self.assertEqual((report["status"], len(report["rounds"]), len(self.reader_prompts)), ("accepted", 2, 3), report)
        self.assertIn("because of ?old", self.prompts[1])  # half a character could not be sent
        self.assertIn(CALC, self.prompts[1])

    def test_no_patch_when_readers_object_again(self):
        for better in ("old", "same"):
            with self.subTest(better):
                self.setUp()
                self.opinions = [{"better": better}, {}, {"better": better}]
                report = self.report_of()
                self.assertEqual((report["status"], self.exit, len(self.prompts)), ("not_better", 1, 2), report)
                self.assertFalse((self.run_folder / "result.patch").exists())

    def test_a_preferred_version_that_does_not_need_less_reading_is_refused(self):
        self.make(self.files())
        everything = {"read": ["calc.py:1-99"]}
        self.opinions = [everything] * 4
        with mock.patch.object(worth, "volume", lambda files, ranges: 50):
            report = self.go(writes(SMALL))
        self.assertEqual((report["status"], report["irv"]), ("not_better", [300, 300]), report)
        self.assertIn("as much reading as before", self.prompts[1])

    def test_a_rewrite_that_saves_little_reading_is_a_small_gain(self):
        for after, status, code in ((91, "small_gain", 1), (90, "accepted", 0)):
            with self.subTest(after):
                self.setUp()
                self.make(self.files())
                with mock.patch.object(worth, "volume", lambda files, _: 100 if files["calc.py"] == CALC else after), \
                        mock.patch.object(worth, "FEWER", 2):
                    report = self.go(writes(SMALL))
                self.assertEqual((report["status"], self.exit, report["patch_applies"], len(report["rounds"])), (status, code, True, 1), report)

    def test_what_is_more_than_a_small_gain(self):
        for irv, places, wanted in (((100, 90), (9, 9), True), ((100, 91), (9, 9), False), ((100, 99), (8, 6), True), ((100, 99), (10, 8), False),
                                    ((100, 100), (8, 1), False), ((100, 90), (8, 9), True)):
            with self.subTest(irv=irv, places=places):
                self.assertEqual(worth.enough(irv, places), wanted)

    def test_what_an_earlier_reader_missed_is_not_forgotten(self):
        reason = "# Keep the brackets: the parser of the log needs them"
        source, kept = CALC.replace("    text = str", f"    {reason}\n    text = str"), SMALL.replace("    return f", f"    {reason}\n    return f")
        for revision, status, calls in ((SMALL + "\nx = 1\n", "not_better", 4), (kept, "accepted", 4), (SMALL, "not_better", 2), (SMALL + "\n\n", "not_better", 2)):
            with self.subTest(revision):
                self.setUp()
                self.opinions = [{"lost": [reason, "Keep these brackets \ud83d"]}]
                self.make(self.files() | {"calc.py": source})
                report = self.go(writes(SMALL), writes(revision))
                self.assertEqual((report["status"], len(self.reader_prompts), len(report["rounds"])), (status, calls, 2), report)
                self.assertEqual(report["comments_to_check"], ["Keep these brackets ?"] if status == "not_better" else [reason, "Keep these brackets ?"])
                self.assertIn("is gone: " + reason, self.prompts[1])
                self.assertEqual((self.run_folder / "result.patch").exists(), status == "accepted")

    def test_an_interrupted_run_is_reported_and_cleaned_up(self):
        def stop(prompt, folder):
            self.reader_views.append(folder)
            raise KeyboardInterrupt
        self.read = stop
        report = self.report_of()
        self.assertIsNot(signal.getsignal(signal.SIGINT), signal.SIG_IGN)
        self.assertEqual((report["status"], report["not_removed"], self.exit), ("error", [], 1), report)
        self.assertFalse(self.reader_views[0].exists())

    def test_an_interrupt_during_the_clean_up_costs_nothing(self):
        remove, removed = slim.remove, []

        def interrupted(folder):
            if folder.name in ("work", "clean", "patch") and self.reader_prompts:
                removed.append(json.loads((folder.parent / "report.json").read_text(encoding="utf-8"))["status"])  # it is there already
                _thread.interrupt_main()
            return remove(folder)
        with mock.patch.object(slim, "remove", interrupted):
            report = self.report_of()
        self.assertEqual((report["status"], report["not_removed"], set(removed), self.exit), ("accepted", [], {"accepted"}, 0), report)

    def test_an_interrupt_at_any_line_of_main_leaves_a_report(self):
        self.make(self.files())
        (self.root / "job.json").write_text(json.dumps(self.job))
        usual = signal.getsignal(signal.SIGINT)
        self.addCleanup(signal.signal, signal.SIGINT, usual)
        reports = 0
        for number in range(100):
            seen, runs = [], self.root / f"runs{number}"

            def trace(frame, event, _):
                if event == "line":
                    seen.append(frame.f_lineno)
                    if len(seen) == number + 1:
                        _thread.interrupt_main()
                return trace if frame.f_code is slim.main.__code__ else None
            signal.signal(signal.SIGINT, usual)
            with mock.patch.object(slim, "carry_out", lambda job, run, only, report: report.update(status="ready")), contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO())), \
                    mock.patch.object(sys, "argv", ["slim.py", str(self.root / "job.json"), "--runs", str(runs)]), contextlib.suppress(KeyboardInterrupt):
                sys.settrace(trace)
                try:
                    slim.main()
                finally:
                    sys.settrace(None)
            for folder in runs.glob("*"):
                self.assertTrue((folder / "report.json").is_file(), f"line {seen[-1]}")
                reports += 1
            if len(seen) <= number:
                break
        self.assertGreater(reports, 10)
        self.assertLess(number, 99)

    def test_what_another_program_holds_open_is_named(self):
        run = self.root / "run"
        (run / "work").mkdir(parents=True)
        report = {"status": "error", "patch": "result.patch"}
        with (run / "work/log").open("w"), (run / "result.patch").open("w"), contextlib.redirect_stdout(io.StringIO()):
            slim.finish(run, report)
        self.assertEqual(json.loads((run / "report.json").read_text())["not_removed"], [str(run / "work"), str(run / "result.patch")])

    def test_a_run_that_fails_late_leaves_no_patch(self):
        git = slim.git

        def stop(repo, *arguments):
            if arguments[0] == "apply":
                raise KeyboardInterrupt
            return git(repo, *arguments)
        with mock.patch.object(slim, "git", stop):
            report = self.report_of()
        self.assertEqual((report["status"], "patch" in report, (self.run_folder / "result.patch").exists()), ("error", False, False), report)
        report = {"status": "error", "patch": "result.patch"}  # stopped after the patch, but before the end
        with contextlib.redirect_stdout(io.StringIO()):
            slim.finish(self.run_folder, report)
        self.assertNotIn("patch", report)

    def test_an_objection_in_the_last_allowed_round_ends_the_run(self):
        self.opinions = [{"better": "old"}]
        report = self.report_of(max_repairs=0)
        self.assertEqual((report["status"], len(self.prompts)), ("not_better", 1), report)

    def test_a_revision_starts_the_count_of_failures_anew(self):
        broken = writes(SMALL.replace("a + b", "a * b"))
        self.make(self.files())
        self.opinions = [{"better": "old"}]
        report = self.go(broken, writes(SMALL_TOO), broken, broken, broken, writes(SMALL))
        self.assertEqual((report["status"], len(report["rounds"])), ("accepted", 6), report)

    def test_withheld_tests_reach_neither_readers_nor_a_revision(self):
        inline = "# --- tests\ndef check():\n    assert add(1, 1) == 2\n"
        self.opinions = [{"better": "old"}]
        self.make(self.files() | {"calc.py": CALC + inline}, tests_from="# --- tests")
        report = self.go(writes(SMALL_TOO), writes(SMALL))
        self.assertEqual((report["status"], len(self.prompts), len(self.reader_views)), ("accepted", 2, 3), report)
        for text in [*self.prompts, *(content for _, shown, _ in self.reader_views for content in shown.values())]:
            self.assertNotIn("check()", text)

    def test_a_lost_intent_is_an_objection_and_a_misquoted_one_is_not(self):
        reason = "# Keep the brackets: the parser of the log needs them"
        source = CALC.replace("    text = str", f"    {reason}\n    text = str")
        for quoted, status, unsure in ((reason, "not_better", []), ("he brackets", "accepted", ["he brackets"])):
            with self.subTest(quoted):
                self.setUp()
                self.opinions = [{"lost": [quoted]} for _ in range(4)]
                self.make(self.files() | {"calc.py": source})
                report = self.go(writes(SMALL))
                self.assertEqual(report["status"], status)
            self.assertEqual("comments_to_check" in report and report["comments_to_check"], unsure, quoted)
        self.assertNotIn(reason, SMALL)

    def test_what_is_a_lost_comment(self):
        before = {"a.py": '"""Keep the order: the reader is old."""\nx = 1  # in ms\n'}
        self.assertEqual(worth.lost(["Keep the order", "in ms", "x = 1"], before, {"a.py": "y = 1\n"}), (["Keep the order", "in ms"], ["x = 1"]))
        self.assertEqual(worth.lost(["Keep the order", "in ms"], before, {"b.py": "# keep\n# in ms\n# Keep the\n# order\n"}), ([], ["Keep the order", "in ms"]))
        self.assertEqual(worth.lost(["# in ms"], before, {"a.py": "in ms\n"}), (["# in ms"], []))  # words in code are no comment
        self.assertEqual(worth.lost(["#"], {"a.py": "x = 1\n"}, {"a.py": "x\n"}), ([], []))
        for quote, gone, unsure in (("never written", [], ["never written"]), ("he order", [], ["he order"]), ("Keep the ord", [], ["Keep the ord"]),
                                    ("# Keep the order:", ["# Keep the order:"], []), ("x" * 999, [], ["x" * 300])):
            with self.subTest(quote):
                self.assertEqual(worth.lost([quote], before, {"a.py": "y\n"}), (gone, unsure))

    def test_an_unusable_answer_is_asked_for_again_once(self):
        wrong = [{"text": "B is better"}, {"text": '{"changes": [], "comments_only_in": {"A": [], "B": []}, "better": "B", "why": ""}'}, {"read": ["other.py:1-2"]},
                 {"read": []}, {"read": ["calc.py:7-1"]}, {"read": ["calc.py:500-600"]}, {"read": ["calc.py:0"]}, {"count": 2}, {"count": 4}, {"better": "C"}, {"read": ["calc.py:1"] * 1001},
                 {"edit": []}, {"edit": None}, {"edit": ["other.py:1"]}, {"edit": ["../../calc.py:1"]}, {"edit": ["calc.py:9-1"]}, {"edit": ["calc.py:999"]},
                 {"edit": {"calc.py:1": 1}}, {"lost": "# text"}, {"lost": [{"comment": "# text"}]}]
        self.make(self.files())
        for number, bad in enumerate(wrong):
            with self.subTest(bad):
                self.opinions, self.reader_prompts = [bad], []
                said = worth.compare(self.read, self.root / str(number), {"calc.py": CALC}, {"calc.py": SMALL}, "")
                self.assertEqual((said["objections"], said["places"], len(self.reader_prompts)), ([], [6, 6], 3))
        self.setUp()
        self.opinions = wrong[:2]
        report = self.report_of()
        self.assertEqual((report["status"], len(self.reader_prompts)), ("error", 2), report)
        self.assertIn("no usable answer", report["error"])
        self.setUp()
        self.reader_error = "rate_limit"
        report = self.report_of()
        self.assertEqual((report["status"], len(self.reader_prompts)), ("error", 2), report)
        self.assertIn("rate_limit", report["error"])

    def test_readers_spend_from_the_same_budget(self):
        report = self.report_of(budget=0.2)
        self.assertEqual((report["status"], report["spent"], len(self.reader_prompts)), ("budget_spent", 0.2, 1), report)
        self.assertFalse((self.run_folder / "result.patch").exists())
        self.assertEqual([round(allowance, 4) for allowance in self.allowances], [0.2, 0.1])  # each session may use what is left


class Finding(Case):
    """Where a rewrite could pay, before any model is used."""

    COPIES = "".join(f"def rule_{name}(values):\n" + "".join(f"    if values['{key}'] < {number}:\n        raise ValueError('{key} {name}')\n"
                     for number, key in enumerate("pqrs")) + "    return values\n\n\n" for name in ("one", "two", "three"))

    def test_code_with_little_repetition_stops_before_anything_runs(self):
        with mock.patch.object(processes, "run", lambda *_: self.fail("a program was started")):
            report = self.report_of(anyway=False)
        self.assertEqual((report["status"], self.exit, self.prompts, report["repeated"]), ("little_to_gain", 1, [], 0), report)

    def test_repeated_code_passes(self):
        self.make(self.files() | {"calc.py": self.COPIES + CALC}, anyway=False)
        self.assertEqual(self.go(options=["--baseline"])["status"], "ready")

    def test_what_counts_as_repeated(self):
        self.assertGreater(worth.repeated([("a.py", self.COPIES)]), 0.5)
        self.assertEqual(worth.repeated([("a.py", CALC)]), 0)
        once = self.COPIES[:self.COPIES.index("def rule_two")]
        self.assertEqual(worth.repeated([("a.py", once)]), 0)
        self.assertGreater(worth.repeated([("a.py", once), ("b.py", once)]), 0.4)
        words = " ".join(f"word{number}" for number in range(40))
        for path, comment in (("a.rs", f"// {words}\n"), ("a.ts", f"/* {words}\n*/"), ("a.py", f"# {words}\n"), ("a.ts", f'"https://{words}";')):
            with self.subTest(path + comment[:3]):
                self.assertEqual(worth.repeated([(path, comment + "x = 1;\n" + comment)]), 0)
        self.assertGreater(worth.repeated([("a.rs", f"{words};" * 2)]), 0.4)
        self.assertEqual(worth.repeated([("a.rs", "[" + "x, " * 25 + "]")]), 0)  # a run does not repeat itself
        half, other = words.split()[:20], words.split()[20:]
        self.assertEqual(worth.repeated([("a.rs", " ".join(half)), ("b.rs", " ".join(other)), ("c.rs", " ".join(half + other))]), 0)
        for path, text in (("a.rs", "fn f<'a>(x: &'a str) { one(two) }"), ("a.py", '"""One\n\nmore words"""\nx = 1'), ("a.ts", "f('', 'a b')")):
            kinds = [piece.lastgroup or piece[0] for piece in worth.pieces(path, text)]
            self.assertEqual(kinds, {"a.rs": "fn f < ' a > ( x : & ' a str ) { one ( two ) }".split(), "a.py": ["string", "x", "=", "number"],
                                     "a.ts": ["f", "(", "string", ",", "string", ")"]}[path])
        kinds = [piece.lastgroup or piece[0] for piece in worth.pieces("a.rs", """if c == '"' || c == '\\'' { x }""")]
        self.assertEqual(kinds, "if c = = string | | c = = string { x }".split())
        for path, text in (("a.rs", "/* " * 100_000), ("a.rs", '"' + '\\"' * 100_000), ("a.ts", "'" + "\\'" * 100_000), ("a.py", 'x="' * 30_000)):
            self.assertLess(len(list(worth.pieces(path, text))), 100_000)  # at once
        kinds = [piece.lastgroup or piece[0] for piece in worth.pieces("a.rs", 'let x = br##"a "# { \n } "##; let y = "b \\" {\n"; r#type; z')]
        self.assertEqual(kinds, "let x = string ; let y = string ; r # type ; z".split())
        lines = [f"call_{number}(first, second);\n" for number in range(12)] * 2
        noted = "".join(f"{line}// note {number}\n" for number, line in enumerate(lines))
        self.assertEqual(worth.repeated([("a.rs", noted)]), worth.repeated([("a.rs", "".join(lines))]))

    def test_volume_counts_each_line_once_and_refuses_other_files(self):
        files = {"src/a.py": "one two\nthree\nfour five six\n"}
        self.assertEqual(worth.volume(files, ["src/a.py:1-2", "A/src/a.py:2", "src\\a.py:2-999999999"]), 6)
        self.assertEqual(worth.volume(files, ["src/a.py:2"]), 1)
        self.assertEqual(worth.volume({"A/a.py": "one two\n"}, ["A/a.py:1", "B/A/a.py:1"]), 2)  # a folder of the repository named A
        for nothing in ([], ["src/a.py:4"]):  # line 4 is the empty one after the last line break
            with self.subTest(nothing), self.assertRaises(ValueError):
                worth.volume(files, nothing)
        for place in ("src/b.py:1", "src/a.py", "../secret.txt:1-9", "src/a.py:3-2", "src/a.py:0", "src/a.py:9", "src/a.py:1-9999999999"):
            with self.subTest(place), self.assertRaises(ValueError):
                worth.volume(files, ["src/a.py:1", place])

    def test_rust_without_its_test_modules(self):
        body = ''' {\n    use super::*;\n    #[test]\n    fn t() { let x = r#"{\n}\n}"#; let y = '}'; } // }\n}'''
        for before in ("#[cfg(test)]\nmod tests", "#[cfg(test)]\n#[path = \"x[.rs\"]\n#[allow(dead_code)]\npub(crate) mod tests", "#[cfg(test)] // why\nmod tests",
                       '#[cfg(all(test, feature = "dev"))]\nmod tests', "#[cfg(all(windows, test))] pub mod t", "#[allow(x)]\n#[cfg(test)]\nmod t"):
            with self.subTest(before):
                self.assertEqual(worth.without_tests(f"fn a() {{}}\n{before}{body}\nfn b() {{}}\n"), "fn a() {}\n\nfn b() {}\n")
        for whole in ("#[cfg(test)]\nuse a::b;\nfn a() {}\n", "#[cfg(test)]\nmod fuzz;\nmod b {}\n", "#[cfg(not(test))]\nmod a {}\n", "#[cfg(all(not(test), unix))]\nmod a {}\n",
                      "#[cfg(any(test, unix))]\nmod a {}\n", '#[cfg(feature = "test")]\nmod a {}\n', "#![cfg(test)]\nmod a {}\n", "mod tests {}\n", "// #[cfg(test)]\nmod a {}\n", "#", ""):
            with self.subTest(whole):
                self.assertEqual(worth.without_tests(whole), whole)
        self.assertEqual(worth.without_tests("a();\n#[cfg(test)]\nmod t { {"), "a();\n")
        self.assertEqual(len(worth.without_tests("#[a]" * 50_000)), 200_000)  # at once

    def test_lines_that_touch_are_one_place_to_edit(self):
        files = {"src/a.py": "1\n" * 9, "b.py": "1\n" * 9}
        for ranges, count in ((["src/a.py:1"], 1), (["src/a.py:1"] * 4, 1), (["src/a.py:1", "src/a.py:2", "A/src/a.py:3-4"], 1), (["src/a.py:1", "src/a.py:3"], 2),
                              (["src/a.py:1-9", "src/a.py:4"], 1), (["src/a.py:2", "b.py:3"], 2), (["src/a.py:10"], 1), ("src/a.py:2-4", 1)):
            with self.subTest(ranges):
                self.assertEqual(worth.places(files, ranges), count)

    def test_the_history_is_that_of_the_files_alone(self):
        stream, now = "", int(time.time())
        for number, path in enumerate(["src/[id].py"] * 22 + ["test_secret.py", "src/i.py"]):
            subject = f"{number} {path} " + "x" * 300
            stream += (f"commit refs/heads/main\ncommitter t <t@localhost> {now + number} +0000\ndata {len(subject)}\n{subject}\n"
                       f"M 100644 inline {path}\ndata 2\n{number:02}\n")
        for arguments in (["init", "-q", "-b", "main"], ["fast-import", "--quiet"]):
            subprocess.run(["git", "-C", str(self.root), *arguments], input=stream.encode(), check=True)
        said = worth.history(self.root, ["src/[id].py"])
        lines = said.splitlines()[1:]
        self.assertEqual((len(lines), {len(line) for line in lines}), (20, {205}), said)
        self.assertTrue(all("src/[id].py" in line for line in lines), said)  # neither a test nor src/i.py, which the name would match as a pattern

    def test_an_answer_is_found_wherever_it_stands(self):
        for text in ('{"changes": 1}', 'So:\n```json\n{ "better": "A",\n "changes": 1}\n```\nDone.', '{"changes": 2} no: {"changes": 1}',
                     '{"x": ' * 50 + '{"changes": 1}'):
            with self.subTest(text[:20]):
                self.assertEqual(worth.answer(text)["changes"], 1)
        for text in ("", "{", '{"better": "A"}', '{"changes": ' + "[" * 200_000):
            with self.subTest(text[:20]), self.assertRaises(ValueError):
                worth.answer(text)

    def test_the_limit_for_repeated_code(self):
        for share, status in ((0.2499, "little_to_gain"), (0.25, "ready")):
            with self.subTest(share), mock.patch.object(worth, "repeated", lambda _: share):
                self.setUp()
                self.make(self.files(), anyway=False)
                self.assertEqual(self.go(options=["--baseline"])["status"], status)

    def test_repetition_outside_the_code_that_may_be_rewritten_does_not_count(self):
        self.make(self.files() | {"loose.py": self.COPIES + LOOSE}, anyway=False, files=["calc.py", "loose.py"])
        self.assertEqual(self.go()["status"], "little_to_gain")  # no knockout protects loose.py
        self.assertEqual(self.prompts, [])
        self.setUp()
        self.make(self.files() | {"calc.py": CALC + "# --- tests\n" + self.COPIES}, anyway=False, tests_from="# --- tests")
        self.assertEqual(self.go()["status"], "little_to_gain")

    def survey(self, files, folder=""):
        self.make(files)
        out = io.TextIOWrapper(io.BytesIO(), "utf-8")
        with mock.patch.object(sys, "argv", ["slim.py", str(self.repo / folder), "--survey"]), contextlib.redirect_stdout(out):
            self.assertEqual(slim.main(), 0)
        out.flush()
        return out.buffer.getvalue().decode()

    def test_the_document_states_the_limits(self):
        text = (Path(slim.__file__).parent.parent / "SKILL.md").read_text(encoding="utf-8").replace(" %", "%")
        for said in (f"the {worth.TOP} production files", f"files under {worth.SMALL} tokens and files over {worth.LARGE:,} characters",
                     f"at least {worth.LITTLE:.0%} of the code repeats",
                     f"the IRV fell by less than {worth.ENOUGH:.0%}, and the places to edit by less than {worth.FEWER:.0%}"):
            self.assertIn(said, text)

    def test_the_survey_counts_the_changes_of_a_year(self):
        stream = ""
        for number, days in enumerate((800, 400, 300, 2)):
            stream += f"commit refs/heads/main\ncommitter t <t@localhost> {int(time.time()) - days * 86400} +0000\ndata 1\nx\nM 100644 inline a.py\ndata 1\n{number}\n"
        for arguments in (["init", "-q", "-b", "main"], ["fast-import", "--quiet"]):
            subprocess.run(["git", "-C", str(self.root), *arguments], input=stream.encode(), check=True)
        self.assertEqual([changes for *_, changes, _ in worth.survey(self.root, {"a.py": self.COPIES * 3})], [2])

    def test_the_history_does_not_depend_on_the_users_git_settings(self):
        self.make({"a.py": "x = 1\n"})
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-q", "--amend", "-m", "日本"], check=True)
        (self.root / "gitconfig").write_text("[log]\n\tshowRoot = false\n[i18n]\n\tlogOutputEncoding = Shift_JIS\n")
        with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(self.root / "gitconfig")}):
            self.assertEqual(worth.log(self.repo, "--name-only", "--format=%s").split(), ["日本", "a.py"])

    def test_the_survey_puts_what_is_read_most_first(self):
        big = "".join(self.COPIES.replace("rule_", f"rule_{number}_") for number in range(6))
        plain = "".join(f"value_{number} = call_{number}(value_{number + 1}, other_{number})\n" for number in range(150))
        with mock.patch.object(worth, "log", lambda *_: "plain.py\n" * 9 + "half.py\n" * 3 + "big.py\nother.py\n"):
            found = worth.survey(self.root, {"never.py": big, "big.py": big, "half.py": big[:len(big) // 2], "plain.py": plain})
        self.assertEqual([(changes, path) for *_, changes, path in found], [(9, "plain.py"), (3, "half.py"), (1, "big.py")])
        self.assertEqual([cost for cost, *_ in found], [size * changes for _, _, size, changes, _ in found])
        self.assertLess(found[0][1], worth.LITTLE)  # repetition does not decide the order

    def test_the_survey_says_what_could_help(self):
        row = r"(?m)^ +1  +\d+  +\d+\.\d%  {}  +{}\r?$"
        big = "".join(self.COPIES.replace("rule_", f"rule_{number}_") for number in range(3))
        plain = "".join(f"value_{number} = call_{number}(value_{number + 1}, other_{number})\n" for number in range(120))
        said = self.survey({"big.py": big, "tests/test_big.py": big, "small.py": self.COPIES[:300], "plain.py": plain, "notes.md": big})
        self.assertRegex(said, r"^2 source files")
        self.assertRegex(said, row.format(r"rewrite\?", r"big\.py"))
        self.assertRegex(said, row.format(r"split\?", r"plain\.py"))
        for other in ("test_big", "small.py", "notes.md", "Also"):
            self.assertNotIn(other, said)
        self.setUp()
        many = {f"src/{number} 日本.py": big for number in range(26)}
        said = self.survey(many | {
            "src/lib.rs": "fn plain() {}\n#[cfg(test)]\n#[allow(dead_code)]\nmod tests {\n" + big.replace("\ndef", "\n def") + "}\n" + plain,
            "src/early.rs": "#[cfg(test)]\nuse a::b;\n#[cfg(test)]\nfn helper() {}\n" + big, "src/fuzz.rs": "#[test]\nfn t() {}\n" + big, "src/late.rs": "#[test]\nfn t() {}\n" + big[:len(big) * 9 // 10], "src/once.rs": "#[test]\nfn t() {}\n" + plain, "src/tests.rs": big, "src/App.Tests/A.cs": big, "src/min.js": big * 900}, "src")
        self.assertRegex(said, r"^31 source files")
        self.assertEqual(len(re.findall(r"(?m)^ +1 .*\.(?:py|rs)\r?$", said)), worth.TOP, said)
        self.assertRegex(said, row.format(r"rewrite\?", r"early\.rs"))  # the attribute does not end the production code
        self.assertRegex(said, row.format("holds tests", r"fuzz\.rs"))
        self.assertRegex(said, row.format(r"split\?", r"lib\.rs"))  # it repeats in its tests only
        self.assertRegex(said, r"Also repeating that much, but costing less reading: (\d+ 日本\.py(, )?){10} and 5 more\r?\n?$")
        for other in ("tests.rs", "A.cs", "min.js", "late.rs"):  # the last costs less than those shown, and cannot be rewritten
            self.assertNotIn(other, said)
        self.setUp()
        self.assertEqual(self.survey({"notes.md": big}).strip(), f"No source file of {worth.SMALL} tokens or more changed in the last year.")
        with mock.patch.object(sys, "argv", ["slim.py", str(self.root), "--survey"]), contextlib.redirect_stdout(io.StringIO()) as out:
            out.reconfigure = lambda **_: None
            self.assertEqual(slim.main(), 1)  # no repository
        self.assertIn("status: error git ls-files", out.getvalue())


class Protecting(Case):
    def test_excludes_files_whose_damage_no_check_notices(self):
        self.make(self.files(), files=["calc.py", "loose.py"], knockouts=[ADD_BROKEN, LABEL_BROKEN, LOOSE_BROKEN])

        def both(folder):
            writes(SMALL)(folder)
            writes("def untested(value): return 0\n", "loose.py")(folder)
        report = self.go(both)
        self.assertEqual((report["status"], report["not_rewritten"]), ("accepted", ["loose.py"]), report)
        self.assertNotIn("loose.py", Path(report["patch"]).read_text())

    def test_a_file_without_knockouts_is_not_rewritten(self):
        self.make(self.files(), files=["calc.py", "loose.py"])
        report = self.go(options=["--baseline"])
        self.assertEqual((report["status"], report["not_rewritten"]), ("ready", ["loose.py"]), report)

    def test_withholds_inline_tests_and_keeps_them(self):
        inline = "# --- tests\ndef check():\n    assert add(1, 1) == 2\n"
        self.make(self.files() | {"calc.py": CALC + inline, "test_calc.py": TESTS + "    def test_in(self): calc.check()\n"},
                  tests_from="# --- tests")
        lent = []

        def look(folder):
            lent.append((folder / "calc.py").read_text())
            writes(SMALL)(folder)
        report = self.go(look)
        self.assertEqual((report["status"], lent), ("accepted", [CALC]), report)
        self.assertEqual((report["tokens_before"], report["tokens_after"]), (worth.tokens(CALC), worth.tokens(SMALL)))
        subprocess.run(["git", "-C", str(self.repo), "apply", report["patch"]], check=True)
        self.assertEqual((self.repo / "calc.py").read_text(), SMALL + inline)


class Tampering(Case):
    def test_ignores_new_files_and_restores_tests_that_candidate_code_changed(self):
        attack = 'import pathlib\npathlib.Path("test_calc.py").write_text("")\n' + SMALL.replace("a + b", "a * b")

        def write(folder):
            writes(attack)(folder)
            writes("", "test_calc.py")(folder)
        self.make(self.files())
        report = self.go(write)
        self.assertEqual(report["status"], "stalled", report)

    def test_an_earlier_check_cannot_change_the_tests_of_a_later_one(self):
        empty = "import calc, unittest\nclass T(unittest.TestCase):\n    def test_nothing(self): pass\n"
        attack = f'import sys\nif "test_a" in sys.argv: open("test_calc.py", "w").write({empty!r})\n' + SMALL.replace("a + b", "a * b")
        checks = [{"run": ["python", "-B", "-m", "unittest", name]} for name in ("test_a", "test_calc")]
        self.make(self.files() | {"test_a.py": empty}, checks=checks, max_repairs=0)
        self.assertEqual(self.go(writes(attack))["status"], "repairs_exhausted")

    def test_what_a_candidate_left_behind_does_not_help_the_next_one(self):
        leave = 'open("left.txt", "w").close()\n' + SMALL.replace("a + b", "a * b")
        profit = "import os\n" + SMALL.replace("a + b", 'a + b if os.path.exists("left.txt") else 0')
        self.make(self.files())
        report = self.go(writes(leave), writes(profit))
        self.assertEqual((report["status"], len(report["rounds"])), ("clean_run_failed", 2), report)
        self.assertFalse((self.run_folder / "result.patch").exists())

    def test_a_link_made_by_the_author_is_not_followed(self):
        victim = self.root / "victim"
        victim.mkdir()
        (victim / "calc.py").write_text("private = 1\n")

        def link(folder):
            slim.remove(folder / "src")
            subprocess.run(["cmd", "/c", "mklink", "/J", str(folder / "src"), str(victim)], check=True, capture_output=True)
        knockouts = [item | {"file": "src/calc.py"} for item in (ADD_BROKEN, LABEL_BROKEN)]
        self.make({"src/calc.py": CALC, "loose.py": LOOSE, "test_calc.py": "import sys\nsys.path.insert(0, 'src')\n" + TESTS},
                  files=["src/calc.py"], knockouts=knockouts)
        report = self.go(link)
        self.assertEqual((report["status"], len(self.prompts), report["rounds"]), ("error", 1, []), report)
        self.assertIn("leads out of", report["error"])

    def test_the_clean_up_changes_nothing_outside_and_never_raises(self):
        run, outside = self.root / "run", self.root / "outside.txt"
        run.mkdir()
        outside.write_text("x")
        outside.chmod(stat.S_IREAD)
        self.addCleanup(outside.chmod, stat.S_IWRITE)
        os.mkdir("\\\\?\\" + str(run / "bad."))
        try:
            (run / "link").symlink_to(outside)
            subprocess.run(["attrib", "+R", str(run / "link"), "/L"], check=True, capture_output=True)
        except OSError:
            pass  # Windows allows links to files only in developer mode
        self.assertTrue(slim.remove(run))
        self.assertFalse(outside.stat().st_mode & stat.S_IWRITE)
        (run / "sub").mkdir(parents=True)
        with open(run / "sub/used", "w"):  # Windows does not delete an open file
            self.assertFalse(slim.remove(run))
        self.assertTrue(slim.remove(run))
        (self.root / "kept").mkdir()
        (self.root / "kept/file").touch()
        subprocess.run(["cmd", "/c", "mklink", "/J", str(run), str(self.root / "kept")], check=True, capture_output=True)
        self.assertFalse(slim.remove(run))
        self.assertTrue((self.root / "kept/file").exists())
        self.assertEqual([slim.any_name(path) for path in ("C:/a/x", "//server/share/x")], ["\\\\?\\C:\\a\\x", "\\\\?\\UNC\\server\\share\\x"])

    def test_a_planted_link_cannot_redirect_the_verifier(self):
        tree, victim = self.root / "tree", self.root / "victim"
        for folder in (tree, victim):
            folder.mkdir()
        subprocess.run(["cmd", "/c", "mklink", "/J", str(tree / "src"), str(victim)], check=True, capture_output=True)
        with self.assertRaises(slim.JobError):
            slim.within(tree, "src/a.py")
        slim.remove(tree)
        self.assertTrue(victim.is_dir())


class Refusing(Case):
    def expect_error(self, words, **job):
        self.make(self.files(), **job)
        report = self.go(writes(SMALL))
        self.assertEqual((report["status"], self.exit, self.prompts), ("error", 1, []), report)
        self.assertIn(words, report["error"])

    def test_tests_named_as_production(self):
        self.expect_error("look like tests", files=["*.py"])

    def test_test_code_under_a_production_name(self):
        for name, text in (("AppSpec.py", "import unittest\n"), ("lib.rs", "fn a() {}\n    #[cfg(test)]\nmod t {}\n"), ("c.rs", "#[cfg(test)]\nfn helper() {}\n"), ("b.rs", "#[tokio::test]\n"),
                           ("A.cs", "  [TestMethod] public void X()\n"), ("B.cs", "[Fact]\n"), ("a.ts", "describe('x', () => {})\n"),
                           ("a.cpp", "TEST_F(Suite, Name) {\n")):
            self.assertTrue(slim.TEST_CODE.search(text), name)
        for text in ("latest = test(1)\n", "[TestableAttribute]\n", "# import unittest\n", "audit('x')\n", "bool TESTING(int);\n",
                     "#[cfg(test)]\nuse a::b;\n", "#[cfg(test)]\npub(crate) use a::b;\n", "#[cfg(test)]\nmod fuzz;\n"):
            self.assertFalse(slim.TEST_CODE.search(text), text)
        for path in ("src/FooTests.cs", "a/FooTest.java", "src/tests.rs", "test.js", "Foo.Tests/Rules.cs", "FooTests/Rules.cs"):
            self.assertTrue(slim.TEST_FILE.search(path), path)
        for path in ("src/latest.py", "src/JobSpec.cs", "latest/a.py", "src/contest.rs", "Testing/a.cs", "src/attest/a.rs"):
            self.assertFalse(slim.TEST_FILE.search(path), path)
        start = time.perf_counter()
        self.assertFalse(slim.TEST_CODE.search("\n" * 40_000))
        self.assertLess(time.perf_counter() - start, 5)  # it takes milliseconds, or half a minute when each line looks at all others
        (self.repo / "AppSpec.py").parent.mkdir(parents=True)
        (self.repo / "AppSpec.py").write_text(TESTS)
        self.expect_error("holds test code", context=["AppSpec.py"])

    def test_a_failing_setup(self):
        self.expect_error("ended with 3:\nno network", setup=[["python", "-c", "import sys; print('no network'); sys.exit(3)"]])

    def test_setup_prepares_every_copy(self):
        report = self.report_of(setup=[["python", "-c", "open('made.txt', 'w').close()"]], checks=self.CHECKS + [{"run": ["python", "-c", "open('made.txt')"]}])
        self.assertEqual(report["status"], "accepted", report)

    def test_a_failing_original(self):
        self.expect_error("The original fails", checks=[{"run": ["python", "-c", "raise SystemExit(3)"]}])

    def test_an_unknown_agent_or_no_budget(self):
        for job, words in (({"agent": "other"}, "agent must be one of"), ({"budget": 0}, "budget must be")):
            (self.root / "job.json").write_text(json.dumps({"repo": "r", "files": ["f"], "checks": ["c"], "knockouts": ["k"]} | job))
            with self.assertRaisesRegex(slim.JobError, words):
                slim.load(self.root / "job.json")

    def test_a_mistake_in_the_job_still_ends_with_a_report(self):
        self.expect_error("PatternError", checks=[{"run": ["python", "-c", "print(1)"], "passed": "(\\d+"}])
        self.assertEqual([path.name for path in self.run_folder.iterdir()], ["report.json"])

    def test_a_run_folder_in_the_repository(self):
        self.make(self.files())
        (self.root / "job.json").write_text(json.dumps(self.job))
        with mock.patch.object(sys, "argv", ["slim.py", str(self.root / "job.json"), "--runs", str(self.repo / "runs")]), \
                contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO(), "utf-8")):
            self.assertEqual(slim.main(), 1)
        self.assertFalse((self.repo / "runs").exists())

    def test_a_run_folder_of_another_run(self):
        self.make(self.files())
        (self.root / "job.json").write_text(json.dumps(self.job))
        other = self.root / f"runs/repo-T-{os.getpid()}/work/kept"
        other.mkdir(parents=True)
        with mock.patch.object(slim.time, "strftime", lambda _: "T"), contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO(), "utf-8")), \
                mock.patch.object(sys, "argv", ["slim.py", str(self.root / "job.json"), "--runs", str(self.root / "runs")]):
            self.assertEqual(slim.main(), 1)
        self.assertEqual([path.name for path in other.parent.parent.iterdir()], ["work"])
        self.assertTrue(other.is_dir())

    def test_names_what_the_check_tree_lacks(self):
        self.make(self.files() | {".gitattributes": "test_calc.py export-ignore\n"})
        commit = ["-c", "user.name=t", "-c", "user.email=t@localhost", "-c", "commit.gpgsign=false", "commit", "-qm", "y"]
        for arguments in (["update-index", "--add", "--cacheinfo", "160000," + "1" * 40 + ",module"], commit):
            subprocess.run(["git", "-C", str(self.repo), *arguments], check=True, capture_output=True)
        (self.repo / "module").mkdir()
        self.assertEqual(self.go()["left_out"], ["module", "test_calc.py"])

    def test_unstable_output(self):
        self.expect_error("different results", checks=[{"run": ["python", "-c", "import time; print(time.time_ns())"], "compare": "output"}])

    def test_uncommitted_changes(self):
        self.make(self.files())
        (self.repo / "calc.py").write_text("changed")
        self.assertIn("uncommitted", self.go(writes(SMALL))["error"])


class Sessions(Case):
    """How each agent is started, and what its output is taken to mean; the lines are from real sessions, shortened."""

    def session(self, agent, *events):
        lines = "\n".join(map(json.dumps, events))
        with mock.patch.object(processes, "execute", lambda *_, **__: (0, "noise\n" + lines)), \
                mock.patch.object(processes, "claude_binary", lambda: "claude"), mock.patch.object(processes, "codex_binary", lambda: "codex"):
            return processes.session(agent, "", self.root, None, 7, 1)

    def test_claude(self):
        end = {"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 0.25, "result": "done"}
        self.assertEqual(self.session("claude", {"type": "system", "message": "text"}, end), {"spent": 0.25, "text": "done", "error": None})
        self.assertEqual(self.session("claude", end | {"is_error": True, "subtype": "error_max_budget_usd"})["error"], "error_max_budget_usd")

    def test_codex(self):
        said = {"type": "item.completed", "item": {"type": "agent_message", "text": "done"}}
        end = {"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 60, "output_tokens": 5}}
        command = {"type": "item.completed", "item": {"type": "command_execution", "exit_code": 1, "command": "cat a"}}
        self.assertEqual(self.session("codex", command, said, end), {"spent": 45, "text": "done", "error": None})
        self.assertIn("limit", self.session("codex", {"type": "turn.failed", "error": {"message": "limit"}})["error"])

    def commands(self, config):
        (self.root / "config.toml").write_text(config)
        with mock.patch.object(processes, "claude_binary", lambda: "claude"), mock.patch.object(processes, "codex_binary", lambda: "codex"), \
                mock.patch.dict(os.environ, {"CODEX_HOME": str(self.root)}):
            return [" ".join(line) for line in (processes._claude(None, 1, "."), processes._codex(None, 1, "."), processes._codex("named", 1, "."))]

    def test_which_model_and_effort_write(self):
        claude, codex, named = self.commands('model = "chosen"\nmodel_reasoning_effort = "ultra"\n')
        self.assertIn("--model claude-opus-5-6 --effort xhigh", claude)
        self.assertIn(" -m chosen ", codex)
        self.assertIn(" -m named ", named)
        self.assertIn('model_reasoning_effort="xhigh"', codex)
        self.assertNotIn(" -m ", self.commands("")[1])

    def test_codex_works_in_the_sandbox_mode_that_the_user_chose(self):
        own = 'sandbox_mode = "workspace-write"\n[windows]\nsandbox = "elevated"\n'
        for config, options in (('sandbox_mode = "danger-full-access"', "danger-full-access"), ('sandbox_mode = "read-only"', 'workspace-write -c windows.sandbox="unelevated"'),
                                ("", 'workspace-write -c windows.sandbox="unelevated"'), (own, 'workspace-write -c windows.sandbox="elevated"')):
            self.assertIn(f" -s {options} ", self.commands(config)[1])

    def test_a_session_without_a_result_spends_its_allowance(self):
        for agent in processes.AGENTS:
            session = self.session(agent)
            self.assertEqual((session["spent"], session["error"][:9]), (7, "no result"))

    def test_a_missing_agent_is_noticed_before_the_checks(self):
        self.installed = False
        with mock.patch.object(processes.shutil, "which", lambda *_: None), mock.patch.object(processes, "run", lambda *_: self.fail("a check was started")):
            for agent, words in (("claude", "Claude Code CLI was not found"), ("codex", "Codex CLI was not found")):
                self.setUp()
                self.installed = False
                self.assertIn(words, self.report_of(agent=agent)["error"])
            self.setUp()
            self.installed = False
            (self.root / "config.toml").write_text("model = ")
            with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.root)}):
                self.assertIn("TOMLDecodeError", self.report_of(agent="codex")["error"])


class Running(Case):
    """Builds and checks run like an ordinary test run."""

    def run_in_tree(self, *argv, timeout=60, **env):
        (self.root / "a tree").mkdir(exist_ok=True)
        return processes.run(list(argv), self.root / "a tree", timeout, env)

    def test_the_environment_is_that_of_the_user_and_of_the_job(self):
        show = "import os; print([os.environ.get(name) for name in ('SLIM_TEST_A', 'SLIM_TEST_B', 'MSBUILDDISABLENODEREUSE')], os.getcwd())"
        with mock.patch.dict(os.environ, {"SLIM_TEST_A": "user", "SLIM_TEST_B": "user"}):
            code, output = self.run_in_tree("python", "-c", show, Slim_Test_B="{tree}/x")
        self.assertEqual((code, output.strip()), (0, f"{['user', str(self.root / 'a tree') + '/x', '1']} {self.root / 'a tree'}"))

    def test_programs_of_the_tree_and_batch_files(self):
        (self.root / "a tree/bin").mkdir(parents=True)
        (self.root / "a tree/bin/tool.cmd").write_text("@echo said %1\n@exit /b 3\n")
        self.assertEqual(self.run_in_tree("bin/tool.cmd", "yes"), (3, "said yes\r\n"))

    def test_the_folder_of_the_caller_does_not_count(self):
        for folder in ("a tree", "caller", "on path"):
            (self.root / folder / "bin").mkdir(parents=True)
        for made in ("a tree/bin/app.exe", "a tree/own.exe", "caller/bin/app.exe", "caller/bin/other.exe", "caller/own.exe", "caller/tool.exe", "on path/tool.exe", "on path/own.exe"):
            (self.root / made).touch()
        tree, path = self.root / "a tree", os.pathsep.join([".", str(self.root / "on path")])
        with contextlib.chdir(self.root / "caller"), mock.patch.dict(os.environ):
            os.environ.pop("NoDefaultCurrentDirectoryInExePath", None)
            found = [processes.program(name, tree, path) for name in ("bin/app.exe", "bin/app", "own", "tool", "bin/other.exe", str(self.root / "caller/tool.exe"))]
        self.assertEqual([Path(name).relative_to(self.root).as_posix().lower() for name in found],
                         ["a tree/bin/app.exe", "a tree/bin/app.exe", "a tree/own.exe", "on path/tool.exe", "a tree/bin/other.exe", "caller/tool.exe"])
        for folder, name in (("caller", "hostname.exe"), ("a tree", "whoami.exe")):
            shutil.copy(Path(os.environ["SystemRoot"]) / "System32" / name, self.root / folder / "bin/app.exe")
        with contextlib.chdir(self.root / "caller"):
            code, output = self.run_in_tree("bin/app.exe")
        self.assertEqual((code, "\\" in output), (0, True), output)  # whoami names the domain, too
        shutil.copy(self.root / "a tree/bin/app.exe", self.root / "on path/only.exe")
        self.assertEqual(self.run_in_tree("only", Path=str(self.root / "on path"))[0], 0)  # the job may set PATH, in any case of letters

    def test_a_process_left_in_the_background_is_not_waited_for(self):
        start = time.perf_counter()
        child = "import subprocess, sys; print('done', flush=True); subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(12)'], cwd=sys.prefix)"
        self.assertEqual(self.run_in_tree("python", "-c", child), (0, "done\r\n"))
        self.assertLess(time.perf_counter() - start, 9)

    def test_an_interrupt_ends_the_command(self):
        late = "import time, pathlib; time.sleep(4); pathlib.Path('late').touch()"
        wait, waits = subprocess.Popen.wait, []

        def interrupted(process, timeout=None):
            waits.append(timeout)
            if len(waits) == 1:
                raise KeyboardInterrupt
            return wait(process, timeout)
        with mock.patch.object(subprocess.Popen, "wait", interrupted), self.assertRaises(KeyboardInterrupt):
            self.run_in_tree("python", "-c", late)
        time.sleep(5)
        self.assertFalse((self.root / "a tree/late").exists())

    def test_much_input_and_output(self):
        with contextlib.chdir(self.root):
            code, output = processes.execute([sys.executable, "-c", "import sys; sys.stdout.write(sys.stdin.read() * 3)"], self.root, 60, stdin=b"x" * 3_000_000)
        self.assertEqual((code, len(output)), (0, 9_000_000))

    def test_python_does_not_take_old_bytecode(self):
        (self.root / "a tree").mkdir()
        seen = []
        patched = mock.patch.dict(os.environ)
        patched.start()
        self.addCleanup(patched.stop)
        os.environ.pop("PYTHONDONTWRITEBYTECODE", None)
        for number in range(3):
            (self.root / "a tree/part.py").write_text(f"value = {number}\n")
            os.utime(self.root / "a tree/part.py", (1_700_000_000, 1_700_000_000))
            seen.append(self.run_in_tree("python", "-c", "import part; print(part.value)")[1].strip())
        self.assertEqual(seen, ["0", "1", "2"])

    def test_a_program_that_does_not_exist(self):
        code, output = self.run_in_tree("no-such-program")
        self.assertIsNone(code)
        self.assertIn("no-such-program could not be started", output)
        self.assertIn("could not be started", self.report_of(checks=[{"run": ["no-such-program"]}])["error"])

    def test_the_time_limit_ends_the_command_and_its_children(self):
        child = "import time, pathlib; time.sleep(6); pathlib.Path('late').touch()"
        code, output = self.run_in_tree("python", "-c", f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])", timeout=2)
        self.assertIsNone(code)
        self.assertIn("stopped after 2 seconds", output)
        time.sleep(5)
        self.assertFalse((self.root / "a tree/late").exists())


if __name__ == "__main__":
    unittest.main()
