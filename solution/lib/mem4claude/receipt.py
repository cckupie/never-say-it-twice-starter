"""The one-line receipts the person sees."""

PREFIX = "✦ mem4claude: "


def _short(text, limit=90):
    text = " ".join((text or "").split()).rstrip(".")
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def scope(rule):
    return ", ".join(rule.paths) if rule.paths else "whole project"


def saved(rule, replaced=False):
    verb = "replaced" if replaced else "saved"
    line = f'{PREFIX}{verb} "{_short(rule.title, 60)}" · scope: {scope(rule)} · why: {_short(rule.why)}'
    return line + (f" · until: {_short(rule.until, 60)}" if rule.until else "")


def unchanged(rule):
    return f'{PREFIX}already knew "{_short(rule.title, 60)}", nothing to change'


def archived(rule, reason):
    verb = "ended" if reason == "expired" else "archived"
    return f'{PREFIX}{verb} "{_short(rule.title, 60)}"'


def needs_review(rule):
    return f'{PREFIX}"{_short(rule.title, 60)}" may be out of date: {_short(rule.review)}'


def blocked(rule):
    return f'{PREFIX}blocked by "{_short(rule.title, 60)}" · why: {_short(rule.why)}'
