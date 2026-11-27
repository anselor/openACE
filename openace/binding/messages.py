"""Operator-facing message shaping.

A refusal is read on a printer's screen, which is a few short lines, not a terminal. openACE used to
join every problem it found into one sentence: a real preflight refusal on hardware ran past 500
characters and repeated the same problem twice, because the same slot failed several distinct checks
(operator, 2026-09-23). Nobody reads that, and the useful part is usually the first line.

So the screen gets the distinct problems, capped, ordered as found, with a count of what was left out.
The full list still goes to the log, because the detail is what makes a hard case diagnosable.
"""
import logging

#: How many distinct problems a screen message carries before it says "and N more".
SCREEN_LIMIT = 3

#: Longest single problem kept intact on screen; beyond this it is trimmed on a word boundary.
PROBLEM_CHARS = 110


def _trim(text, limit=PROBLEM_CHARS):
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return (cut or text[:limit]) + "..."


def _split(problem):
    """`T0 -> h0<-ace0:3: slot is empty` -> ("T0", "h0<-ace0:3", "slot is empty").

    Problems are reported per TOOL, but several tools routinely share one destination, so the same slot
    being empty was reported once per tool that used it. Splitting the tool from the place it points at
    lets the screen say the place once and list the tools (operator, 2026-09-23).
    """
    text = " ".join(str(problem).split())
    head, sep, rest = text.partition(": ")
    if not (sep and ("->" in head or "<-" in head)):
        return "", "", text
    tool, arrow, dest = head.partition(" -> ")
    if arrow:
        return tool.strip(), dest.strip(), rest
    return "", head.strip(), rest


def summarise_problems(headline, problems, limit=SCREEN_LIMIT):
    """One short operator message, with the whole list logged.

    Problems are grouped by the destination they concern, so a slot that fails four checks reads as one
    line naming that slot rather than four lines repeating it. Within a group, a problem that merely
    restates a shorter one is dropped: two code paths reaching the same conclusion is noise, not two
    findings.
    """
    groups, tools, order, distinct = {}, {}, [], 0
    for problem in problems:
        tool, where, what = _split(problem)
        if not what:
            continue
        bucket = groups.setdefault(where, [])
        if tool and tool not in tools.setdefault(where, []):
            tools[where].append(tool)
        if any(what == kept or what.endswith(kept) or kept.endswith(what) for kept in bucket):
            continue                       # a restatement of something already about this place
        bucket.append(what)
        distinct += 1
        if where not in order:
            order.append(where)
    if not distinct:
        return "openace: %s" % headline

    def label(where):
        who = ", ".join(tools.get(where, []))
        if who and where:
            return "%s -> %s" % (who, where)
        return who or where

    full = "; ".join("%s%s" % ((label(w) + ": ") if label(w) else "", " / ".join(groups[w])) for w in order)
    logging.warning("openace: %s; all %d problem(s): %s", headline, distinct, full)
    shown = []
    for where in order[:limit]:
        what = _trim(" / ".join(groups[where]))
        head = label(where)
        shown.append("%s%s" % ((head + ": ") if head else "", what))
    message = "openace: %s. %s" % (headline, " | ".join(shown))
    remaining = len(order) - len(shown)
    if remaining > 0:
        message += " | and %d more, see the log" % remaining
    return message
