# mem4claude: project memory for Claude Code

Say something once ("from now on pnpm only, CI caches the pnpm store") and every later session knows it, with the reason, who said it and when. Rules end when their condition is met, show up only where they apply, and a rule that keeps getting broken gets blocked.

## Install

```bash
claude plugin marketplace add cckupie/never-say-it-twice-starter
claude plugin install mem4claude@mem4claude
```

Or in one command inside Claude Code: `/plugin install mem4claude --marketplace cckupie/never-say-it-twice-starter`. It needs `python3` (3.9 or later, standard library only) and `git`.

## The six jobs

| Job | How | Example |
|---|---|---|
| Remember what was agreed, and why | A short standing instruction at session start makes Claude watch every message; code spots clear cases and hands Claude the filled-in `mem4claude add` command. The Stop hook asks once if an agreement went unsaved. | "Maria decided we use pnpm, never npm, because the CI cache needs it" → a rule with Why, Who (Maria), When and her exact words. |
| Know when a rule stops applying | `--until date:` / `branch-merged:` / `tag-exists:` / `file-exists:` / `file-gone:` is checked at session start; an ended rule goes to the archive. A rule whose file, script or folder moved is marked NEEDS REVIEW. | "Don't touch src/legacy until the redesign branch is merged" ends by itself after the merge. |
| Apply a rule only where it belongs | Rules with `paths:` are delivered before a tool touches a matching file or folder, also through Bash, once per session. Elsewhere they stay silent. | The `migrations/**` header rule comes up when writing `migrations/002.sql`, not in `reports/`. |
| Learn from what went wrong | A command that works after a related one failed is flagged as a possible lesson, saved as `origin: inferred`, `enforce: remind`. Ordinary edit-and-rerun is ignored. | `npm test` fails on a missing variable, `make test` works → "Run the tests with make test". |
| Keep the instructions clean | One topic is one file: the same subject replaces the rule and archives the old one as superseded. A line in CLAUDE.md that says the opposite is pointed out, so Claude proposes replacing it instead of adding one. | "Change of plan: yarn instead of pnpm" replaces the pnpm rule; no second file. |
| Stop a rule being broken again | A forbidden command (`--enforce block --block-pattern`) is let through once with the rule as a reminder, then denied, across sessions. Frozen paths are denied from the first edit. | The second `npm install` is refused with the rule, why and who said it. |

## What it writes in your project

| Path | What it holds | Commit it? |
|---|---|---|
| `.claude/rules/mem4claude/<topic>.md` | One rule per file: Rule, Why, Who, When, Source (their exact words), Applies to, Ends when. Frontmatter: `paths` (the only field Claude Code reads), `origin`, `enforce`, `block_pattern`, `until`, `status`, `anchors`. | Yes: this is the shared memory. |
| `.claude/mem4claude/archive/<topic>--<time>.md` | Ended, replaced or retired rules, marked `status: "archived"` with the reason. | Optional. |
| `.claude/mem4claude/state.json` | Receipts waiting to be shown, which rules each session already got, break counters, hashed traces of failed commands. Never text people typed, commands or output. | No (ignored by its own `.gitignore`). |
| `.claude/mem4claude/events.jsonl` | Event type, rule id and time. | No (ignored). |
| `.claude/mem4claude/.gitignore`, `state.lock` | Keeps the two files above out of git; locking between parallel hooks. | No. |

It never edits CLAUDE.md, your code or files outside these folders. Changes to CLAUDE.md are proposed by Claude, for you to accept.

## Secrets

Nothing it keeps may hold a secret. Every field is checked before writing: values from the project's `.env` files, common key and token formats, private keys, passwords in URLs, auth headers, and high-entropy values next to key-like names. A save that holds one is refused, naming only the field. Archives, messages and the receipt you see are cleaned too. Failed commands are kept only as hashes of value-free words.

Tested by `tests/test_secrets.py` (760 cases): every hook and CLI command is driven with synthetic secrets in prompts, commands, errors, output and rule fields, then every file it wrote is scanned. Also tested against false positives (git SHAs, UUIDs, lockfile names). The end-to-end runs scan all their temp projects as well.

## Network and model calls

`solution/` makes **none**: no network access and no model calls. It is plain Python (standard library) plus `git`. Noticing agreements is done by the session's own Claude, through the standing instruction and hook text.

The scripts in `e2e/` call `claude -p` for testing only: `run.sh` (scenarios, two real sessions each), `measure.sh` (a corpus of phrasings, per layer and model), `phrasing/run.py` (two sessions per phrasing, part of it held out) and `judge.sh` (a small model reads only the rule files and must tell what was agreed). They use your own Claude usage.

## Its own command runs without asking

Saving goes through the `mem4claude` command (`add`, `list`, `archive`). The PreToolUse hook allows it without a permission prompt only when the whole Bash command is exactly that program with one of those subcommands. No `; | & $ ` > <` or newline may appear anywhere in the command, not even inside quotes, and every word must be plainly quoted. Anything else, such as a second command chained after it, falls through to the normal permission prompt. So a save whose text contains such a character (a block pattern with `|`, a semicolon in a sentence) asks for your approval.

## Commands

```
mem4claude list                 the rules in this project
mem4claude add --topic ... --title ... --rule ... --why ... --source ...   save or replace one
mem4claude archive <topic>      end one
```

The `remember` skill explains every field to Claude.

## Known limits

- Agreements are noticed by the session's own model: code is sure only of clear English phrasings, the rest relies on the standing instruction. On Haiku, `e2e/phrasing/` scored 16 of 16 on the lines it was tuned on and 8 of 8 on held-out lines, one run each: a small sample. A save with `;` in its text is sent back for a comma rather than left waiting for an approval.
- A reminder for a scoped rule reaches Claude with the result of the first tool call there, not before it. That is why frozen paths are denied outright.
- Bash can still write to a frozen file (`sed -i`); it gets the rule as context, not a denial.
- Contradictions with CLAUDE.md and duplicate topics are found by word matching; other wording can slip through.
- `branch-merged` sees only local git data (no fetch). A squash merge with conflict edits may go unnoticed.
- Short random keys with no recognisable shape or key-like name nearby can escape secret detection.

## Development

```bash
python3 -m pytest tests          # 1497 tests
e2e/run.sh                       # end-to-end scenarios (RUNS=3 for three each)
./check                          # before hand-in
```
