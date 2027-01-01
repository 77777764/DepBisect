"""Render a saved bisect report using only fields intended for sharing."""

import json
from collections import Counter

from .core import PIN, Outcome, canonical
from .reports import unwrap

# Stable note codes for machine-readable consumers, kept apart from the
# paragraph wording so both renderings stay in step.
_NOTES = {
    "FOUND": "REPORTED_1_MINIMAL",
    "PARTIAL": "MINIMALITY_UNVERIFIED",
    "NO_CHANGES": "IDENTICAL_PINS",
    "BASELINE_NOT_PASSING": "NO_PASSING_BASELINE",
    "REGRESSION_NOT_REPRODUCED": "NO_REPRODUCED_FAILURE",
}

_NOTE_TEXT = {
    "REPORTED_1_MINIMAL": "Reported as 1-minimal for this test. Other failing sets may exist.",
    "MINIMALITY_UNVERIFIED": "The candidate failed, but 1-minimality is unverified.",
    "IDENTICAL_PINS": "The snapshots have identical pins.",
    "NO_PASSING_BASELINE": "No passing baseline was established.",
    "NO_REPRODUCED_FAILURE": "No consistent failure was established.",
    "NO_BASELINE_ATTEMPT": "No baseline attempt was recorded.",
    "NO_CHANGED_ATTEMPT": "No attempt on the changed snapshot was recorded.",
}


def _changes(changes):
    if not isinstance(changes, list):
        raise TypeError
    rows = {}
    for change in changes:
        name = change["name"]
        before, after = change["before"], change["after"]
        if not isinstance(name, str) or name != canonical(name):
            raise ValueError
        if name in rows or before == after:
            raise ValueError
        for version in (before, after):
            if version is not None and not (
                isinstance(version, str) and PIN.fullmatch(f"{name}=={version}")
            ):
                raise ValueError
        rows[name] = (before, after)
    return rows


def _row(name, before, after):
    cells = ["absent" if version is None else f"`{version}`" for version in (before, after)]
    return f"| `{name}` | {cells[0]} | {cells[1]} |"


def _attempts(trials, summary):
    if not isinstance(trials, list) or not isinstance(summary, dict):
        raise TypeError
    attempts = len(trials)
    counts = Counter(Outcome(t["outcome"]) for t in trials)
    if type(summary["probes"]) is not int or summary["probes"] != attempts:
        raise ValueError
    outcomes = {}
    for outcome in Outcome:
        total = summary["outcomes"][outcome.value]
        if type(total) is not int or total != counts[outcome]:
            raise ValueError
        outcomes[outcome.value] = total
    repeats = summary.get("repeats", 1)
    if type(repeats) is not int or repeats < 1:
        raise ValueError
    if attempts % repeats:
        if summary.get("time_budget_exhausted") is not True:
            raise ValueError
        incomplete = trials[-(attempts % repeats):]
        if any(t["changes"] != incomplete[0]["changes"] for t in incomplete):
            raise ValueError
    return attempts, outcomes, repeats


def _summary(report):
    """Validate a saved report and keep only the fields that may be shared."""
    status = report["status"]
    note = _NOTES[status]
    rows = _changes(report["changes"])
    trials, summary = report["trials"], report["summary"]
    attempts, outcomes, repeats = _attempts(trials, summary)
    candidates = summary["candidate_changes"]
    if type(candidates) is not int or candidates < len(rows):
        raise ValueError
    if report["one_minimal"] is not (status == "FOUND"):
        raise ValueError
    if bool(rows) != (status in ("FOUND", "PARTIAL")):
        raise ValueError
    if rows:
        observed = [t["outcome"] for t in trials if t["changes"] == report["changes"]]
        if len(observed) != repeats or set(observed) != {"FAIL"}:
            raise ValueError

    unknown = report["unknown_removals"]
    skipped = report["budget_skipped_removals"]
    if not isinstance(unknown, list) or not isinstance(skipped, list):
        raise TypeError
    removals = unknown + skipped
    if bool(removals) != (status == "PARTIAL"):
        raise ValueError
    if len(set(removals)) != len(removals) or not set(removals) <= rows.keys():
        raise ValueError

    if not trials:
        if status != "BASELINE_NOT_PASSING":
            raise ValueError
        note = "NO_BASELINE_ATTEMPT"
    elif status == "REGRESSION_NOT_REPRODUCED" and len(trials) == repeats:
        note = "NO_CHANGED_ATTEMPT"

    inputs = report["inputs"]
    source = inputs["good_snapshot"]["format"]
    if source not in ("uv", "flat") or source != inputs["bad_snapshot"]["format"]:
        raise ValueError

    return {
        "status": status,
        "one_minimal": report["one_minimal"],
        "note": note,
        "attempts": attempts,
        "repeats": repeats,
        "outcomes": outcomes,
        "candidate_changes": candidates,
        "failing_subset": [
            {"name": name, "before": rows[name][0], "after": rows[name][1]}
            for name in sorted(rows)
        ],
        "unknown_removals": sorted(unknown),
        "budget_skipped_removals": sorted(skipped),
        "time_budget_exhausted": summary.get("time_budget_exhausted") is True,
        "snapshot_format": source,
    }


def _markdown(summary):
    status, attempts, repeats = summary["status"], summary["attempts"], summary["repeats"]
    totals = ", ".join(f"{o.value} {summary['outcomes'][o.value]}" for o in Outcome)
    unit = "attempt" if attempts == 1 else "attempts"
    lines = [
        f"## DepBisect `{status}`",
        f"{attempts} {unit} ({totals})",
        _NOTE_TEXT[summary["note"]],
    ]
    rows = summary["failing_subset"]
    if rows:
        lines.append(f"### Failing subset ({len(rows)} of {summary['candidate_changes']})")
        table = ["| Package | Before | After |", "| --- | --- | --- |"]
        table.extend(_row(row["name"], row["before"], row["after"]) for row in rows)
        lines.append("\n".join(table))
    unknown, skipped = summary["unknown_removals"], summary["budget_skipped_removals"]
    if unknown or skipped:
        checks = [f"- UNKNOWN without `{name}`" for name in unknown]
        checks += [f"- Budget exhausted before removing `{name}`" for name in skipped]
        lines.append("\n".join(checks))
    if summary["time_budget_exhausted"]:
        lines.append("Search time budget exhausted; incomplete repeat groups are UNKNOWN.")
    if repeats > 1:
        lines.append(
            f"Requested {repeats} attempts per candidate. "
            "Mixed outcomes make a candidate UNKNOWN."
        )
    if summary["snapshot_format"] == "uv":
        lines.append("The uv projection used pins without verifying wheel hashes.")
    return "\n\n".join(lines)


def summarize(path, *, as_json=False):
    """Read a bisect JSON file without replaying probes or echoing free text."""
    try:
        summary = _summary(unwrap(json.loads(path.read_bytes()), mode="bisect"))
    except OSError as exc:
        raise ValueError("cannot read bisect report") from exc
    except (KeyError, TypeError, ValueError, RecursionError) as exc:
        raise ValueError("invalid bisect report (expected bisect --json)") from exc
    return json.dumps(summary, indent=2) if as_json else _markdown(summary)
