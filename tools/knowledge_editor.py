#!/usr/bin/env python3
"""Audit a Markdown knowledge corpus and write editorial review artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path


STALE_YEAR_RE = re.compile(r"\b(20[0-1][0-9]|202[0-4])\b")
TODO_RE = re.compile(r"\b(TODO|FIXME|citation needed|source needed|unsourced)\b", re.I)
SECRET_RE = re.compile(
    r"\b(api[_-]?key|secret|token|password|passwd|bearer\s+[a-z0-9._-]+)\b",
    re.I,
)
ABSOLUTE_RE = re.compile(r"\b(always|never|proves|guarantees|impossible|certainly)\b", re.I)
DATE_RE = re.compile(r"\b20\d{2}-\d{2}-\d{2}\b")


@dataclass
class Finding:
    path: str
    rank: str
    decision: str
    reasons: list[str]
    sha256: str
    bytes: int
    reviewed_at: str


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def iter_markdown(corpus: Path) -> list[Path]:
    ignored = {".git", "node_modules", "__pycache__", "data/logs"}
    files: list[Path] = []
    for path in corpus.rglob("*.md"):
        rel_parts = path.relative_to(corpus).parts
        if any(part in ignored for part in rel_parts):
            continue
        files.append(path)
    return sorted(files)


def rank_file(path: Path, corpus: Path, now: str) -> Finding:
    text = path.read_text(encoding="utf-8", errors="replace")
    rel = str(path.relative_to(corpus))
    reasons: list[str] = []
    decision = "no_action"
    rank = "A"

    stripped = text.strip()
    if len(stripped) < 120:
        reasons.append("very_short")
        rank = "C"
        decision = "demote"

    if TODO_RE.search(text):
        reasons.append("explicit_source_or_todo_marker")
        rank = min_rank(rank, "B")
        decision = "source_request"

    if SECRET_RE.search(text):
        reasons.append("possible_secret_or_private_material")
        rank = "D"
        decision = "security_review"

    stale_years = sorted(set(STALE_YEAR_RE.findall(text)))
    if stale_years and not DATE_RE.search(text):
        reasons.append("contains_old_year_without_precise_review_date:" + ",".join(stale_years[:5]))
        rank = min_rank(rank, "B")
        if decision == "no_action":
            decision = "demote"

    if ABSOLUTE_RE.search(text) and "http" not in text.lower():
        reasons.append("absolute_language_without_visible_source")
        rank = min_rank(rank, "B")
        if decision == "no_action":
            decision = "source_request"

    heading_count = len(re.findall(r"^#{1,6}\s+", text, flags=re.M))
    if len(text) > 2500 and heading_count < 2:
        reasons.append("long_note_with_little_structure")
        rank = min_rank(rank, "B")
        if decision == "no_action":
            decision = "demote"

    if not reasons:
        reasons.append("no_obvious_editorial_issue")

    return Finding(
        path=rel,
        rank=rank,
        decision=decision,
        reasons=reasons,
        sha256=sha256_text(text),
        bytes=len(text.encode("utf-8", errors="replace")),
        reviewed_at=now,
    )


def min_rank(current: str, candidate: str) -> str:
    order = {"A": 0, "B": 1, "C": 2, "D": 3}
    return candidate if order[candidate] > order[current] else current


def write_review(findings: list[Finding], output: Path, corpus: Path, now: str) -> None:
    counts: dict[str, int] = {}
    for finding in findings:
        counts[finding.rank] = counts.get(finding.rank, 0) + 1

    flagged = [f for f in findings if f.decision != "no_action"]
    flagged.sort(key=lambda f: ({"D": 0, "C": 1, "B": 2, "A": 3}[f.rank], f.path))

    lines = [
        "# Knowledge Editorial Review",
        "",
        f"Reviewed: {now}",
        f"Corpus: `{corpus}`",
        f"Files reviewed: {len(findings)}",
        "",
        "## Rank Counts",
        "",
    ]
    for rank in ["A", "B", "C", "D"]:
        lines.append(f"- {rank}: {counts.get(rank, 0)}")

    lines.extend(["", "## Flagged Files", ""])
    if not flagged:
        lines.append("No files needed editorial action.")
    else:
        for finding in flagged[:50]:
            lines.append(f"### {finding.path}")
            lines.append(f"- Rank: {finding.rank}")
            lines.append(f"- Decision: {finding.decision}")
            lines.append(f"- Reasons: {', '.join(finding.reasons)}")
            lines.append("")

    output.joinpath("review.md").write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def append_ledger(findings: list[Finding], output: Path) -> None:
    flagged = [f for f in findings if f.decision != "no_action"]
    if not flagged:
        return
    with output.joinpath("edit-ledger.jsonl").open("a", encoding="utf-8") as handle:
        for finding in flagged:
            handle.write(json.dumps(asdict(finding), sort_keys=True) + "\n")


def write_rank_index(findings: list[Finding], output: Path, now: str) -> None:
    index = {
        "generated_at": now,
        "files": [
            {
                "path": finding.path,
                "rank": finding.rank,
                "decision": finding.decision,
                "reasons": finding.reasons,
                "sha256": finding.sha256,
                "bytes": finding.bytes,
            }
            for finding in findings
        ],
    }
    output.joinpath("rank-index.json").write_text(
        json.dumps(index, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--corpus", default="knowledge", help="Markdown corpus directory")
    parser.add_argument("--output", default="output", help="Output directory")
    args = parser.parse_args()

    corpus = Path(args.corpus).resolve()
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)

    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    if not corpus.exists():
        raise SystemExit(f"Corpus does not exist: {corpus}")

    findings = [rank_file(path, corpus, now) for path in iter_markdown(corpus)]
    write_rank_index(findings, output, now)
    write_review(findings, output, corpus, now)
    append_ledger(findings, output)

    print(f"Reviewed {len(findings)} Markdown files.")
    print(f"Wrote {output / 'review.md'}")
    print(f"Wrote {output / 'rank-index.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
