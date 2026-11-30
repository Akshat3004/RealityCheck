"""Pilot dataset tooling: validate bundles and labels, measure agreement, build gold JSONL.

Workflow (details in docs/PILOT_WORKFLOW.md):

1. Curate fixed evidence bundles in ``claims.csv`` and ``passages.csv``.
2. ``sheet`` writes a blank labelling sheet for each annotator.
3. Annotators label independently; ``validate`` checks each sheet.
4. ``agreement`` reports Cohen's kappa BEFORE adjudication and writes an
   adjudication sheet that leaves every disagreement blank.
5. The adjudicator resolves the blanks; ``build`` writes gold JSONL in the case
   format read by ``realitycheck.baselines`` and ``eval_predictions.py``.

Standard library only. These checks catch structural and internal-consistency
problems; they cannot tell whether a human label is *correct*.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse

from .evaluate import cohen_kappa
from .verifier import LABELS, RELATIONS, SOURCE_WEIGHTS

SCHEMA_VERSION = "pilot-v1"
SPLITS = ("dev", "test")
CLAIM_LOGIC = ("AND",)  # OR / negated quantifiers are out of scope (TECHNICAL_DESIGN.md §1)
MISMATCH_TYPES = (
    "entity", "version", "metric", "comparison_baseline", "condition",
    "quantifier", "quantity", "time_period", "other",
)
APPLICABLE_RELATIONS = frozenset({"SUPPORTS", "REFUTES"})
MIN_PASSAGES, MAX_PASSAGES = 3, 5
ADJUDICATED_ID = "adjudicated"
TARGET_KAPPA = 0.60

CLAIM_COLUMNS = (
    "case_id", "claim_family_id", "split", "claim_text", "claim_date",
    "claim_source_url", "claim_logic", "atomic_id", "atomic_text", "edge_case",
)
PASSAGE_COLUMNS = (
    "case_id", "evidence_id", "evidence_text", "evidence_source_url",
    "evidence_pub_date", "publisher", "source_type", "source_group",
)
LABEL_COLUMNS = (
    "case_id", "atomic_id", "evidence_id", "annotator_id", "relation", "applicable",
    "mismatch_type", "is_decisive", "claim_verdict", "annotator_notes",
)
REQUIRED_LABEL_COLUMNS = tuple(c for c in LABEL_COLUMNS if c != "annotator_notes")
# Read-only reading aids written into sheets; ignored when sheets are loaded.
CONTEXT_COLUMNS = ("claim_text", "atomic_text", "evidence_text")
ADJUDICATION_EXTRA_COLUMNS = (
    "needs_review", "verdict_a", "verdict_b", "relation_a", "relation_b",
    "mismatch_a", "mismatch_b", "decisive_a", "decisive_b", "notes_a", "notes_b",
)

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TRUE_WORDS = {"true", "yes", "y", "1"}
FALSE_WORDS = {"false", "no", "n", "0"}
PLACEHOLDER_DOMAINS = {"example.com", "example.org", "example.net"}
PLACEHOLDER_TLDS = {"invalid", "test", "example", "localhost"}

PairKey = tuple[str, str, str]  # (case_id, atomic_id, evidence_id)


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def error(self, where: str, msg: str) -> None:
        self.errors.append(f"{where}: {msg}")

    def warn(self, where: str, msg: str) -> None:
        self.warnings.append(f"{where}: {msg}")

    @property
    def ok(self) -> bool:
        return not self.errors


class DatasetError(ValueError):
    """Raised when an operation needs valid inputs but validation found errors."""

    def __init__(self, report: Report):
        self.report = report
        super().__init__(f"{len(report.errors)} validation error(s); first: {report.errors[0]}")


# ---------------------------------------------------------------- CSV helpers

def _read_csv(path: str | Path, required: Iterable[str], report: Report) -> list[tuple[int, dict[str, str]]]:
    path = Path(path)
    with path.open(newline="", encoding="utf-8-sig") as fh:  # -sig tolerates Excel's BOM
        reader = csv.DictReader(fh)
        header = [h.strip() for h in (reader.fieldnames or [])]
        missing = [c for c in required if c not in header]
        if missing:
            report.error(path.name, f"missing required column(s): {', '.join(missing)}")
            return []
        reader.fieldnames = header
        rows = []
        for row in reader:
            where = f"{path.name}:{reader.line_num}"
            if None in row:
                report.error(where, "row has more values than the header has columns")
                continue
            clean = {k: (v or "").strip() for k, v in row.items()}
            if any(clean.values()):
                rows.append((reader.line_num, clean))
    return rows


def _write_csv(path: str | Path, columns: Iterable[str], rows: Iterable[dict[str, Any]], overwrite: bool) -> None:
    path = Path(path)
    if path.exists() and not overwrite:
        raise FileExistsError(f"{path} exists; refusing to overwrite labelling work")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(columns), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _parse_bool(value: str) -> bool | None:
    low = value.lower()
    if low in TRUE_WORDS:
        return True
    if low in FALSE_WORDS:
        return False
    return None


def _check_date(value: str, where: str, field_name: str, report: Report) -> bool:
    if not DATE_RE.match(value):
        report.error(where, f"{field_name} must be YYYY-MM-DD, got {value!r}")
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        report.error(where, f"{field_name} is not a real date: {value!r}")
        return False
    return True


def _check_url(url: str, where: str, field_name: str, report: Report, allow_placeholder: bool) -> None:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or not host:
        report.error(where, f"{field_name} must be an http(s) URL, got {url!r}")
        return
    registered = ".".join(host.split(".")[-2:])
    if not allow_placeholder and (registered in PLACEHOLDER_DOMAINS or host.rsplit(".", 1)[-1] in PLACEHOLDER_TLDS):
        report.error(where, f"{field_name} {url!r} is a placeholder domain; pilot cases need real provenance")


# ---------------------------------------------------------------- bundles

def load_bundle(bundle_dir: str | Path, *, allow_placeholder_urls: bool = False) -> tuple[dict[str, dict], Report]:
    """Load ``claims.csv`` + ``passages.csv`` from ``bundle_dir``; return (cases, report).

    ``allow_placeholder_urls`` exists for software tests only. Never use it for
    real pilot data.
    """
    bundle_dir = Path(bundle_dir)
    report = Report()
    cases: dict[str, dict] = {}
    claim_keys = ("claim_family_id", "split", "claim_text", "claim_date",
                  "claim_source_url", "claim_logic", "edge_case")

    for line, row in _read_csv(bundle_dir / "claims.csv", CLAIM_COLUMNS, report):
        where = f"claims.csv:{line}"
        cid = row["case_id"]
        if not ID_RE.match(cid):
            report.error(where, f"invalid case_id {cid!r}")
            continue
        fields = {k: row[k] for k in claim_keys}
        fields["claim_logic"] = fields["claim_logic"] or "AND"
        case = cases.get(cid)
        if case is None:
            case = cases[cid] = {"id": cid, **fields, "atoms": [], "evidence": []}
            _check_claim(case, where, report, allow_placeholder_urls)
        else:
            changed = [k for k in claim_keys if case[k] != fields[k]]
            if changed:
                report.error(where, f"case {cid} repeats claim fields with different values: {', '.join(changed)}")
        aid, text = row["atomic_id"], row["atomic_text"]
        if not ID_RE.match(aid):
            report.error(where, f"invalid atomic_id {aid!r}")
        elif any(a["id"] == aid for a in case["atoms"]):
            report.error(where, f"duplicate atomic_id {aid} in case {cid}")
        elif not text:
            report.error(where, f"atomic_text is empty for {cid}/{aid}")
        else:
            case["atoms"].append({"id": aid, "text": text})

    for line, row in _read_csv(bundle_dir / "passages.csv", PASSAGE_COLUMNS, report):
        where = f"passages.csv:{line}"
        case = cases.get(row["case_id"])
        if case is None:
            report.error(where, f"case_id {row['case_id']!r} is not in claims.csv")
            continue
        _add_passage(case, row, where, report, allow_placeholder_urls)

    families: dict[str, set[str]] = defaultdict(set)
    for cid, case in cases.items():
        where = f"case {cid}"
        families[case["claim_family_id"]].add(case["split"])
        if not case["atoms"]:
            report.error(where, "has no atomic claims")
        n = len(case["evidence"])
        if not MIN_PASSAGES <= n <= MAX_PASSAGES:
            report.error(where, f"has {n} passages; the protocol requires {MIN_PASSAGES}-{MAX_PASSAGES}")
        by_url: dict[str, list[dict]] = defaultdict(list)
        for ev in case["evidence"]:
            by_url[ev["url"]].append(ev)
        for url, evs in by_url.items():
            if len(evs) > 1:
                ids = ", ".join(e["id"] for e in evs)
                if len({e["source_group"] for e in evs}) > 1:
                    report.error(where, f"passages {ids} share URL {url} but have different source_group")
                else:
                    report.warn(where, f"passages {ids} come from the same URL")
    for family, splits in families.items():
        if len(splits) > 1:
            report.error(f"family {family}", f"appears in several splits ({', '.join(sorted(splits))}); "
                         "a claim family must stay inside one split")
    if not cases:
        report.error(str(bundle_dir), "no cases found")
    return cases, report


def _check_claim(case: dict, where: str, report: Report, allow_placeholder: bool) -> None:
    if not ID_RE.match(case["claim_family_id"]):
        report.error(where, f"invalid claim_family_id {case['claim_family_id']!r}")
    if case["split"] not in SPLITS:
        report.error(where, f"split must be one of {', '.join(SPLITS)}, got {case['split']!r}")
    if not case["claim_text"]:
        report.error(where, "claim_text is empty")
    if case["claim_logic"] not in CLAIM_LOGIC:
        report.error(where, f"claim_logic {case['claim_logic']!r} is unsupported; only AND (or blank) is allowed")
    if case["claim_date"]:
        if not _check_date(case["claim_date"], where, "claim_date", report):
            case["claim_date"] = ""
    else:
        report.warn(where, f"case {case['id']} has no claim_date; temporal checks are skipped")
    if case["claim_source_url"]:
        _check_url(case["claim_source_url"], where, "claim_source_url", report, allow_placeholder)
    if not case["edge_case"]:
        report.warn(where, f"case {case['id']} has no edge_case tag")


def _add_passage(case: dict, row: dict[str, str], where: str, report: Report, allow_placeholder: bool) -> None:
    eid = row["evidence_id"]
    if not ID_RE.match(eid):
        report.error(where, f"invalid evidence_id {eid!r}")
        return
    if any(e["id"] == eid for e in case["evidence"]):
        report.error(where, f"duplicate evidence_id {eid} in case {case['id']}")
        return
    if not row["evidence_text"]:
        report.error(where, f"evidence_text is empty for {case['id']}/{eid}")
    _check_url(row["evidence_source_url"], where, "evidence_source_url", report, allow_placeholder)
    if _check_date(row["evidence_pub_date"], where, "evidence_pub_date", report):
        if case["claim_date"] and row["evidence_pub_date"] > case["claim_date"]:
            report.warn(where, f"{case['id']}/{eid} was published after the claim; "
                        "document why it is temporally valid")
    if row["source_type"] not in SOURCE_WEIGHTS:
        report.error(where, f"source_type must be one of {', '.join(SOURCE_WEIGHTS)}, got {row['source_type']!r}")
    if not ID_RE.match(row["source_group"]):
        report.error(where, f"source_group is missing or invalid: {row['source_group']!r}")
    if not row["publisher"]:
        report.warn(where, f"{case['id']}/{eid} has no publisher")
    case["evidence"].append({
        "id": eid,
        "text": row["evidence_text"],
        "url": row["evidence_source_url"],
        "pub_date": row["evidence_pub_date"],
        "publisher": row["publisher"],
        "source_type": row["source_type"],
        "source_group": row["source_group"],
    })


def pair_keys(cases: dict[str, dict]) -> list[PairKey]:
    """Every (case, atom, passage) pair an annotator must label, in bundle order."""
    return [(cid, a["id"], e["id"]) for cid, c in cases.items() for a in c["atoms"] for e in c["evidence"]]


# ---------------------------------------------------------------- labels

def load_labels(path: str | Path, cases: dict[str, dict]) -> tuple[dict[str, Any], Report]:
    """Load and validate one annotator's (or the adjudicator's) labelling sheet.

    Returns ``{"annotator_id", "verdicts": {case_id: label}, "pairs": {PairKey: pair}}``.
    """
    path = Path(path)
    report = Report()
    expected = set(pair_keys(cases))
    seen: set[PairKey] = set()
    pairs: dict[PairKey, dict] = {}
    verdicts: dict[str, str] = {}
    annotators: set[str] = set()

    for line, row in _read_csv(path, REQUIRED_LABEL_COLUMNS, report):
        where = f"{path.name}:{line}"
        key = (row["case_id"], row["atomic_id"], row["evidence_id"])
        if key not in expected:
            report.error(where, f"{'/'.join(key)} is not a pair in the bundle")
            continue
        if key in seen:
            report.error(where, f"{'/'.join(key)} is labelled more than once")
            continue
        seen.add(key)
        if row["annotator_id"]:
            annotators.add(row["annotator_id"])
        else:
            report.error(where, "annotator_id is empty")
        _record_verdict(row, verdicts, where, report)
        pair = _parse_pair(row, where, report)
        if pair is not None:
            pairs[key] = pair

    if len(annotators) > 1:
        report.error(path.name, f"one sheet must hold one annotator's labels; found {', '.join(sorted(annotators))}")
    missing = [k for k in pair_keys(cases) if k not in seen]
    if missing:
        shown = ", ".join("/".join(k) for k in missing[:5])
        report.error(path.name, f"{len(missing)} pair(s) unlabelled, e.g. {shown}")
    for cid, case in cases.items():
        keys = [(cid, a["id"], e["id"]) for a in case["atoms"] for e in case["evidence"]]
        if cid in verdicts and all(k in pairs for k in keys):
            _check_verdict(case, verdicts[cid], [pairs[k] for k in keys], f"{path.name}: case {cid}", report)
    labels = {"annotator_id": next(iter(annotators), ""), "verdicts": verdicts, "pairs": pairs}
    return labels, report


def _record_verdict(row: dict[str, str], verdicts: dict[str, str], where: str, report: Report) -> None:
    cid, verdict = row["case_id"], row["claim_verdict"]
    if verdict not in LABELS:
        report.error(where, f"claim_verdict must be one of {', '.join(LABELS)}, got {verdict!r}")
    elif verdicts.setdefault(cid, verdict) != verdict:
        report.error(where, f"case {cid} has different claim_verdict values ({verdicts[cid]} vs {verdict}); "
                     "use the same verdict on every row of a case")


def _parse_pair(row: dict[str, str], where: str, report: Report) -> dict | None:
    relation = row["relation"]
    if relation not in RELATIONS:
        report.error(where, f"relation must be one of {', '.join(RELATIONS)}, got {relation!r}")
        return None
    applies = relation in APPLICABLE_RELATIONS
    if row["applicable"]:
        given = _parse_bool(row["applicable"])
        if given is None:
            report.error(where, f"applicable must be true/false, got {row['applicable']!r}")
        elif given != applies:
            report.error(where, f"applicable={row['applicable']} contradicts relation {relation} "
                         "(only SUPPORTS/REFUTES are applicable)")
    mismatch = [m.strip() for m in row["mismatch_type"].split(";") if m.strip()]
    bad = [m for m in mismatch if m not in MISMATCH_TYPES]
    if bad:
        report.error(where, f"unknown mismatch_type {', '.join(bad)}; use {', '.join(MISMATCH_TYPES)} (';'-separated)")
    if relation == "RELATED_NOT_APPLICABLE" and not mismatch:
        report.error(where, "RELATED_NOT_APPLICABLE needs a mismatch_type")
    if applies and mismatch:
        report.error(where, f"{relation} cannot have a mismatch_type; an applicable passage matches the claim")
    decisive = _parse_bool(row["is_decisive"])
    if decisive is None:
        report.error(where, f"is_decisive must be true/false, got {row['is_decisive']!r}")
        decisive = False
    if decisive and not applies:
        report.error(where, f"is_decisive=true on a {relation} pair; only applicable evidence can decide a verdict")
    return {
        "atomic_id": row["atomic_id"],
        "evidence_id": row["evidence_id"],
        "relation": relation,
        "applies": applies,
        "mismatch_type": mismatch,
        "is_decisive": decisive,
        "notes": row.get("annotator_notes", ""),
    }


def _check_verdict(case: dict, verdict: str, pairs: list[dict], where: str, report: Report) -> None:
    """Check the verdict against the pair labels, following ANNOTATION_GUIDELINES.md."""
    by_atom: dict[str, set[str]] = defaultdict(set)
    for p in pairs:
        by_atom[p["atomic_id"]].add(p["relation"])
    supported_all = all("SUPPORTS" in by_atom[a["id"]] for a in case["atoms"])
    any_refutes = any("REFUTES" in rels for rels in by_atom.values())
    any_both = any({"SUPPORTS", "REFUTES"} <= rels for rels in by_atom.values())
    decisive = [p for p in pairs if p["is_decisive"]]

    if verdict == "SUPPORTED" and not supported_all:
        report.error(where, "SUPPORTED requires a SUPPORTS passage for every atomic claim")
    if verdict == "SUPPORTED" and any_refutes:
        report.warn(where, "SUPPORTED despite a REFUTES passage; record the credibility reasoning in notes")
    if verdict == "REFUTED" and not any_refutes:
        report.error(where, "REFUTED requires at least one REFUTES passage")
    if verdict == "CONFLICTING" and not any_both:
        report.error(where, "CONFLICTING requires SUPPORTS and REFUTES on the same atomic claim")
    if verdict == "NEE" and supported_all and not any_refutes:
        report.warn(where, "NEE although every atomic claim has a SUPPORTS passage; explain in notes")
    if verdict == "NEE" and decisive:
        report.warn(where, "NEE with is_decisive passages; decisive evidence normally implies another verdict")
    if verdict != "NEE" and not decisive:
        report.error(where, f"{verdict} needs at least one is_decisive=true passage")


# ---------------------------------------------------------------- sheets

def _context(case: dict, atom: dict, evidence: dict) -> dict[str, str]:
    return {"claim_text": case["claim_text"], "atomic_text": atom["text"], "evidence_text": evidence["text"]}


def make_sheet(cases: dict[str, dict], output: str | Path, annotator_id: str, *, overwrite: bool = False) -> int:
    """Write a blank labelling sheet with one row per (case, atom, passage) pair."""
    if not ID_RE.match(annotator_id) or annotator_id == ADJUDICATED_ID:
        raise ValueError(f"invalid annotator id {annotator_id!r}")
    rows = []
    for cid, case in cases.items():
        for atom in case["atoms"]:
            for ev in case["evidence"]:
                rows.append({"case_id": cid, "atomic_id": atom["id"], "evidence_id": ev["id"],
                             "annotator_id": annotator_id, **_context(case, atom, ev)})
    _write_csv(output, LABEL_COLUMNS + CONTEXT_COLUMNS, rows, overwrite)
    return len(rows)


# ---------------------------------------------------------------- agreement

def _kappa_block(a: list[str], b: list[str]) -> dict[str, Any]:
    if not a:
        return {"n": 0, "kappa": None, "observed_agreement": None, "confusion": {}}
    confusion: dict[str, Counter] = defaultdict(Counter)
    for x, y in zip(a, b):
        confusion[x][y] += 1
    return {
        "n": len(a),
        "kappa": cohen_kappa(a, b),
        "observed_agreement": sum(x == y for x, y in zip(a, b)) / len(a),
        "confusion": {k: dict(v) for k, v in sorted(confusion.items())},
    }


def agreement(cases: dict[str, dict], a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Inter-annotator agreement on verdicts, pair relations and applicability.

    Both label sets must come from ``load_labels`` with no errors.
    """
    if a["annotator_id"] == b["annotator_id"]:
        raise ValueError("agreement needs two different annotators")
    if ADJUDICATED_ID in (a["annotator_id"], b["annotator_id"]):
        raise ValueError("agreement is measured BEFORE adjudication; pass two independent sheets")
    case_ids = list(cases)
    keys = pair_keys(cases)
    verdict_dis = [{"case_id": c, "a": a["verdicts"][c], "b": b["verdicts"][c]}
                   for c in case_ids if a["verdicts"][c] != b["verdicts"][c]]
    relation_dis = []
    for k in keys:
        pa, pb = a["pairs"][k], b["pairs"][k]
        if pa["relation"] != pb["relation"]:
            relation_dis.append({"case_id": k[0], "atomic_id": k[1], "evidence_id": k[2],
                                 "a": pa["relation"], "b": pb["relation"],
                                 "mismatch_a": pa["mismatch_type"], "mismatch_b": pb["mismatch_type"]})
    return {
        "annotators": {"a": a["annotator_id"], "b": b["annotator_id"]},
        "target_kappa": TARGET_KAPPA,
        "verdict": _kappa_block([a["verdicts"][c] for c in case_ids], [b["verdicts"][c] for c in case_ids]),
        "relation": _kappa_block([a["pairs"][k]["relation"] for k in keys], [b["pairs"][k]["relation"] for k in keys]),
        "applicable": _kappa_block([str(a["pairs"][k]["applies"]) for k in keys],
                                   [str(b["pairs"][k]["applies"]) for k in keys]),
        "disagreements": {"verdict": verdict_dis, "relation": relation_dis},
    }


def write_adjudication_sheet(cases: dict[str, dict], a: dict[str, Any], b: dict[str, Any],
                             output: str | Path, *, overwrite: bool = False) -> int:
    """Pre-fill fields both annotators agree on; leave every disagreement blank.

    Blank fields fail validation, so ``build`` cannot run until the adjudicator
    resolves each one.
    """
    def same(x: Any, y: Any, render=str) -> str:
        return render(x) if x == y else ""

    def fmt_mismatch(m: list[str]) -> str:
        return ";".join(m)

    def fmt_bool(v: bool) -> str:
        return "true" if v else "false"

    rows = []
    review = 0
    for cid, case in cases.items():
        va, vb = a["verdicts"][cid], b["verdicts"][cid]
        for atom in case["atoms"]:
            for ev in case["evidence"]:
                pa, pb = a["pairs"][(cid, atom["id"], ev["id"])], b["pairs"][(cid, atom["id"], ev["id"])]
                needs = (va != vb or pa["relation"] != pb["relation"]
                         or pa["mismatch_type"] != pb["mismatch_type"] or pa["is_decisive"] != pb["is_decisive"])
                review += needs
                rows.append({
                    "case_id": cid, "atomic_id": atom["id"], "evidence_id": ev["id"],
                    "annotator_id": ADJUDICATED_ID,
                    "relation": same(pa["relation"], pb["relation"]),
                    "mismatch_type": same(pa["mismatch_type"], pb["mismatch_type"], fmt_mismatch),
                    "is_decisive": same(pa["is_decisive"], pb["is_decisive"], fmt_bool),
                    "claim_verdict": same(va, vb),
                    "needs_review": "yes" if needs else "no",
                    "verdict_a": va, "verdict_b": vb,
                    "relation_a": pa["relation"], "relation_b": pb["relation"],
                    "mismatch_a": fmt_mismatch(pa["mismatch_type"]), "mismatch_b": fmt_mismatch(pb["mismatch_type"]),
                    "decisive_a": fmt_bool(pa["is_decisive"]), "decisive_b": fmt_bool(pb["is_decisive"]),
                    "notes_a": pa["notes"], "notes_b": pb["notes"],
                    **_context(case, atom, ev),
                })
    _write_csv(output, LABEL_COLUMNS + ADJUDICATION_EXTRA_COLUMNS + CONTEXT_COLUMNS, rows, overwrite)
    return review


# ---------------------------------------------------------------- gold

def build_gold(cases: dict[str, dict], labels: dict[str, Any]) -> list[dict[str, Any]]:
    """Merge a validated bundle with validated (normally adjudicated) labels."""
    gold = []
    for cid, case in cases.items():
        pairs = [labels["pairs"][(cid, a["id"], e["id"])] for a in case["atoms"] for e in case["evidence"]]
        decisive = {p["evidence_id"] for p in pairs if p["is_decisive"]}
        gold.append({
            "id": cid,
            "claim": case["claim_text"],
            "claim_logic": case["claim_logic"],
            "claim_date": case["claim_date"] or None,
            "claim_source_url": case["claim_source_url"] or None,
            "claim_family_id": case["claim_family_id"],
            "split": case["split"],
            "edge_case": case["edge_case"],
            "atoms": case["atoms"],
            "evidence": case["evidence"],
            "gold_pairs": pairs,
            "gold_verdict": labels["verdicts"][cid],
            "decisive_evidence_ids": [e["id"] for e in case["evidence"] if e["id"] in decisive],
            "label_source": labels["annotator_id"],
            "schema_version": SCHEMA_VERSION,
        })
    return gold


def summarize(cases: dict[str, dict], verdicts: dict[str, str] | None = None) -> dict[str, Any]:
    summary = {
        "cases": len(cases),
        "families": len({c["claim_family_id"] for c in cases.values()}),
        "pairs": len(pair_keys(cases)),
        "by_split": dict(Counter(c["split"] for c in cases.values())),
        "by_edge_case": dict(Counter(c["edge_case"] or "(none)" for c in cases.values())),
        "by_source_type": dict(Counter(e["source_type"] for c in cases.values() for e in c["evidence"])),
    }
    if verdicts is not None:
        summary["by_verdict"] = dict(Counter(verdicts.get(cid, "(missing)") for cid in cases))
    return summary


# ---------------------------------------------------------------- CLI

def _print_report(name: str, report: Report) -> None:
    for w in report.warnings:
        print(f"WARNING {w}")
    for e in report.errors:
        print(f"ERROR   {e}")
    status = "OK" if report.ok else "FAILED"
    print(f"{name}: {status} ({len(report.errors)} errors, {len(report.warnings)} warnings)\n")


def _load_valid_bundle(args: argparse.Namespace) -> dict[str, dict]:
    cases, report = load_bundle(args.bundle, allow_placeholder_urls=args.allow_placeholder_urls)
    _print_report(f"bundle {args.bundle}", report)
    if not report.ok:
        raise SystemExit(1)
    return cases


def _load_valid_labels(path: str, cases: dict[str, dict]) -> dict[str, Any]:
    labels, report = load_labels(path, cases)
    _print_report(f"labels {path}", report)
    if not report.ok:
        raise SystemExit(1)
    return labels


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m realitycheck.dataset",
                                     description="RealityCheck pilot dataset tools")
    parser.add_argument("--bundle", default="data/pilot", help="directory holding claims.csv and passages.csv")
    parser.add_argument("--allow-placeholder-urls", action="store_true", help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("validate", help="check the bundle and, optionally, labelling sheets")
    p.add_argument("--labels", nargs="*", default=[], help="labelling sheet(s) to check")

    p = sub.add_parser("sheet", help="write a blank labelling sheet for one annotator")
    p.add_argument("--annotator", required=True)
    p.add_argument("--output", required=True)

    p = sub.add_parser("agreement", help="Cohen's kappa before adjudication + adjudication sheet")
    p.add_argument("--a", required=True, help="first annotator's sheet")
    p.add_argument("--b", required=True, help="second annotator's sheet")
    p.add_argument("--report", help="write the full agreement report as JSON")
    p.add_argument("--adjudication-sheet", help="write a pre-filled adjudication sheet (CSV)")

    p = sub.add_parser("build", help="write gold JSONL from the adjudicated sheet")
    p.add_argument("--labels", required=True, help="adjudicated sheet")
    p.add_argument("--output", required=True)
    p.add_argument("--overwrite", action="store_true")

    args = parser.parse_args(argv)
    cases = _load_valid_bundle(args)

    if args.command == "validate":
        failed = False
        verdicts = None
        for path in args.labels:
            labels, report = load_labels(path, cases)
            _print_report(f"labels {path}", report)
            failed |= not report.ok
            verdicts = labels["verdicts"] if len(args.labels) == 1 else None
        print(json.dumps(summarize(cases, verdicts), indent=2))
        if failed:
            raise SystemExit(1)

    elif args.command == "sheet":
        n = make_sheet(cases, args.output, args.annotator)
        print(f"Wrote {n} pairs to {args.output}. Label independently; do not look at model predictions.")

    elif args.command == "agreement":
        a = _load_valid_labels(args.a, cases)
        b = _load_valid_labels(args.b, cases)
        result = agreement(cases, a, b)
        for name in ("verdict", "relation", "applicable"):
            block = result[name]
            flag = "" if block["kappa"] is None or block["kappa"] >= TARGET_KAPPA else f"  (below {TARGET_KAPPA} target)"
            print(f"{name:<11} n={block['n']:<4} kappa={block['kappa']:.3f}  "
                  f"agreement={block['observed_agreement']:.3f}{flag}")
        print(f"Disagreements: {len(result['disagreements']['verdict'])} verdict, "
              f"{len(result['disagreements']['relation'])} relation")
        if args.report:
            Path(args.report).parent.mkdir(parents=True, exist_ok=True)
            Path(args.report).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
            print(f"Report written to {args.report}")
        if args.adjudication_sheet:
            n = write_adjudication_sheet(cases, a, b, args.adjudication_sheet)
            print(f"Adjudication sheet written to {args.adjudication_sheet} ({n} rows need review)")

    elif args.command == "build":
        labels = _load_valid_labels(args.labels, cases)
        if labels["annotator_id"] != ADJUDICATED_ID:
            print(f"WARNING building gold from {labels['annotator_id']!r}, not an adjudicated sheet", file=sys.stderr)
        output = Path(args.output)
        if output.exists() and not args.overwrite:
            raise SystemExit(f"{output} exists; pass --overwrite to replace it")
        output.parent.mkdir(parents=True, exist_ok=True)
        gold = build_gold(cases, labels)
        with output.open("w", encoding="utf-8") as fh:
            for case in gold:
                fh.write(json.dumps(case, ensure_ascii=False) + "\n")
        print(f"Wrote {len(gold)} gold cases to {output}")


if __name__ == "__main__":
    main()
