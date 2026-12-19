"""Sorting rules: the first matching rule decides what happens to a message."""

from __future__ import annotations

from .config import Rule
from .mail import MessageSummary


def _any_in(needles: list[str], haystack: str) -> bool:
    low = haystack.lower()
    return any(n.lower() in low for n in needles if n)


def rule_matches(rule: Rule, msg: MessageSummary, *, account: str, priority: str | None = None) -> bool:
    if rule.account and rule.account != account:
        return False
    if rule.mailbox and rule.mailbox.lower() != msg.mailbox.lower():
        return False
    if rule.from_contains and not _any_in(rule.from_contains, msg.from_):
        return False
    if rule.to_contains and not _any_in(rule.to_contains, " ".join(msg.to + msg.cc)):
        return False
    if rule.subject_contains and not _any_in(rule.subject_contains, msg.subject):
        return False
    if rule.body_contains and not _any_in(rule.body_contains, msg.snippet):
        return False
    if rule.is_mailing_list is not None and rule.is_mailing_list != msg.is_mailing_list:
        return False
    if rule.priority and rule.priority != priority:
        return False
    return True


def first_match(rules: list[Rule], msg: MessageSummary, *, account: str,
                priority: str | None = None) -> Rule | None:
    for rule in rules:
        if rule_matches(rule, msg, account=account, priority=priority):
            return rule
    return None
