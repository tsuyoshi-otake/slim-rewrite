"""Rewrite selected files of a Git repository so that the next change needs less reading, and accept the result only when the
original's own checks pass and two readers, who do not know which version is new, prefer it.

    python slim.py REPO --survey         which files cost the most reading, and whether a rewrite can help (no model use)
    python slim.py JOB.json --gaps       which damage the checks do not notice (no model use)
    python slim.py JOB.json --baseline   validate the job: original checks, knockouts (no model use)
    python slim.py JOB.json              the same, then the rewrite; writes result.patch when everything passed

The job file is described in ../SKILL.md. The repository is only read. The exit status is 0 for "ready", "accepted", "gaps" and
"no_gaps" and 1 for every other final status, which report.json explains. Only "accepted" and "small_gain" have a patch.
"""
import argparse
import codecs
import contextlib
import difflib
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import time

import processes
import structure
import worth

TEST_FILE = re.compile(r"(^|/)(tests?|specs?|__tests__|e2e)/|(^|/)(test_|tests?\.)|[._-](test|spec)s?\.|(?-i:[a-z0-9.]Tests?[./])", re.I)
TEST_CODE = re.compile(r"""^[ \t]*(?:(?:import|from)\s+(?:unittest|pytest)\b|\#\[(?:\w+::)*test\b|@Test\b
    |\#\[cfg\(test\)\](?!\s*(?:pub(?:\([^)\n]*\))?\s+)?(?:use\b|mod\s+\w+\s*;))
    |\[(?:STA)?(?:Test|TestMethod|TestClass|TestFixture|TestCase|Fact|Theory)\b|TEST(?:_[A-Z]+)?\s*\(
    |(?:describe|it|test)(?:\.\w+)*\(\s*['"`])""", re.M | re.X)
DEFAULTS = {"build": [], "setup": [], "context": [], "accept_gaps": [], "env": {}, "tests_from": None,
            "anyway": False, "agent": "claude", "model": None, "budget": None, "max_repairs": 6, "timeout": 600, "author_timeout": 1800}
REQUIRED = ("repo", "files", "checks", "knockouts")
BUILD_FAILED = 10 ** 6  # a score worse than any number of failing tests
STALL = 3
RULES = """You rewrite production code so that the next change to it needs less reading and fewer edits. Edit these files in place:
{files}
{context}
Obligations, in this order:
1. Keep behavior: public names and signatures, defaults, accepted inputs, outputs, error types and messages, validation,
   logging, side effects and their order, resource release, thread affinity, and resistance to bad input.
2. Then lower the Issue Reading Volume (IRV): the code that somebody must read to understand one change, make it and check it.
   Think of the changes that are likely to come next. {history}
   Where one rule is written several times and all copies would have to change together, state it once. Remove dead code and
   wrappers that add nothing. Use the standard library and the platform.
3. Do not buy shorter code with harder code. A new helper must replace repetition, and its name must tell all that it does. Add no
   helper that returns a function or takes one, unless the language's usual idiom asks for it, no parameter that only one caller
   needs, and nothing that joins things which change for different reasons. Do not dissolve a function or a constant whose name
   explains something. Where the code is already direct, leave it as it is: few changes, or none, are a good result.
Comments: keep every one that states a design idea, a purpose, a reason, a unit or a safety condition, and take it along when its code
moves. Remove those that only repeat what the code says, and code that is commented out. Keep license headers and type annotations.
Keep the file's formatting style. Do not move logic into data files, invent a configuration language, or add a dependency.
Everything for this task is in this folder: read and change nothing outside it.
You see no tests and need not run anything; a separate verifier runs the original's checks. Never write code that detects
tests or special-cases inputs. New files are ignored, and no file may be deleted.{withheld}
This task is complete in itself: skip any general process rules you were given, such as issues, memory files or commits.
Finish with one short paragraph: what you simplified, and any behavior you are unsure about."""


class JobError(RuntimeError):
    """The job cannot be carried out as written."""


class BudgetSpent(RuntimeError):
    """No further model session may start."""


def git(repo, *arguments):
    done = subprocess.run(["git", "-C", str(repo), *arguments], capture_output=True)
    if done.returncode:
        raise JobError(f"git {arguments[0]}: {processes.decode(done.stderr).strip()}")
    return done.stdout


def load(path):
    given = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    missing, unknown = [key for key in REQUIRED if not given.get(key)], given.keys() - DEFAULTS.keys() - set(REQUIRED)
    if missing or unknown:
        raise JobError(f"job file: missing or empty {missing}, unknown {sorted(unknown)}")
    job = DEFAULTS | given
    if job["agent"] not in processes.AGENTS:
        raise JobError(f"job file: agent must be one of {sorted(processes.AGENTS)}")
    *_, job["unit"], usual = processes.AGENTS[job["agent"]]
    job["budget"] = usual if job["budget"] is None else job["budget"]
    if job["budget"] <= 0:
        raise JobError("job file: budget must be more than 0")
    return job


def text_of(raw, path):
    try:
        return raw.decode("utf-8-sig").replace("\r\n", "\n")
    except UnicodeDecodeError:
        raise JobError(f"{path} is not UTF-8; leave it out of the job") from None


def shaped(text, original):
    """The bytes of `text` with the byte order mark and line ends of the original file. Where these are mixed, a line that stays keeps its own."""
    ends = re.findall(rb"\r?\n", original)
    usual = "\r\n" if ends.count(b"\r\n") * 2 > len(ends) else "\n"
    lines = text.split("\n")
    if len(set(ends)) == 2:
        old = original.decode("utf-8-sig").split("\n")
        kept = difflib.SequenceMatcher(None, [line.removesuffix("\r") for line in old], lines).get_matching_blocks()
        own = {block.b + n: ends[block.a + n].decode() for block in kept for n in range(block.size) if block.a + n < len(ends)}
        text = "".join(line + own.get(n, usual) for n, line in enumerate(lines[:-1])) + lines[-1]
    else:
        text = usual.join(lines)
    return (codecs.BOM_UTF8 if original.startswith(codecs.BOM_UTF8) else b"") + text.encode("utf-8")


def within(tree, path):
    """tree/path, refused when a link leads out of the tree: checked code or an author may have made one."""
    target = (tree / path).resolve()
    if not target.is_relative_to(tree):
        raise JobError(f"{path} leads out of {tree}, to {target}")
    return target


def any_name(path):
    """The form of a folder path below which Windows takes every name as it is, for example `bad.`, and any length."""
    path = os.path.abspath(path)
    return "\\\\?\\UNC" + path[1:] if path.startswith("\\\\") else "\\\\?\\" + path


def remove(folder):
    """Delete a folder of this run and return whether it is gone. Checked code chose the names in it: links are deleted, never followed."""
    def again(function, path, _):
        with contextlib.suppress(OSError):
            os.chmod(path, stat.S_IWRITE, follow_symlinks=False)
            function(path)
    if folder.is_symlink() or folder.is_junction():
        return False
    if folder.exists():
        shutil.rmtree(any_name(folder), onexc=again)
    return not folder.exists()


class Original:
    """The frozen commit: every tracked file, held in memory, where no check can reach it."""

    def __init__(self, job):
        self.repo = Path(job["repo"]).resolve()
        if git(self.repo, "status", "--porcelain", "--untracked-files=no").strip():
            raise JobError("The repository has uncommitted changes; commit or stash them first")
        self.commit = git(self.repo, "rev-parse", "HEAD").decode().strip()
        self.archive = git(self.repo, "archive", "--format=tar", self.commit)
        with tarfile.open(fileobj=io.BytesIO(self.archive)) as tar:
            self.files = {member.name: tar.extractfile(member).read() for member in tar if member.isfile()}
            present = {member.name for member in tar if not member.isdir()}
        tracked = git(self.repo, "ls-tree", "-r", "-z", "--name-only", self.commit).decode("utf-8").split("\0")
        self.left_out = [path for path in tracked if path and path not in present]
        self.marker = job["tests_from"]
        self.production = self.matching(job["files"])
        self.context = [path for path in self.matching(job["context"]) if path not in self.production]
        tests = [path for path in self.production + self.context if TEST_FILE.search(path)]
        if tests:
            raise JobError(f"These look like tests, which the author must not see: {tests}")
        self.text = {path: text_of(self.files[path], path) for path in self.production + self.context}
        for path in self.text:
            found = TEST_CODE.search(self.split(path)[0])
            if found:
                raise JobError(f"{path} holds test code ({found[0].strip()}), which the author must not see: leave the file out, "
                               "or set tests_from when its tests are at the end")

    def matching(self, patterns):
        found = []
        for pattern in patterns:
            hits = [path for path in self.files if PurePosixPath(path).full_match(pattern)]
            if not hits:
                raise JobError(f"No tracked file matches {pattern}")
            found += hits
        return sorted(set(found))

    def split(self, path):
        """The part the author gets, and the withheld part: from the first line that starts with `tests_from` to the end."""
        found = self.marker and re.search("^" + re.escape(self.marker), self.text[path], re.M)
        cut = found.start() if found else len(self.text[path])
        return self.text[path][:cut], self.text[path][cut:]

    def damaged(self, knockout):
        """The file with the damage of a knockout, as {path: bytes}."""
        path, find = knockout["file"], knockout["find"]
        if path not in self.production or self.split(path)[0].count(find) != 1 or knockout["replace"] == find:
            raise JobError(f"knockout {knockout['breaks']!r}: `find` must occur exactly once in a file of the job ({path}), and `replace` must differ")
        return {path: shaped(self.text[path].replace(find, knockout["replace"], 1), self.files[path])}


class Verifier:
    """Owns the check trees and the frozen results of the original."""

    def __init__(self, job, original, run):
        self.job, self.original, self.run, self.expected = job, original, run, None

    def prepare(self, name):
        """A tree of the original commit with its dependencies."""
        tree = self.run / name
        tree.mkdir(parents=True)
        with tarfile.open(fileobj=io.BytesIO(self.original.archive)) as tar:
            tar.extractall(tree, filter="data")
        for command in self.job["setup"]:
            code, output = processes.run(command, tree, self.job["timeout"], self.job["env"])
            if code != 0:
                raise JobError(f"setup {command} ended with {code}:\n{output[-1500:]}")
        return tree

    def place(self, tree, changed):
        """Put every tracked file back to the frozen bytes, except the changed ones. Unchanged files keep their time stamp."""
        for path, raw in (self.original.files | changed).items():
            target = within(tree, path)
            if not target.is_file() or target.read_bytes() != raw:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(raw)

    def observe(self, tree, changed):
        """Run build and checks on the original with `changed` files: (build error or None, one observation per check)."""
        self.place(tree, changed)
        for command in self.job["build"]:
            code, output = processes.run(command, tree, self.job["timeout"], self.job["env"])
            if code != 0:
                return f"build {command} ended with {code}:\n{output[-3000:]}", []
        seen = []
        for check in self.job["checks"]:
            self.place(tree, changed)  # the build or an earlier check may have changed a tracked file
            for artifact in check.get("artifacts", []):
                within(tree, artifact).unlink(missing_ok=True)
            code, output = processes.run(check["run"], tree, check.get("timeout", self.job["timeout"]), self.job["env"])
            facts = {"exit": code}
            if "passed" in check:
                facts["passed"] = sum(int(count) for count in re.findall(check["passed"], output))
            if check.get("compare") == "output":
                facts["output"] = output
            for artifact in check.get("artifacts", []):
                made = within(tree, artifact)
                facts[artifact] = hashlib.sha256(made.read_bytes()).hexdigest() if made.is_file() else None
            seen.append((facts, output))
        return None, seen

    def freeze(self, tree):
        """Two runs of the original must pass and agree; what they show is what a candidate has to show."""
        runs = [self.observe(tree, {}) for _ in range(2)]
        for error, seen in runs:
            if error:
                raise JobError("The original does not build. " + error)
            for check, (facts, output) in zip(self.job["checks"], seen):
                if facts["exit"] != 0 or facts.get("passed") == 0 or None in facts.values():
                    raise JobError(f"The original fails {check['run']} ({facts}):\n{output[-1500:]}")
        first, second = ([facts for facts, _ in seen] for _, seen in runs)
        if first != second:
            raise JobError("The original's checks give different results in two runs; compare something stable")
        self.expected = first

    def judge(self, tree, changed):
        """(score, findings): score 0 means that everything the original showed was shown again."""
        return self.compare(*self.observe(tree, changed))

    def compare(self, error, seen):
        if error:
            return BUILD_FAILED, [error]
        score, findings = 0, []
        for check, wanted, (facts, output) in zip(self.job["checks"], self.expected, seen):
            if facts != wanted:
                score += max(1, wanted.get("passed", 0) - facts.get("passed", 0))
                differing = [name for name in wanted if facts[name] != wanted[name]]
                expected = f"\nExpected output:\n{wanted['output'][-1500:]}" if "output" in differing else ""
                findings.append(f"{check['run']} differs from the original in {differing}{expected}\nOutput:\n{output[-3000:]}")
        return score, findings

    def knockouts(self, tree):
        """Which files are protected by checks: each knockout breaks one behavior, still builds, and must be noticed. One that only
        crashes is noticed, too, so it is marked when no test passed or the time ran out."""
        for item in self.job["knockouts"]:
            error, seen = self.observe(tree, self.original.damaged(item))
            if error:
                raise JobError(f"knockout {item['breaks']!r} must still build:\n{error}")
            noticed = self.compare(error, seen)[0] > 0
            nothing_ran = noticed and any(facts["exit"] is None or facts.get("passed") == 0 for facts, _ in seen)
            yield {"file": item["file"], "breaks": item["breaks"], "noticed": noticed} | ({"nothing_passed": True} if nothing_ran else {})


class Sessions:
    """Every model session of a run, authors and readers, within the one budget."""

    def __init__(self, job, report):
        self.job, self.report = job, report

    def ask(self, prompt, folder):
        left = self.job["budget"] - self.report["spent"]
        if left < self.job["budget"] / 100:
            raise BudgetSpent
        session = processes.session(self.job["agent"], prompt, folder, self.job["model"], left, self.job["author_timeout"])
        self.report["spent"] = round(self.report["spent"] + session["spent"], 4)
        return session


def rewrite(job, original, verifier, tree, eligible, run, report):
    """Author, repair and revise until a candidate is accepted: the changed files, or None with the reason in report["status"]."""
    workspace, sessions = run / "author", Sessions(job, report)
    lent = {path: original.split(path) for path in eligible}
    others = [path for path in original.production + original.context if path not in eligible]
    for path in [*eligible, *others]:
        (workspace / path).parent.mkdir(parents=True, exist_ok=True)
        (workspace / path).write_bytes(shaped(original.split(path)[0], original.files[path]))
    expected = worth.history(original.repo, eligible)
    # the readers can see where they are, so the path must not say what this run is for: a shorter version would be the new one
    views = Path(tempfile.mkdtemp(prefix="versions-")).resolve()
    report["views"] = str(views)
    print("the readers will work in", views, flush=True)

    def reader(prompt, folder):
        session = sessions.ask(prompt, folder)
        if session["error"]:
            raise ValueError(f"the session ended with {session['error']}")
        return session["text"]
    task = RULES.format(
        files="\n".join("- " + path for path in eligible), history=expected,
        context="These are for reading only; changes to them are ignored:\n" + "\n".join("- " + path for path in others) if others else "",
        withheld=" The end of some files is withheld: it uses the file's private names, so keep those too." if any(
            tail for _, tail in lent.values()) else "")
    prompt, best, stalled, refused, quotes = task, None, 0, None, []
    for attempt in range(1 + job["max_repairs"]):
        session = sessions.ask(prompt, workspace)
        if session["error"] and attempt == 0 and not session["spent"]:
            raise JobError(f"The author session did not run: {session['error']}")
        changed, heads = {}, {}
        for path, (_, tail) in lent.items():
            source = within(workspace, path)  # an author with a shell may have put a link here
            heads[path] = head = text_of(source.read_bytes(), path) if source.is_file() else ""
            text = head + ("\n" if tail and head and not head.endswith("\n") else "") + tail
            if text != original.text[path]:
                changed[path] = shaped(text, original.files[path])
        score, findings = verifier.judge(tree, changed) if changed else (0, [])
        size = sum(map(worth.tokens, heads.values()))
        facts = {"score": score, "tokens": size, "spent": session["spent"], "author": session["text"][-1500:],
                 "error": session["error"], "findings": findings}
        report["rounds"].append(facts)
        print(f"round {attempt + 1}: {'passed' if not score else 'failed'}, {size} tokens, spent {report['spent']} {job['unit']}", flush=True)
        if not score:
            report["tokens_after"] = size
            if size >= report["tokens_before"]:
                report["status"] = "no_gain"
                return None
            shape = {path: "".join(head.split()) for path, head in heads.items()}
            if shape == refused:  # apart from white space; other readers must not be asked until some say yes
                report["status"] = "not_better"
                return None
            facts["readers"] = readers = worth.compare(reader, views / str(attempt + 1), {path: head for path, (head, _) in lent.items()}, heads, expected, quotes)
            report |= {"irv": readers["irv"], "places": readers["places"], "comments_to_check": readers["unconfirmed"]}
            print(f"  readers: IRV {' -> '.join(map(str, readers['irv']))}, places to edit {' -> '.join(map(str, readers['places']))}, objections: {readers['objections'] or 'none'}", flush=True)
            if not readers["objections"]:
                report["status"] = "accepted" if worth.enough(readers["irv"], readers["places"]) else "small_gain"
                return changed
            if refused or attempt == job["max_repairs"]:
                report["status"] = "not_better"
                return None
            refused, quotes, best = shape, readers["quotes"], None
            prompt = (task + "\n\nThe files hold your previous attempt. It behaves like the original, but somebody who read both, without "
                      "knowing which is new, objects as below. Take back what that is about, to the original code where that was more "
                      "direct, and keep the rest. If little remains that is really better, that is a good result.\n\n"
                      + "\n".join(readers["objections"]) + "\n\nThe original:\n\n"
                      + "\n\n".join(f"--- {path}\n{head}" for path, (head, _) in lent.items()))
            continue
        stalled = 0 if best is None or score < best else stalled + 1
        best = score if best is None else min(best, score)
        if stalled == STALL:
            report["status"] = "stalled"
            return None
        prompt = (task + "\n\nThe files hold your previous attempt. The verifier found the differences below. Repair the cause of each; "
                  "the code may grow where behavior needs it. Do not simplify anything else now.\n\n" + "\n\n".join(findings))
    report["status"] = "repairs_exhausted"
    return None


def on_disk(original, path):
    """The original file with the line ends it has in the user's checkout. Where Git converts them (core.autocrlf), those of the archive
    can differ, and a patch with these would not apply."""
    with contextlib.suppress(OSError, JobError):  # the user may have changed it meanwhile
        raw = (original.repo / path).read_bytes()
        if text_of(raw, path) == original.text[path]:
            return raw
    return original.files[path]


def write_patch(original, changed, run):
    """result.patch, made in a repository of its own; tells whether the user's checkout would take it."""
    folder, inner = run / "patch", git(original.repo, "rev-parse", "--show-prefix").decode("utf-8").removesuffix("\n")
    folder.mkdir()
    git(folder, "init", "-q")
    for key, value in (("core.autocrlf", "false"), ("core.safecrlf", "false"), ("user.name", "slim"), ("user.email", "slim@localhost")):
        git(folder, "config", key, value)
    before = {path: on_disk(original, path) for path in changed}
    after = {path: shaped(text_of(raw, path), before[path]) for path, raw in changed.items()}
    for files in (before, after):
        for path, raw in files.items():
            target = folder / inner / path  # a patch names files from the top of the repository, also when the job is about a folder in it
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
        if files is before:
            git(folder, "add", "-f", "-A")
            git(folder, "commit", "-q", "--no-verify", "--no-gpg-sign", "-m", "original")
    patch = run / "result.patch"
    # independent of the user's own diff settings
    patch.write_bytes(git(folder, "diff", "--binary", "--no-color", "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/"))
    try:
        git(original.repo, "apply", "--check", str(patch))
        return True
    except JobError:
        return False


def little_to_gain(job, original, paths, report):
    """Whether these files repeat too little code to be worth a rewrite; then that is the status."""
    share = worth.repeated((path, original.split(path)[0]) for path in paths)
    report["repeated"] = round(share, 3)
    print(f"{share:.1%} of the code repeats earlier code", flush=True)
    if share >= worth.LITTLE or job["anyway"]:
        return False
    report["status"] = "little_to_gain"
    return True


def carry_out(job, run, until, report):
    original = Original(job)
    report |= {"commit": original.commit, "repo": str(original.repo), "agent": job["agent"], "unit": job["unit"]}
    if original.left_out:
        report["left_out"] = original.left_out
        print(f"not in the check tree, because of export-ignore or as a submodule: {original.left_out}", flush=True)
    if little_to_gain(job, original, original.production, report):  # before anything runs
        return
    for item in job["knockouts"]:
        original.damaged(item)  # raises here, not only after the other knockouts have run
    if until == "patch":
        processes.AGENTS[job["agent"]][0](job["model"], job["budget"], run)  # so that a missing program or a broken setting is not noticed only after the checks
    verifier = Verifier(job, original, run)
    tree = verifier.prepare("work")
    verifier.freeze(tree)
    report["original"] = [{key: value for key, value in facts.items() if key != "output"} for facts in verifier.expected]
    print(f"original frozen at {original.commit[:7]}: {report['original']}", flush=True)
    report["knockouts"] = results = []
    for item in verifier.knockouts(tree):
        results.append(item)
        if not item["noticed"]:
            print(f"no check notices: {item['file']}: {item['breaks']}", flush=True)
        elif "nothing_passed" in item:
            print(f"noticed, but no test passed or the time ran out, so it may only have crashed: {item['file']}: {item['breaks']}", flush=True)
    unnoticed = {item["file"] for item in results if not item["noticed"]} - set(job["accept_gaps"])
    eligible = [path for path in original.production if path in {item["file"] for item in results} and path not in unnoticed]
    report["not_rewritten"] = [path for path in original.production if path not in eligible]
    report["tokens_before"] = sum(worth.tokens(original.split(path)[0]) for path in eligible)
    print(f"{sum(item['noticed'] for item in results)} of {len(results)} knockouts noticed; eligible: {eligible}", flush=True)
    if until == "gaps":
        report["status"] = "no_gaps" if all(item["noticed"] for item in results) else "gaps"
    elif not eligible:
        report["status"] = "nothing_protected"
    elif little_to_gain(job, original, eligible, report):
        return  # what repeats is in files that may not be rewritten
    elif until == "baseline":
        report["status"] = "ready"
    else:
        try:
            changed = rewrite(job, original, verifier, tree, eligible, run, report)
        except BudgetSpent:
            changed, report["status"] = None, "budget_spent"
        if changed:  # candidate code could write in the working tree, so acceptance needs one it never touched
            score, findings = verifier.judge(verifier.prepare("clean"), changed)
            if score:
                report |= {"status": "clean_run_failed", "findings": findings}
            else:
                report |= {"patch_applies": write_patch(original, changed, run), "patch": str(run / "result.patch")}


def survey(repo):
    """Print the production files that cost the most reading, what could lower it, and the parts of the repository that import each other."""
    repo = Path(repo).resolve()
    files, mixed = {}, set()
    for path in git(repo, "ls-files", "-z").decode("utf-8", "replace").split("\0"):  # a name that is not UTF-8 is left out
        if worth.SOURCE.search(path) and not TEST_FILE.search(path) and (repo / path).is_file():
            text = (repo / path).read_bytes().decode("utf-8-sig", "replace").replace("\r\n", "\n")
            text = worth.without_tests(text) if path.endswith(".rs") else text
            files[path] = text
            if any("cfg" not in found[0] for found in TEST_CODE.finditer(text)):  # a helper for tests does not make the file a test
                mixed.add(path)
    found = worth.survey(repo, files)
    if not found:
        print(f"No source file of {worth.SMALL} tokens or more changed in the last year.")
        return 0
    print(f"{len(found)} source files of {worth.SMALL} tokens or more changed in the last year. Most reading (tokens x changes) first:")
    print("changes  tokens  repeated  could help   file (tokens of its longest function)")
    rewrites = [item for item in found if item[1] >= worth.LITTLE and item[4] not in mixed]
    for item in found[:worth.TOP]:
        _, share, size, changes, path = item
        helps = "holds tests" if path in mixed else "rewrite?" if item in rewrites else "split?"
        length, name = structure.longest(path, files[path])
        print(f"{changes:7}  {size:6}  {share:8.1%}  {helps:11}  {path}" + (f" ({name} {length})" if name else ""))
    print(f"rewrite?     repeats at least {worth.LITTLE:.0%} of its code: is it one rule, stated many times?")
    print("split?       repeats little, so a rewrite does not help: does a usual change need only a part of the file?")
    print("holds tests  tests among the code, or a test file: a job refuses it")
    if further := [item[4] for item in found[worth.TOP:] if item in rewrites]:
        more = f" and {len(further) - 10} more" if len(further) > 10 else ""
        print("Also repeating that much, but costing less reading:", ", ".join(further[:10]) + more)
    circles = structure.circles(structure.links(files))
    if circles:
        print("Parts that import each other in a circle (C#: namespaces, Rust: modules, JavaScript and TypeScript: folders): does a piece belong elsewhere?")
    for count, way in circles[:5]:
        steps = " -> ".join(f"{part} ({PurePosixPath(path).name})" for part, path in way)
        print(f"  {count} parts, the shortest circle: {steps} -> {way[0][0]}")
    if len(circles) > 5:
        print(f"  and {len(circles) - 5} more groups")
    return 0


def finish(run, report):
    """Write the report, delete the work folders, and add to the report what could not be deleted."""
    own = [run / name for name in ("work", "clean", "patch")]
    if report["status"] not in ("accepted", "small_gain"):
        report.pop("patch", None)
        own.append(run / "result.patch")
        with contextlib.suppress(OSError):  # when another program holds it, the report names it
            own[-1].unlink()
    if "views" in report:
        own.append(Path(report.pop("views")))
    for clean in (lambda folder: not folder.exists(), remove):  # the report first: whatever ends the clean-up must not cost the result
        report["not_removed"] = [str(folder) for folder in own if not clean(folder)]
        (run / "report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8", errors="backslashreplace")
    if report["not_removed"]:
        print("could not remove:", report["not_removed"])
    if report.get("comments_to_check"):
        print("a reader missed these comments, but that is not certain; look for them:", report["comments_to_check"])
    print("report:", run / "report.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("job", help="the job file, or with --survey the repository")
    only = parser.add_mutually_exclusive_group()
    only.add_argument("--survey", action="store_true", help="only list the files that cost the most reading, and parts that import each other in a circle")
    only.add_argument("--gaps", action="store_true", help="only list the knockouts that no check notices")
    only.add_argument("--baseline", action="store_true", help="stop before the rewrite")
    parser.add_argument("--runs", default=str(Path.home() / "tmp/slim-rewrite"), help="where run folders are made")
    options = parser.parse_args()
    sys.stdout.reconfigure(errors="replace")
    if options.survey:
        try:
            return survey(options.job)
        except JobError as error:
            print("status: error", error)
            return 1
    report = {"status": "error", "spent": 0, "rounds": []}
    run = None
    interrupt = signal.signal(signal.SIGINT, signal.SIG_IGN) or signal.SIG_DFL  # only carry_out can be interrupted: a run folder always gets its report
    try:
        try:
            job = load(options.job) | ({"anyway": True} if options.gaps else {})  # tests can miss damage in any file
            repo = Path(job["repo"]).resolve()
            folder = Path(options.runs).resolve() / f"{repo.name}-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
            if folder.is_relative_to(repo):
                raise JobError("The run folder may not lie in the repository")
            folder.mkdir(parents=True)
            run = folder  # only from here on is it this run's own, to report in and to clean up
            signal.signal(signal.SIGINT, interrupt)
            carry_out(job, run, "gaps" if options.gaps else "baseline" if options.baseline else "patch", report)
        finally:
            signal.signal(signal.SIGINT, signal.SIG_IGN)
    except (Exception, KeyboardInterrupt) as error:  # whatever went wrong, the run ends with a status and a report, and without work folders
        report |= {"status": "error", "error": f"{type(error).__name__}: {error}"}
    try:
        if run:
            finish(run, report)
    finally:
        signal.signal(signal.SIGINT, interrupt)
    print("status:", report["status"], report.get("error", ""))
    return 0 if report["status"] in ("ready", "accepted", "gaps", "no_gaps") else 1


if __name__ == "__main__":
    sys.exit(main())
