---
name: remember
description: Save, change or end a lasting project agreement so later sessions follow it. Use when the person states a rule, decision or convention that should outlive this task ("from now on", "always", "never", "don't touch X until Y", "we use X, not Y"), changes or drops one, or asks to remember something about the project.
allowed-tools: Bash(mem4claude *)
---

# Remember an agreement

Each agreement is one Markdown file in `.claude/rules/mem4claude/`. Save it with the `mem4claude` command (it is on the PATH), not by writing the file: the command removes secrets and archives the version it replaces.

## Is it worth saving?

Save what a later session would get wrong without knowing it. Don't save a request about the task at hand ("use a map here"), a description of how something behaves, or anything the code already shows.

## Save it

1. Run `mem4claude list`. If a rule on the same subject exists, use its id as the topic: one topic is one rule, and saving it again replaces the old version.
2. Run `mem4claude add`, once per agreement:

```bash
mem4claude add --topic 'package manager' --title 'pnpm only' --rule 'Use pnpm for every install and script. Never use npm.' --why 'CI checks pnpm-lock.yaml' --source 'from now on pnpm only, never npm, because CI checks pnpm-lock.yaml' --applies-to 'Every install and script in this project' --anchor pnpm-lock.yaml --enforce block --block-pattern '^npm\s'
```

Write every field in English, whatever language the person writes in. Only `--source` stays in their own words.

Use single quotes; write an apostrophe inside them as `'\''`. Kept on one line, with none of ``; | & $ ` > <`` in any field, it runs without asking the person. Never change their words in `--source` for that.

| Field | What it must contain |
|---|---|
| `--topic` | The subject, not the decision: "package manager", not "use pnpm". It names the file. |
| `--title` | The decision in two to five words. |
| `--rule` | What to do or not do, in one or two plain sentences, clear to someone who wasn't there. Not the reason or the end: those are `--why` and `--ends-when`. |
| `--why` | The reason they gave. If they gave none, `not stated`. Never make one up, and don't repeat the rule. |
| `--source` | Their exact words, copied, typos included: only the part that states the agreement. |
| `--who` | Who decided, if it wasn't the person typing. Otherwise leave it out: it is the git user. |
| `--when` | Leave it out: it is today. |
| `--path` | A glob for each place the rule is limited to, e.g. `'src/legacy/**'`. Leave it out only if it applies to the whole project. |
| `--applies-to` | The same scope in words. |
| `--until` | A check that ends the rule: `date:2026-12-31` (the date they said; it still holds that day), `branch-merged:redesign`, `tag-exists:v2.0`, `file-exists:src/new.ts` or `file-gone:src/old.ts`. Look up the real branch, tag or file name first. |
| `--ends-when` | The same end condition in words. Leave it out if nothing ends it. |
| `--anchor` | Each file or command the rule talks about. It is how a stale rule gets noticed. |
| `--origin` | `human` if a person said it (the default). `inferred` if you worked it out yourself. |
| `--enforce` | `remind` (the default), or `block` only if a person forbids an action outright. A convention such as "in migrations/ only add new files" is `remind`. An inferred rule can't block. |
| `--block-pattern` | With `block`. Forbidden command: a regex for it, tried on each command in a line; a bare `npm` also matches `pnpm`, so `'^npm\s'`. Frozen files: `--path` and no `--block-pattern`, which refuses every edit there. |

3. If it says `not saved`, fix what it names and run it again.
4. If it names a line in CLAUDE.md that contradicts the rule, propose replacing that line. Don't add a new one.

## End it

`mem4claude archive <topic>` when an agreement no longer holds and nothing takes its place.

## Never save a secret

No keys, tokens, passwords or `.env` values in any field. If their words contain one, leave that part out of `--source` and name where the secret lives instead. Don't add remarks about what was left out.
