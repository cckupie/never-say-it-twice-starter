"""Each message, layer 2 of noticing agreements: code, no model call.

Layer 1 is the standing instruction from session_start: the session's own model looks at every message. This
layer only speaks when the words leave little doubt, and then hands Claude the command with what code can fill
in: their words, their reason, and the saved rule it replaces. When in doubt it says nothing here; it still
notes the cue, so the Stop hook can ask once if nothing was saved by the end of the turn.
"""
import os
import re
from datetime import date

from .. import layers, turns
from ..dispatch import context
from ..redact import env_values, redact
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
    # opens with its end: "until 2.0 is tagged, add no new dependencies"; "for now, while staging is down, ..."
    r"^(?:until|till) [^,:]{3,60}[,:] *(?:(?:please|we|you) )?(?:add|use|keep|leave|run|put|do|don['’]?t|no|never|always|only|skip|hold|freeze)\b",
    r"^for now\b.*\b(?:until|till|while|back on|ends?)\b",
]

# Of _STATED, those that leave little doubt. The rest may be a habit described, or a wish for this task.
_STRONG = (0, 1, 3, 4, 5, 6, 9, len(_STATED) - 2, len(_STATED) - 1)

_EXPLICIT_RE = [re.compile(p, re.I) for p in _EXPLICIT]
_STATED_RE = [re.compile(p, re.I) for p in _STATED]


def _own_words(prompt):
    """The person's own sentences: no pasted text, code or quoted strings."""
    text = re.sub(r"<pasted_content\b[^>]*>.*?(?:</pasted_content\b[^>]*>|\Z)", " ", prompt, flags=re.S)
    text = re.sub(r"```.*?(?:```|\Z)", " ", text, flags=re.S)
    text = re.sub(r"`[^`\n]*`", "X", text)
    text = re.sub(r"\"[^\"\n]*\"|“[^”\n]*”", "X", text)
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(">"))


def find_agreement(prompt):
    """(sentence, cue, sure) for the first sentence that sounds like a lasting agreement, or None."""
    # Split after . ! ? only when whitespace follows, so pnpm-lock.yaml stays in one piece.
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", _own_words(prompt)):
        sentence = re.sub(r"^[\s*•-]+", "", sentence).strip()
        patterns = [(p, True) for p in _EXPLICIT_RE]
        if not sentence.endswith("?"):
            patterns += [(p, n in _STRONG) for n, p in enumerate(_STATED_RE)]
        hits = [(m, sure) for pattern, sure in patterns if (m := pattern.search(sentence))]
        if hits:
            # Sure if any pattern that leaves little doubt matches, not only the first one found.
            sure = any(sure for _, sure in hits) or bool(re.search(r"\b(?:until|unless|from now|always|never)\b", sentence, re.I))
            return sentence, " ".join(hits[0][0].group().split()).strip(" ,;:(–—-")[:60], sure
    return None


def find_cue(prompt):
    """The words that sound like a lasting agreement, or None."""
    found = find_agreement(prompt)
    return found[1] if found else None


def handle(payload):
    prompt = payload.get("prompt") or ""
    # Reports from background agents come through this event too, and nobody typed those.
    if prompt.lstrip().startswith("<task-notification") or not layers.on(2):
        return {}
    found = None if prompt.lstrip().startswith("/mem4claude") else find_agreement(prompt)
    turns.heard(payload, bool(found))
    if not found or not found[2]:
        return {}
    store = Store(payload["project_root"])
    return context("UserPromptSubmit", _text(found[0], store, env_values(store.root)))


def _quote(text):
    return "'" + text.replace("'", "'\\''") + "'"


def _reason(sentence):
    m = re.search(r"\b(?:because|since|as|so that)\b\s+(.+?)[.!]?$", sentence, re.I)
    return m.group(1) if m else ""


_WORD = re.compile(r"[a-z][a-z0-9.+-]{2,}")
_COMMON = set("""the and but not for with this that these those from into only always never don't dont use using
used here there our you your all any every new old now then they them make sure must should will would can could
please let just also about over under after before until when while project code file files rule rules""".split())


def _same_subject(sentence, rules):
    """The saved rule this sentence most likely changes, or None: by the subject words of clean.py, else by
    shared words in its topic and title."""
    from .. import clean
    named = set(clean._options(sentence, every_mention=True))
    by_choice = [r for r in rules if not r.paths and clean._choice(r) in named] if len(named) == 1 else []
    if len(by_choice) == 1:
        return by_choice[0]
    words = set(_WORD.findall(sentence.lower())) - _COMMON
    scored = sorted(((len(words & (set(_WORD.findall(f"{r.id} {r.title}".lower().replace("-", " "))) - _COMMON)), r.id, r)
                     for r in rules), key=lambda x: (-x[0], x[1]))
    if scored and scored[0][0] >= 2 and (len(scored) == 1 or scored[1][0] < scored[0][0]):
        return scored[0][2]
    return None


def _text(sentence, store, known):
    rules = store.all()
    # A ; anywhere would make the command wait for the person's approval; a comma says the same.
    said = redact(sentence, known).replace(";", ",")
    same = _same_subject(said, rules)
    why = redact(_reason(sentence), known)
    topic = _quote(same.id) if same else "'<subject, e.g. package manager>'"
    command = (f"mem4claude add --topic {topic} --title '<a few words>' --rule '<what to do or not do>' "
               f"--why {_quote(why) if why else chr(39) + '<their reason, or: not stated>' + chr(39)} --source {_quote(said)}"
               " --who '<the person or team who decided it, if the message names one>'")
    if same:
        replaces = (f"It is about the same subject as the saved rule {same.id} ({same.title}): keep --topic {_quote(same.id)} "
                    "so that it replaces that rule, and write the rule as it stands now. Never save a second rule on it.")
    else:
        known_topics = "; ".join(f"{r.id} ({r.title})" for r in rules) or "none yet"
        replaces = f"Topics already saved: {known_topics}. If one has the same subject, use its topic so that it is replaced."
    return f"""mem4claude: this message states a lasting agreement: {said}
Save it in this turn, besides whatever else the message asks, with one Bash command, every field in English except --source:

{command}

{replaces}
Add when it fits: --until date:YYYY-MM-DD (the date they said, still in force that day. Today is {date.today().isoformat()}) | branch-merged:<branch> | tag-exists:<tag> | file-exists:<path> | file-gone:<path> for a temporary one, with --ends-when in words; --path '<glob>' for each place it is limited to; --enforce block only if they forbid an action outright (a convention such as "in migrations/ only add new files" is a reminder): a forbidden command gets --block-pattern '<regex>', e.g. '^npm\\s'; frozen files get --path and no --block-pattern.
On one line and without ; | & $ ` > < in any field, the command runs without asking the person: write a comma where a ; would go. No secrets in any field.
If it only concerns the task at hand after all, save nothing."""
