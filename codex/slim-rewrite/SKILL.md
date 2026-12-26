---
name: slim-rewrite
description: Find and rewrite source files that state the same rule many times, so that the next change needs less reading (IRV), with the same behavior, natively on Windows (Rust, C#/WinForms, C++/MSBuild, Node, Python). A separate codex exec session writes without seeing the tests, checks run in the no-network mxc sandbox, and there is a patch only when the original's own checks pass and two blind readers prefer the result. Use only when the user explicitly asks to shrink or slim existing code this way ("slim-rewrite", "コードを短く書き直して", "nanolize みたいに") or invokes $slim-rewrite. Not for ordinary refactoring, cleanup of a diff or bug fixes.
---

# Slim rewrite (Codex)

The procedure, the job file, the sandbox recipes and the scripts have one owner, shared with Claude Code:

1. Read `~/.claude/skills/slim-rewrite/SKILL.md` completely and follow it. If it is missing, stop and say so; do not rebuild the scripts.
2. Always set `"agent": "codex"` in the job file. Do not use Claude as the author from here.
3. Set `"model"` only when the user names one. The author uses the `model` from `config.toml` at effort `xhigh`; no other setting in that file applies to it.

What differs in Codex:

- Run `python ~/.claude/skills/slim-rewrite/scripts/slim.py JOB.json` in a session **without** a sandbox of its own (`danger-full-access`): the script starts `codex sandbox` and `codex exec` itself, and a sandbox inside a sandbox fails. The script isolates the candidate code and the author; it refuses to run when it cannot.
- Do not run the project's checks yourself in place of the script, and do not write the rewrite yourself. The author is the separate session that the script starts; it is part of the tool, not a review by a third party. The same holds for the two readers.
- One command can take many minutes. Give it a long time limit, or start it in the background and read its output; never start a second run of the same job meanwhile.
- `budget` counts tokens and is checked between sessions only. Tell the user the number before the run.
