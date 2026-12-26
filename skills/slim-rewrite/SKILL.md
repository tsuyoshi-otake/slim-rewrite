---
name: slim-rewrite
description: Rewrite selected source files into a smaller implementation with the same behavior, natively on Windows (Rust, C#/WinForms, C++/MSBuild, Node, Python). A separate author session never sees the tests, checks run in a no-network sandbox, and the result is a patch that exists only when the original's own checks pass. Use only when the user explicitly asks to shrink or slim existing code this way ("slim-rewrite", "コードを短く書き直して", "nanolize みたいに"). Not for ordinary refactoring, cleanup of a diff (use simplify) or bug fixes.
argument-hint: <repo> [files]
user-invocable: true
---

# slim-rewrite - smaller code, same checks

Principles from NVlabs/nanolize: author and verifier are separate, the original's behavior is frozen first, tests must prove that they notice damage, and repair is bounded. You prepare the job and report. **You are neither the author nor the verifier: never edit the author's folder, and never apply the patch unless the user asks.**

| Part | Enforced by |
|---|---|
| The author sees production files only | a folder without tests; `claude --restricted` with file tools only, or `codex exec` in the `mxc` sandbox |
| Candidate code cannot reach the user's files, the network or the checkout | Codex `mxc` sandbox, allowlisted environment variables; for the registry see the end |
| Neither boundary is assumed | a self-test tries to cross both; if one is open, nothing runs |
| Changed tests do not count | tracked files are restored before each check; acceptance uses a tree that no earlier candidate touched |
| The repository is only read | no worktree, branch or commit; the output is `result.patch` |

Requires the `codex` CLI with the `mxc` sandbox (measured with 0.179.0; also when Claude is the author), `git`, Python 3.13 or later, and `claude` when it is the author.

This folder is the only copy of the scripts. The Codex skill `~/.codex/skills/slim-rewrite` points here and sets `"agent": "codex"`.

## Procedure

1. **Scope.** Pick production files of one responsibility, about 2,000 lines at most for each job. Read them and their tests. The repository must have no uncommitted changes.
2. **Write the job file** under `~/tmp/slim-rewrite/`, never in the repository.
3. **Validate it:** `python <skill>/scripts/slim.py JOB.json --baseline`. Fix the job until the status is `ready`. The first full run with each agent version also tests the author boundary with one small session.
4. **Tell the user** which files are eligible, which knockouts went unnoticed, and the budget. Continue only if they asked for the whole run or agree now: the author session costs money.
5. **Run** `python <skill>/scripts/slim.py JOB.json` in the background; it prints a line for each round.
6. **Read the patch yourself** against the original. Look for what checks rarely cover: error paths, disposal, threading, logging, public names.
7. **Report** the status, tokens before and after, cost, files not rewritten, and the gaps below. Delete the run folder when the user has the patch.

## Job file

```json
{
  "repo": "C:/path/to/repo",
  "files": ["src/App/Duration*.cs"],
  "context": ["src/App/MainForm.cs"],
  "setup": [["dotnet", "restore", "Tests"]],
  "build": [["dotnet", "build", "Tests", "--no-restore"]],
  "checks": [{"run": ["Tests/bin/Debug/net10.0-windows/Tests.exe"], "passed": "succeeded: (\\d+)"}],
  "knockouts": [{"file": "src/App/DurationFormatter.cs", "find": "seconds < 0", "replace": "seconds < -9", "breaks": "rejects negative input"}]
}
```

- `setup` runs **outside** the sandbox, with network, on the original only. Everything else runs inside.
- `checks`: exit code 0 is always required. Add `passed` (a regular expression whose first group is the number of passed tests; matches are summed) so that a test that disappears, or a program that ends early with 0, is noticed. `"compare": "output"` freezes the output, stdout and stderr together. `"artifacts": ["shot.png"]` freezes the hash of produced files, for example a rendered window.
- `knockouts`: **the heart of the safety.** Write one for each public function and each important branch: a small edit that still builds and breaks one behavior. `find` must occur exactly once in the file. A file with no knockout, or with one that no check notices, is not rewritten. Do not weaken knockouts to make files eligible. Tell the user which test is missing. `accept_gaps: ["path"]` overrides this for a file, only on the user's explicit decision.
- `tests_from`: for tests inside a production file, the text its test section starts with (Rust: `"#[cfg(test)]"`). From that line to the end the author sees nothing, and it stays unchanged.
- Files that look like tests, by name or by content, are refused in `files` and `context`. The check knows the common frameworks only: make sure yourself that no other listed file reveals what is tested.
- `read`: more directories the sandbox may read. Places that hold secrets are refused.
- `env`: variables for setup and checks; `{tree}` and `{tmp}` are filled in.
- `agent`: who writes, `claude` (default) or `codex`. `model`: default `claude-opus-5-6`, or for Codex the `model` in the user's `config.toml` (nothing else in that file is used). Both write at effort `xhigh`. Do not name a smaller model to save money, not even for a trial, unless the user asks.
- `budget`: USD for Claude (5), enforced during a session. Uncached input plus output tokens for Codex (500000), **only checked between sessions**, because Codex has no limit of its own; `author_timeout` bounds one session.
- `max_repairs` (6), `timeout` (600 s for each command), `author_timeout` (1800 s).

## Recipes for the sandbox (each measured on Windows 11, 2026-12-26)

- **Rust, MSVC:** `setup` `cargo fetch`; check `cargo test --offline`; `passed` `(\\d+) passed`.
- **.NET:** `dotnet test` cannot work, because vstest needs loopback, which is blocked. Build the tests as a program: add `-p:EnableMSTestRunner=true -p:OutputType=Exe` to `setup` and `build`, and run the program. For a `-windows` target set `env` `{"TargetPlatformMoniker": "Windows,Version=7.0", "TargetPlatformDisplayName": "Windows 7.0"}` with the platform version of the target framework; otherwise the SDK asks the registry and fails.
- **C++, MSBuild:** name `MSBuild.exe` by its full path and add `-nr:false -p:TrackFileAccess=false -p:_LatestWindowsTargetPlatformVersion=<sdk> -p:WindowsTargetPlatformVersion=<sdk> "-p:TargetPlatformDisplayName=Windows 10" "-p:TargetPlatformSdkPath=C:/Program Files (x86)/Windows Kits/10/"`, where `<sdk>` is for example `10.0.26100.0`.
- **Node:** start tools as `node path/to/tool.js`; `npm.cmd` and other batch files are refused. Symlinks are not resolved, so a pnpm layout needs `node-linker=hoisted`.
- **Run folder:** keep the default or another folder outside `AppData`. Started from the Claude desktop app, the sandbox could not rename files below `AppData`, which `cargo` and `dotnet` need; the self-test stops the run then.
- **Windows:** WinForms and Win32 windows open and work, on the user's own desktop, so tell the user that windows may flash. A program that writes to HKCU, or needs loopback, another process's window or the real profile fails on the original too and cannot be a check.

## Final statuses

`ready`, `accepted` (patch written; also check `patch_applies`), `no_gain`, `nothing_protected`, `stalled` (3 rounds without improvement), `repairs_exhausted`, `budget_spent`, `clean_run_failed`, `error`. Only `accepted` has a patch. The report also names `left_out` (tracked files that the checks did not get, because of `export-ignore` or as submodules) and `not_removed` (work folders to delete by hand); tell the user about both. Never present another status as a partial success.

## Always tell the user

- Only behavior that a check covers is shown to be kept. Performance, memory use and appearance are not measured unless a check does so.
- A knockout shows that one kind of damage is noticed, not that every kind is.
- Checked code shares the desktop: it can open the clipboard and capture the screen (measured). It has no network, but what a failing check prints goes to the author's model. Close windows with secrets, and clear the clipboard, before a run. Registry writes, scheduled tasks, WMI process creation and other processes were refused.
- Candidate code can read the registry, including the user's stored environment variables (measured). Stored values that look like secrets, by name (key, token, pass …) or as a URL with a password, are taken out of all output that goes to the author's model or the report. This does not cover values under 8 characters, re-encoded values, or other registry content. **A Codex author can also read the registry directly with its own shell**, where nothing is taken out; it is not asked to, and it does not get the caller's other environment variables. A Claude author has no shell.
- Candidate code runs in the same process as most tests, so code that wants to can recognize or fake a check (shown for this skill: a printed "3 passed", replaced assertions, an untracked file left for a later check). The author is told not to, but nothing prevents it: look for this when you read the patch.
- With Claude as the author the boundary is a restriction of its file tools, not of the operating system; with Codex it is the `mxc` sandbox. Failed output shown for repair can reveal test details to the author.
- Token counts are approximate and only comparable within one report.
- The accepted code runs unconfined once the patch is applied: review it first.

## Changing this skill

`scripts/boundary.py` owns isolation and its proof; `scripts/slim.py` owns the procedure. Run `python -m unittest discover -s tests`; it uses the real sandbox and no model. After a change to an author's flags, make one real run with that agent.
