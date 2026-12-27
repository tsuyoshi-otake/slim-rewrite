---
name: slim-rewrite
description: List the source files that cost the most reading (IRV), change after change, and rewrite those that state the same rule many times, so that the next change needs less reading, with the same behavior, natively on Windows (Rust, C#/WinForms, C++/MSBuild, Node, Python). A separate author session writes without the tests, the checks run directly on this PC like an ordinary test run, and there is a patch only when the original's own checks pass and two blind readers prefer the result. Also shows long functions, parts that import each other in a circle, and damage that the tests do not notice. Use only when the user explicitly asks for slim-rewrite or to shrink existing code this way ("slim-rewrite", "コードを短く書き直して", "nanolize みたいに"). Not for ordinary refactoring, cleanup of a diff (use simplify) or bug fixes.
argument-hint: <repo> [files]
user-invocable: true
---

# slim-rewrite - less to read for the next change, same checks

**The goal is a lower Issue Reading Volume (IRV): the code that somebody must read to understand one change, make it and check it.** Fewer tokens are not the goal. Two real rewrites, both with all tests passing, show why: one saved 8 % of the tokens and *raised* the IRV by 10 %, because it hid direct checks behind general helpers; one saved 42 % and lowered the IRV by 47 %, because it stated a rule once that had been written seven times. Most files have nothing to gain. **Saying so, before a model is used, is a good result of this skill.**

Principles from NVlabs/nanolize: author and verifier are separate, the original's behavior is frozen first, tests must prove that they notice damage, and repair is bounded. You prepare the job and report. **You are neither the author nor the verifier: never edit the author's folder, and never apply the patch unless the user asks.**

| Part | Enforced by |
|---|---|
| The author gets production files only, and the subjects of the last 20 commits to them | a folder without tests. `claude --restricted` has file tools only and is limited to that folder. `codex exec` has a shell and is only **told** to stay there |
| Shorter but harder code is refused | two readers compare both versions in opposite order, without being told which is new and in a folder whose path does not tell; the script adds up the lines that they must read and the places to edit |
| Changed tests do not count | tracked files are restored before each check; acceptance uses a tree that no earlier candidate touched |
| The script only reads the repository | builds and checks run in copies; no worktree, branch or commit; the output is `result.patch` |

**There is no sandbox.** Builds, checks and the code that a model wrote run with the user's rights, network and environment, as in everyday work with Claude Code or Codex. Use this only on repositories whose tests the user would run anyway.

Requires `git`, Python 3.13 or later, and the CLI of the agent that writes: `claude` or `codex`.

This folder is the only copy of the scripts. The Codex skill `~/.codex/skills/slim-rewrite` points here and sets `"agent": "codex"`.

## Procedure

1. **Survey.** `python <skill>/scripts/slim.py REPO --survey` lists the 15 production files that cost the most reading in a year (tokens times changes), and for each what could help and its longest named function: a change in that function needs all of it. It is shown for Rust, C#, C, C++, JavaScript, TypeScript and Python, a callback under the name of the call it is given to. Only Python is parsed; elsewhere the size is an estimate, no name means that none was recognized, and these can mislead it: templates inside templates, an apostrophe or `/*` in JSX text, `#if` branches that both open a brace, C# methods without braces, script methods with a computed name or named like a keyword, C functions that return a function pointer. It takes seconds and uses no model. It covers Rust, C#, C, C++, JavaScript, TypeScript, Python, Go, Java, Kotlin and Swift, and leaves out tests, files under 600 tokens and files over 2,000,000 characters; a renamed file counts its changes from the renaming.
   - `rewrite?`: at least 25 % of the code repeats, so stating a rule once may help. Read the file first: tables of translations, constants or test data repeat a form, not a rule, and must stay as they are. What counts is several places that would have to change together. **Only these files go on to step 2.** The line `Also repeating that much` names files that repeat as much but cost less reading.
   - `split?`: little repeats, so **a rewrite does not help; do not start one.** See "Looking at a `split?` file" below.
   - `holds tests`: tests among the code, or a test file with an unusual name. A job refuses it.

   Below the files, the survey shows parts that import each other in a circle: namespaces in C#, modules of a crate in Rust, folders in JavaScript and TypeScript. Other languages are not read. It goes by the text: `using` lines in C#, `crate::` paths anywhere in Rust, relative paths after `import`, `from` and `require` in scripts. `super::`, global usings, full names without a `using`, a second namespace in a file, and aliases such as `@/x` are not followed, so **no circle shown does not mean that there is none**. Open the named files before you tell the user about a circle: a type or a constant in the wrong part is a common cause.

   **If the user's file is not `rewrite?`, or nothing is, say so and stop.** For a file that the survey does not cover, `--baseline` prints the share.
2. **Scope.** Pick `rewrite?` files of one responsibility, about 2,000 lines at most for each job. Read them and their tests. The repository must have no uncommitted changes. If you can see a small edit that removes the repetition, tell the user: an ordinary refactoring is cheaper than this procedure, which pays where many copies differ slightly and a mistake would go unnoticed.
3. **Write the job file** under `~/tmp/slim-rewrite/`, never in the repository.
4. **Validate it:** `python <skill>/scripts/slim.py JOB.json --baseline`. Fix the job until the status is `ready`.
5. **Tell the user** which files are eligible, which knockouts went unnoticed, the share of repeated code, and the budget. Continue only if they asked for the whole run or agree now: every session costs money. The least is one author and two readers, all with the same agent and model; repairs and one revision add more. On the real file that was worth it (400 lines) a run cost 1.14 USD, about half of it for the readers.
6. **Run** `python <skill>/scripts/slim.py JOB.json` in the background; it prints a line for each round. A version that passes the checks goes to the readers. Their objections go back to the author once.
7. **Read the patch yourself** against the original. Look for what checks rarely cover: error paths, disposal, threading, logging, public names. Look also for comments: a design idea, a purpose or a reason must still be there; comments that only repeat the code may be gone. The readers list intents that are lost. One that was in a comment of the original, word for word, and is in no comment of the rewrite is an objection. `comments_to_check` in the report holds the other quotes, about which the script cannot be certain: look for each.
8. **Report** the status, the IRV and the places to edit before and after, with the changes that the readers chose, the cost, tokens, files not rewritten, and the gaps below. Say plainly whether you would merge it. For `small_gain`, advise against it unless the user has a reason. Delete the run folder when the user has the patch.

## Looking at a `split?` file

Do this for a file that the user picks, or when they ask whether responsibilities, dependencies or tests are in order. It ends in a proposal: edit nothing, and start no rewrite. The user's own rules or skill for responsibilities and cohesion come first.

1. **Reasons to change.** Read the file, and what each of its last ten or so commits needed from it (a squashed commit holds several changes). Name the reasons to change in the words of the project. Judge by reading: grouping functions that changed together was tried on 40 files and told nothing.
2. **Direction.** Read what the project says about its architecture, and compare it with what the file and its part import. For a circle, name the piece that causes each step and the part it belongs to. If the project says nothing about directions, say so; do not invent a rule.
3. **Tests.** Write a job file with knockouts for the code in question and run `python <skill>/scripts/slim.py JOB.json --gaps`. It runs the checks on the original and on each knockout, uses no model, needs no repeated code, and lists the damage that no check notices. A knockout that only crashes counts as noticed and says nothing about the tests: the output marks those after which `passed` counted 0 or the time ran out. A crash in one of several test files is not marked, nor is any in a check without `passed` or with one that counts the tests that ran, as for `unittest`. For Node and Python, which have no compiler, put a syntax check in `build` (see the recipes). That a test names a function proves nothing: one file of 800 lines without a test looked covered that way.
4. **Propose** at most three moves, the best first: what moves, behind which interface, how many tokens the next change no longer needs, which gaps to close before, and what speaks against it. **"Leave it as it is" is a good answer:** for a file with one responsibility, however long, and for a part that has not changed for months. Moving code is an ordinary refactoring, tests first, and only when the user asks for it.

## Job file

```json
{
  "repo": "C:/path/to/repo",
  "files": ["src/App/Duration*.cs"],
  "context": ["src/App/MainForm.cs"],
  "setup": [["dotnet", "restore", "Tests"]],
  "build": [["dotnet", "build", "Tests", "--no-restore"]],
  "checks": [{"run": ["dotnet", "test", "Tests", "--no-build"], "passed": "Passed:\\s+(\\d+)"}],
  "env": {"DOTNET_CLI_UI_LANGUAGE": "en"},
  "knockouts": [{"file": "src/App/DurationFormatter.cs", "find": "seconds < 0", "replace": "seconds < -9", "breaks": "rejects negative input"}]
}
```

- `setup` runs once in each copy, on the original. `build` and `checks` run for the original, for each knockout and for each version of the author.
- `checks`: exit code 0 is always required. Add `passed` (a regular expression whose first group is the number of passed tests; matches are summed) so that a test that disappears, or a program that ends early with 0, is noticed. `"compare": "output"` freezes the output, stdout and stderr together. `"artifacts": ["shot.png"]` freezes the hash of produced files, for example a rendered window.
- `knockouts`: **the heart of the safety.** Write one for each public function and each important branch: a small edit that still builds and breaks one behavior. `find` must occur exactly once in the file. A file with no knockout, or with one that no check notices, is not rewritten. **A knockout really runs, with the user's rights: never break the guard of code that deletes, overwrites, sends, pays or signs in.** Do not weaken knockouts to make files eligible. Tell the user which test is missing. `accept_gaps: ["path"]` overrides this for a file, only on the user's explicit decision.
- `tests_from`: for tests inside a production file, the text its test section starts with (Rust: `"#[cfg(test)]\nmod tests"`; the attribute alone can also mark a `use` at the top). From that line to the end the author sees nothing, and it stays unchanged.
- Files that look like tests, by name or by content, are refused in `files` and `context`. The check knows the common frameworks only: make sure yourself that no other listed file reveals what is tested.
- Programs in `setup`, `build` and `checks` are looked up in the copy first, then on `PATH`; a path such as `x64/Release/app.exe` always means the copy.
- `env`: variables for setup, build and checks, on top of the user's own; `{tree}` stands for the copy.
- `agent`: who writes and who reads, `claude` (default) or `codex`. `model`: default `claude-opus-5-6`, or for Codex the `model` in the user's `config.toml` (of that file, only this, `sandbox_mode` and `[windows] sandbox` are used). Both work at effort `xhigh`. Do not name a smaller model to save money, not even for a trial, unless the user asks.
- `budget`: for all sessions of the run, authors and readers. USD for Claude (5), enforced during a session. Uncached input plus output tokens for Codex (500000), **only checked between sessions**, because Codex has no limit of its own; `author_timeout` bounds one session.
- `anyway`: `true` runs a job although less than 25 % of its code repeats. Only on the user's explicit wish, or with `--baseline` to learn which damage the tests miss.
- `max_repairs` (6), `timeout` (600 s for each command), `author_timeout` (1800 s).

## Recipes (each run on Windows 11, 2026-12-27)

- **Rust:** check `cargo test`; `passed` `(\\d+) passed`.
- **.NET, also WinForms:** as in the example above. The language variable keeps `passed` independent of the language of Windows.
- **Node:** `setup` `npm ci` when there are dependencies; check `npm test`; for `node --test`, `passed` `pass (\\d+)`. Syntax check for `build`: `node --check src/x.js`, one command for each file with a knockout; for TypeScript, `npx tsc --noEmit`.
- **C++, MSBuild:** name `MSBuild.exe` by its full path in `build`, and run the test program as the check.
- **Python:** check `python -m unittest` or `python -m pytest`; for `unittest`, `passed` `Ran (\\d+) tests?`. Syntax check for `build`: `python -m ast src/x.py`, one command for each file with a knockout. Nothing that writes bytecode, such as `compileall`: Python would take the bytecode of the last knockout for that of the next one.
- Each copy starts without build output, so the first build is a full one.
- A check that needs the `.git` folder, or files that Git does not track, fails on the original too and cannot be used.
- Leave out checks that leave a server or another process running: a later version could be judged by the answers of an earlier one. The output of a program that hands its work to another process and ends is read for 3 more seconds only.
- Leave out checks that change the user's real data: settings, the registry, databases, running services. They would run many times, also with broken code. Windows that a check opens appear on the user's desktop; tell the user that they may flash.

## Final statuses

`gaps` and `no_gaps` (of `--gaps`: whether a knockout went unnoticed; no gap only means that none of these knockouts did), `ready`, `accepted` (patch written; also check `patch_applies`), `small_gain` (patch written, but the IRV fell by less than 10 %, and the places to edit by less than 25 %), `little_to_gain` (too little repeated code, in the files of the job or in those that the checks protect; no rewrite was started), `not_better` (checks passed, but the readers objected to the last version, after one revision unless no round was left, or the revision changed nothing; see `rounds`), `no_gain` (not smaller), `nothing_protected`, `stalled` (3 rounds without improvement), `repairs_exhausted`, `budget_spent`, `clean_run_failed`, `error`. Only `accepted` and `small_gain` have a patch. The report also names `left_out` (tracked files that the checks did not get, because of `export-ignore` or as submodules) and `not_removed` (what to delete by hand, for example because a check left a process in the background); tell the user about both. A run that is killed also leaves the readers' folder, `versions-…` in the system's temporary folder; its path is in the output. Never present another status as a partial success.

## Always tell the user

- Only behavior that a check covers is shown to be kept. Performance, memory use and appearance are not measured unless a check does so.
- A knockout shows that one kind of damage is noticed, not that every kind is.
- Nothing confines the checked code. A mistake in it can change files or settings outside the copy, just as in an ordinary test run. What a failing check prints goes to the author's model, and with it any secret in that output.
- Candidate code runs in the same process as most tests, so code that wants to can recognize or fake a check (shown for this skill: a printed "3 passed", replaced assertions, an untracked file left for a later check). The author is told not to, but nothing prevents it: look for this when you read the patch.
- With Claude as the author, its file tools are limited to its folder. A Codex author works in `danger-full-access` when that is the user's own `sandbox_mode`, and else in `workspace-write`, also when the user chose `read-only`, because it must write. It can read other files, the tests too, and with `danger-full-access` also change them; only its instructions forbid it. Failed output shown for repair can reveal test details to the author, and so can the subject of a commit.
- The order of the survey is an estimate, too: it assumes that a change reads the whole file, and it cannot see files that are read without being changed. Compared with the files that sessions had really read, in four repositories, it named 11, 10, 11 and 7 of the 15 that cost the most; an earlier order by repeated code named none.
- The IRV is an estimate: a model chooses three likely changes from the history of the files and names the lines to read; the script adds them up. It varies from session to session (measured for the same pair, with Claude: -33 % to -51 %), so only the sum of two sessions with opposite order is used. Codex readers see smaller differences (-7 % for that pair, with 37 % fewer places to edit, against -47 % and 44 % with Claude), but the verdict was the same for both real files. A reader is not told which version is new, but may guess it from the code. The limits (25 % repeated, 10 % less to read, 25 % fewer places) were set from two real files and one small tidying-up; treat them as a first guess.
- Token counts are approximate and only comparable within one report.

## Changing this skill

`scripts/processes.py` owns how checks and model sessions are started, `scripts/worth.py` what costs reading and what makes a rewrite worth having (survey, readers, IRV), `scripts/structure.py` what the survey says about functions and circles of imports, `scripts/slim.py` the procedure. Run `python -m unittest discover -s tests`; it uses no model. After a change to an author's flags, make one real run with that agent.
