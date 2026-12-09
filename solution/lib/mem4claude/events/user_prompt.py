"""Each message: if it holds a lasting agreement, tell Claude how to keep it. Otherwise say nothing.

This only spots candidates, with no model call. Claude judges whether it really is an agreement.
"""
import re

from .. import turns
from ..dispatch import context
from ..store import Store

# A verb after always/never that describes rather than directs: "it loads and never stops".
_DESCRIBES = r"(?!mind\b|got\b|had\b|has\b|been\b|was\b|were\b|did\b|worked\b|seen\b|saw\b|\w*[^s\W]s\b)"
_ACT = (r"(?:touch|chang|edit|modif|delet|remov|renam|mov|refactor|upgrad|bump|merg|deploy|releas|"
        r"push|commit|add|us|run|call|import|install|rewrit|format|updat)\w*")
# Not "I don't want to touch it".
_DONT = r"(?:(?:don['’]?t|do not)(?! (?:want|think|know|need|see|understand|like|have)\b)|never|nobody|no one)"
_TEAM = r"(?:we|you|everyone|everybody|nobody)"
_DIRECTS = (rf"(?:{_DONT}|{_TEAM} (?:must|only|has to|have to|needs? to|should (?:only|always|never|not|avoid|use|prefer|keep|put))|"
            r"avoid|prefer|instead of|leave|keep)")

# Said as a rule, whatever the sentence: these count in a question too.
_EXPLICIT = [
    r"\bfrom (?:now|today|here) on\b",
    r"\bfrom now\b",
    r"\b(?:going|moving) forward\b",
    r"\bin (?:the )?future\b(?=.*\b(?:use|don['’]?t|do not|please|should|must|keep|put|run)\b)|^\s*in (?:the )?future,",
    r"\bhenceforth\b",
    r"\bmake (?:it|that|this) a rule\b",
    r"\b(?:house|team|project) rule\b",
    r"\b(?:we|the team|they|legal|security|\w+ and i) (?:have |has |all |just |already )*(?:agreed|decided|settled)\b",
]

# Count in a statement or an instruction, not in a question.
_STATED = [
    # always / never as a directive: opens a clause, or follows you/we/must/please
    rf"(?:^|[,;:(–—-]\s*|\b(?:please|and|but|so|(?<!since )(?<!because )(?:we|you)|must|(?:we|you) should)\s+)(?:always|never)\s+{_DESCRIBES}[a-z]",
    rf"\b{_DONT}\b.*\b{_ACT}\b.*\b(?:until|till|unless|before|ever|any ?more|again|without)\b"
    r"(?! (?:i|we)(?:['’]ve| have)? (?:review|check|look|say|said|seen|confirm|approve|tell|told))",
    r"\b(?:leave|keep)\b.*\b(?:alone|untouched|frozen|until)\b(?! for now)",
    r"\b(?:off[- ]limits|hands off|frozen until|do not touch|don['’]?t touch)\b",
    r"\b(?:we|you|our \w+|everyone)(?: \w+)? uses? [^.]{1,60}?(?:,|\band\b|\bbut\b)? ?\b(?:not|never|instead of|rather than)\b",
    r"\buse [^.]{1,40}?, not\b",
    r"\b(?<!how )(?<!when )(?<!why )we(?:['’]re| are)? (?:only (?:use|using)|no longer (?:use|support|need|allow|want|do|write|run|"
    r"deploy|ship|keep|accept|commit|put|rely)|don['’]t use|do not use|stopped using|now use|switched to|moved to|standardi[sz]ed on|prefer|(?:have|got) a (?:rule|convention|policy))\b",
    r"\b(?:stop using|no more)\b(?!.*\b(?:this|that) (?:test|file|function|method|class|line|component)\b)",
    r"^[\w@./+-]+(?: \w+)? only(?=$|[,.;:!]| (?:for|in|from|on|because|since|never|and|here|please)\b)|\b[\w@./+-]+ only,",
    r"\b(?:our|the) (?:rule|convention|policy|standard) (?:is|here)\b(?! (?:wrong|broken|missing|unclear|not|outdated))",
    r"^(?:please )?remember\b|\b(?:please|and|also|just) remember\b|\bkeep in mind\b|\bfor the record\b",
    # "whenever you add a route, update routes.md", not "whenever you click save, the page reloads"
    r"\b(?:every time|whenever|any ?time) (?:you|we|anyone|someone) [^,]+,(?! *(?:the|it|this|that|these|an?|i|my|there|nothing|"
    r"everything|something|we get)\b)",
    r"\b(?:you can|ok(?:ay)? to|fine to|free to|allowed to)\b.*\bagain\b",
    # "because" makes an agreement only next to a directive: "fix it because it fails" is just a request
    rf"\b{_DIRECTS}\b.*\b(?:because|since)\b",
    rf"\b(?:because|since)\b.*,.*\b{_DIRECTS}\b",
]

_EXPLICIT_RE = [re.compile(p, re.I) for p in _EXPLICIT]
_STATED_RE = [re.compile(p, re.I) for p in _STATED]


def _own_words(prompt):
    """The person's own sentences: no pasted text, code or quoted strings."""
    text = re.sub(r"<pasted_content\b[^>]*>.*?(?:</pasted_content\b[^>]*>|\Z)", " ", prompt, flags=re.S)
    text = re.sub(r"```.*?(?:```|\Z)", " ", text, flags=re.S)
    text = re.sub(r"`[^`\n]*`", "X", text)
    text = re.sub(r"\"[^\"\n]*\"|“[^”\n]*”", "X", text)
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(">"))


def find_cue(prompt):
    """The words that sound like a lasting agreement, or None."""
    # Split after . ! ? only when whitespace follows, so pnpm-lock.yaml stays in one piece.
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", _own_words(prompt)):
        sentence = re.sub(r"^[\s*•-]+", "", sentence).strip()
        patterns = _EXPLICIT_RE if sentence.endswith("?") else _EXPLICIT_RE + _STATED_RE
        for pattern in patterns:
            m = pattern.search(sentence)
            if m:
                cue = " ".join(m.group().split()).strip(" ,;:(–—-")
                return cue[:60]
    return None


def handle(payload):
    prompt = payload.get("prompt") or ""
    # Reports from background agents come through this event too, and nobody typed those.
    if prompt.lstrip().startswith("<task-notification"):
        return {}
    has_cue = not prompt.lstrip().startswith("/mem4claude") and bool(find_cue(prompt))
    turns.heard(payload, has_cue)
    if not has_cue:
        return {}
    return context("UserPromptSubmit", _text(Store(payload["project_root"]).all()))


def _text(rules):
    known = "; ".join(f"{r.id} ({r.title})" for r in rules) or "none yet"
    return f"""mem4claude, this project's memory, noticed that this message may hold a lasting agreement: something later sessions need to know. Agreements only reach later sessions if they are saved during this turn. This is besides whatever else the message asks for, and the agreement already applies to that work.

If it only concerns the task at hand, there is nothing to save. Otherwise each agreement is saved with one Bash command (one topic each):

mem4claude add --topic '<subject, e.g. package manager>' --title '<a few words, e.g. pnpm only>' --rule '<what to do or not do, in one or two plain sentences>' --why '<the reason they gave, or: not stated>' --source '<their exact words, the part that states the agreement>' --applies-to '<where, in words>' --ends-when '<what ends it, in words, left out if nothing does>'

Every field is in English, whatever language they write in, except --source, which stays in their own words.
Who and when are filled in (the git user, today); --who '<name>' if they credit someone else. Added when they fit:
- Scope: --path '<glob>' for each place it is limited to, e.g. 'src/legacy/**'. Left out, it applies to the whole project.
- End condition: --until date:YYYY-MM-DD (the date they said; it still holds that day) | branch-merged:<branch> | tag-exists:<tag> | file-exists:<path> | file-gone:<path>
- --anchor '<file or command the rule talks about>', repeated for each.
- --enforce block, only if they forbid an action outright. A forbidden command also gets --block-pattern '<regex>', e.g. '^npm\\s' (tried on each command in a line). Frozen files get --path and no --block-pattern: every edit there is refused. A convention ("in migrations/ only add new files") gets neither.

Topics already saved: {known}. Saving under the same topic replaces that rule, which is how a change of mind is recorded; a rule that simply ended is removed with: mem4claude archive <topic>
On one line and without ; | & $ ` > < in any field (so no backticks around commands), the command runs without asking the person.
Secrets (keys, tokens, passwords, .env values) are never part of a rule, nor is a remark that one was left out."""
