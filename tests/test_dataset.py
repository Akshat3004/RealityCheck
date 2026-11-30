"""Tests for pilot dataset tooling. All data here is INVENTED and written to temp dirs."""
import contextlib
import csv
import io
import json
import tempfile
import unittest
from pathlib import Path

from realitycheck import dataset as ds
from realitycheck.baselines import make_messages
from realitycheck.evaluate import read_jsonl, score_predictions

URL = "https://news.invalid/article-{}"

CLAIMS = [
    # case, family, split, claim, date, logic, atom, atom_text, edge_case
    ("C01", "F1", "dev", "Phone X lasts 40% longer than Phone W in video playback", "2026-05-01", "AND",
     "a1", "Phone X lasts 40% longer than Phone W in video playback", "direct comparable evidence"),
    ("C02", "F1", "dev", "Phone X lasts twice as long as Phone W in video playback", "2026-05-01", "",
     "a1", "Phone X lasts twice as long as Phone W in video playback", "40% vs 2x"),
    ("C03", "F2", "test", "Phone X is waterproof and costs under $500", "2026-05-01", "AND",
     "a1", "Phone X is waterproof", "partial conjunction"),
    ("C03", "F2", "test", "Phone X is waterproof and costs under $500", "2026-05-01", "AND",
     "a2", "Phone X costs under $500", "partial conjunction"),
]


def passages_for(case_id, n=3):
    types = ["independent_test", "reputable_news", "forum", "manufacturer", "government"]
    return [(case_id, f"p{i}", f"Invented passage {i} for {case_id}.", URL.format(f"{case_id}-{i}"),
             "2026-04-01", "Invented Publisher", types[(i - 1) % len(types)], f"g{i}") for i in range(1, n + 1)]


# Default labels: (relation, mismatch, decisive) per (case, atom, evidence); verdict per case.
LABELS = {
    ("C01", "a1", "p1"): ("SUPPORTS", "", "true"),
    ("C01", "a1", "p2"): ("RELATED_NOT_APPLICABLE", "condition", "false"),
    ("C01", "a1", "p3"): ("IRRELEVANT", "", "false"),
    ("C02", "a1", "p1"): ("REFUTES", "", "true"),
    ("C02", "a1", "p2"): ("RELATED_NOT_APPLICABLE", "condition;quantifier", "false"),
    ("C02", "a1", "p3"): ("IRRELEVANT", "", "false"),
    ("C03", "a1", "p1"): ("SUPPORTS", "", "false"),
    ("C03", "a1", "p2"): ("IRRELEVANT", "", "false"),
    ("C03", "a1", "p3"): ("IRRELEVANT", "", "false"),
    ("C03", "a2", "p1"): ("IRRELEVANT", "", "false"),
    ("C03", "a2", "p2"): ("RELATED_NOT_APPLICABLE", "time_period", "false"),
    ("C03", "a2", "p3"): ("IRRELEVANT", "", "false"),
}
VERDICTS = {"C01": "SUPPORTED", "C02": "REFUTED", "C03": "NEE"}


def read_rows(path, dict_reader=False):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh) if dict_reader else csv.reader(fh))


def write_rows(path, columns, rows):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(columns)
        writer.writerows(rows)


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.write_bundle()

    def tearDown(self):
        self.tmp.cleanup()

    def write_bundle(self, claims=None, passages=None):
        claims = CLAIMS if claims is None else claims
        if passages is None:
            passages = [p for cid in ("C01", "C02", "C03") for p in passages_for(cid)]
        write_rows(self.dir / "claims.csv", ds.CLAIM_COLUMNS,
                   [(c, f, s, t, d, "", lg, a, at, e) for c, f, s, t, d, lg, a, at, e in claims])
        write_rows(self.dir / "passages.csv", ds.PASSAGE_COLUMNS, passages)

    def bundle(self):
        return ds.load_bundle(self.dir, allow_placeholder_urls=True)

    def write_labels(self, name, annotator="ann1", labels=None, verdicts=None, drop=(), applicable=None):
        labels = {**LABELS, **(labels or {})}
        verdicts = {**VERDICTS, **(verdicts or {})}
        rows = []
        for key, (rel, mismatch, decisive) in labels.items():
            if key in drop:
                continue
            app = (applicable or {}).get(key, "")
            rows.append((*key, annotator, rel, app, mismatch, decisive, verdicts[key[0]], ""))
        path = self.dir / name
        write_rows(path, ds.LABEL_COLUMNS, rows)
        return path

    def labels(self, path):
        cases, report = self.bundle()
        self.assertEqual(report.errors, [])
        return ds.load_labels(path, cases)

    def assertError(self, report, fragment):
        self.assertTrue(any(fragment in e for e in report.errors), f"{fragment!r} not in {report.errors}")


class BundleTests(Fixture):
    def test_valid_bundle(self):
        cases, report = self.bundle()
        self.assertEqual(report.errors, [])
        self.assertEqual(list(cases), ["C01", "C02", "C03"])
        self.assertEqual(cases["C02"]["claim_logic"], "AND")  # blank defaults to AND
        self.assertEqual([a["id"] for a in cases["C03"]["atoms"]], ["a1", "a2"])
        self.assertEqual(len(ds.pair_keys(cases)), 12)

    def test_placeholder_urls_rejected_by_default(self):
        _, report = ds.load_bundle(self.dir)
        self.assertError(report, "placeholder domain")

    def test_real_looking_url_accepted(self):
        passages = [p for cid in ("C01", "C02", "C03") for p in passages_for(cid)]
        passages = [p[:3] + (f"https://www.nature.com/articles/{p[0]}{p[1]}",) + p[4:] for p in passages]
        self.write_bundle(passages=passages)
        _, report = ds.load_bundle(self.dir)
        self.assertEqual(report.errors, [])

    def test_family_cannot_span_splits(self):
        claims = list(CLAIMS)
        claims[1] = claims[1][:2] + ("test",) + claims[1][3:]
        self.write_bundle(claims=claims)
        self.assertError(self.bundle()[1], "family F1")

    def test_passage_count_enforced(self):
        passages = passages_for("C01", 2) + passages_for("C02") + passages_for("C03", 6)
        self.write_bundle(passages=passages)
        report = self.bundle()[1]
        self.assertError(report, "case C01: has 2 passages")
        self.assertError(report, "case C03: has 6 passages")

    def test_field_checks(self):
        passages = [p for cid in ("C01", "C02", "C03") for p in passages_for(cid)]
        passages[0] = passages[0][:4] + ("01/04/2026", "Pub", "blog", "")
        passages[1] = passages[1][:3] + ("ftp://x.org/a",) + passages[1][4:]
        self.write_bundle(passages=passages + [("C99",) + passages[2][1:]])
        report = self.bundle()[1]
        for fragment in ("evidence_pub_date must be YYYY-MM-DD", "source_type must be one of",
                         "source_group is missing", "must be an http(s) URL", "'C99' is not in claims.csv"):
            self.assertError(report, fragment)

    def test_inconsistent_claim_rows(self):
        claims = list(CLAIMS)
        claims[3] = claims[3][:3] + ("A different claim text",) + claims[3][4:]
        self.write_bundle(claims=claims)
        self.assertError(self.bundle()[1], "different values: claim_text")

    def test_unsupported_logic(self):
        claims = [CLAIMS[0][:5] + ("OR",) + CLAIMS[0][6:]] + CLAIMS[1:]
        self.write_bundle(claims=claims)
        self.assertError(self.bundle()[1], "claim_logic 'OR' is unsupported")

    def test_same_url_different_group(self):
        passages = [p for cid in ("C01", "C02", "C03") for p in passages_for(cid)]
        passages[1] = passages[1][:3] + (passages[0][3],) + passages[1][4:]
        self.write_bundle(passages=passages)
        self.assertError(self.bundle()[1], "share URL")

    def test_evidence_after_claim_warns(self):
        passages = [p for cid in ("C01", "C02", "C03") for p in passages_for(cid)]
        passages[0] = passages[0][:4] + ("2026-06-01",) + passages[0][5:]
        self.write_bundle(passages=passages)
        cases, report = self.bundle()
        self.assertEqual(report.errors, [])
        self.assertTrue(any("published after the claim" in w for w in report.warnings))

    def test_missing_column(self):
        write_rows(self.dir / "passages.csv", ds.PASSAGE_COLUMNS[:-1], [])
        self.assertError(self.bundle()[1], "missing required column(s): source_group")


class LabelTests(Fixture):
    def test_valid_labels(self):
        labels, report = self.labels(self.write_labels("a.csv"))
        self.assertEqual(report.errors, [])
        self.assertEqual(labels["annotator_id"], "ann1")
        self.assertEqual(labels["verdicts"], VERDICTS)
        pair = labels["pairs"][("C02", "a1", "p2")]
        self.assertEqual(pair["mismatch_type"], ["condition", "quantifier"])
        self.assertFalse(pair["applies"])

    def test_missing_pair(self):
        report = self.labels(self.write_labels("a.csv", drop={("C03", "a2", "p3")}))[1]
        self.assertError(report, "1 pair(s) unlabelled, e.g. C03/a2/p3")

    def test_applicable_must_match_relation(self):
        report = self.labels(self.write_labels("a.csv", applicable={("C01", "a1", "p2"): "true"}))[1]
        self.assertError(report, "contradicts relation RELATED_NOT_APPLICABLE")

    def test_related_not_applicable_needs_mismatch(self):
        report = self.labels(self.write_labels("a.csv", labels={
            ("C01", "a1", "p2"): ("RELATED_NOT_APPLICABLE", "", "false"),
            ("C01", "a1", "p3"): ("IRRELEVANT", "colour", "false"),
            ("C01", "a1", "p1"): ("SUPPORTS", "condition", "true")}))[1]
        self.assertError(report, "RELATED_NOT_APPLICABLE needs a mismatch_type")
        self.assertError(report, "unknown mismatch_type colour")
        self.assertError(report, "SUPPORTS cannot have a mismatch_type")

    def test_decisive_must_be_applicable_and_explicit(self):
        report = self.labels(self.write_labels("a.csv", labels={
            ("C01", "a1", "p3"): ("IRRELEVANT", "", "true"),
            ("C02", "a1", "p3"): ("IRRELEVANT", "", "")}))[1]
        self.assertError(report, "is_decisive=true on a IRRELEVANT pair")
        self.assertError(report, "is_decisive must be true/false")

    def test_verdict_consistency(self):
        report = self.labels(self.write_labels("a.csv", verdicts={"C01": "REFUTED", "C03": "SUPPORTED"}))[1]
        self.assertError(report, "case C01: REFUTED requires at least one REFUTES")
        self.assertError(report, "case C03: SUPPORTED requires a SUPPORTS passage for every atomic claim")
        self.assertError(report, "case C03: SUPPORTED needs at least one is_decisive")

    def test_conflicting_requires_same_atom(self):
        report = self.labels(self.write_labels("a.csv", verdicts={"C03": "CONFLICTING"}, labels={
            ("C03", "a2", "p3"): ("REFUTES", "", "true")}))[1]
        self.assertError(report, "CONFLICTING requires SUPPORTS and REFUTES on the same atomic claim")

    def test_verdict_must_be_constant_per_case(self):
        path = self.write_labels("a.csv")
        rows = read_rows(path)
        rows[2][8] = "NEE"  # second row of C01
        write_rows(path, rows[0], rows[1:])
        self.assertError(self.labels(path)[1], "different claim_verdict values")

    def test_one_annotator_per_sheet(self):
        path = self.write_labels("a.csv")
        rows = read_rows(path)
        rows[5][3] = "ann2"
        write_rows(path, rows[0], rows[1:])
        self.assertError(self.labels(path)[1], "one annotator's labels")


class SheetAgreementBuildTests(Fixture):
    def test_blank_sheet_covers_every_pair(self):
        cases, _ = self.bundle()
        out = self.dir / "blank.csv"
        self.assertEqual(ds.make_sheet(cases, out, "ann1"), 12)
        rows = read_rows(out, dict_reader=True)
        self.assertEqual([(r["case_id"], r["atomic_id"], r["evidence_id"]) for r in rows], ds.pair_keys(cases))
        self.assertTrue(all(r["relation"] == "" and r["claim_verdict"] == "" for r in rows))
        self.assertEqual(rows[0]["evidence_text"], "Invented passage 1 for C01.")
        with self.assertRaises(FileExistsError):
            ds.make_sheet(cases, out, "ann1")

    def test_identical_annotators_have_perfect_agreement(self):
        cases, _ = self.bundle()
        a, _ = ds.load_labels(self.write_labels("a.csv", "ann1"), cases)
        b, _ = ds.load_labels(self.write_labels("b.csv", "ann2"), cases)
        result = ds.agreement(cases, a, b)
        self.assertAlmostEqual(result["verdict"]["kappa"], 1.0)
        self.assertAlmostEqual(result["relation"]["kappa"], 1.0)
        self.assertEqual(result["disagreements"], {"verdict": [], "relation": []})
        with self.assertRaises(ValueError):
            ds.agreement(cases, a, a)

    def test_disagreement_flows_through_adjudication_to_gold(self):
        cases, _ = self.bundle()
        a, _ = ds.load_labels(self.write_labels("a.csv", "ann1"), cases)
        b, rep = ds.load_labels(self.write_labels("b.csv", "ann2", verdicts={"C01": "NEE"}, labels={
            ("C01", "a1", "p1"): ("RELATED_NOT_APPLICABLE", "condition", "false")}), cases)
        self.assertEqual(rep.errors, [])
        result = ds.agreement(cases, a, b)
        self.assertLess(result["verdict"]["kappa"], 1.0)
        self.assertEqual(result["disagreements"]["verdict"], [{"case_id": "C01", "a": "SUPPORTED", "b": "NEE"}])
        self.assertEqual(len(result["disagreements"]["relation"]), 1)

        adj = self.dir / "adjudicated.csv"
        self.assertEqual(ds.write_adjudication_sheet(cases, a, b, adj), 3)  # all C01 rows (verdict differs)
        _, report = ds.load_labels(adj, cases)
        self.assertError(report, "relation must be one of")  # unresolved blank
        self.assertError(report, "claim_verdict must be one of")

        rows = read_rows(adj, dict_reader=True)
        for row in rows:
            if row["case_id"] == "C01":
                row["claim_verdict"] = "SUPPORTED"
            if (row["case_id"], row["evidence_id"]) == ("C01", "p1"):
                row.update(relation="SUPPORTS", mismatch_type="", is_decisive="true")
        write_rows(adj, rows[0].keys(), [r.values() for r in rows])
        labels, report = ds.load_labels(adj, cases)
        self.assertEqual(report.errors, [])
        self.assertEqual(labels["annotator_id"], ds.ADJUDICATED_ID)

        gold = ds.build_gold(cases, labels)
        self.assertEqual([g["gold_verdict"] for g in gold], ["SUPPORTED", "REFUTED", "NEE"])
        self.assertEqual(gold[0]["decisive_evidence_ids"], ["p1"])
        self.assertEqual(gold[2]["split"], "test")

        # The gold format plugs into the existing B1 prompt builder without leaking labels...
        user = make_messages(gold[0], "b1")[1]["content"]
        self.assertIn("Invented passage 1 for C01.", user)
        for leaked in ("gold", "RELATED_NOT_APPLICABLE", "is_decisive", "news.invalid"):
            self.assertNotIn(leaked, user)
        # ...and into the existing evaluator.
        preds = [{"id": g["id"], "label": g["gold_verdict"]} for g in gold]
        self.assertEqual(score_predictions(gold, preds)["accuracy"], 1.0)


class CliTests(Fixture):
    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            try:
                ds.main(["--bundle", str(self.dir), "--allow-placeholder-urls", *args])
                code = 0
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue()

    def test_end_to_end(self):
        self.assertEqual(self.run_cli("sheet", "--annotator", "ann1", "--output", str(self.dir / "s.csv"))[0], 0)
        self.assertEqual(self.run_cli("validate", "--labels", str(self.dir / "s.csv"))[0], 1)  # blank sheet
        a, b = self.write_labels("a.csv", "ann1"), self.write_labels("b.csv", "ann2")
        code, out = self.run_cli("validate", "--labels", str(a))
        self.assertEqual(code, 0)
        self.assertIn('"SUPPORTED": 1', out)
        code, out = self.run_cli("agreement", "--a", str(a), "--b", str(b),
                                 "--report", str(self.dir / "agree.json"),
                                 "--adjudication-sheet", str(self.dir / "adj.csv"))
        self.assertEqual(code, 0, out)
        self.assertIn("kappa=1.000", out)
        self.assertEqual(json.loads((self.dir / "agree.json").read_text())["verdict"]["n"], 3)
        gold = self.dir / "gold.jsonl"
        self.assertEqual(self.run_cli("build", "--labels", str(self.dir / "adj.csv"), "--output", str(gold))[0], 0)
        self.assertEqual(len(list(read_jsonl(gold))), 3)
        self.assertEqual(self.run_cli("build", "--labels", str(self.dir / "adj.csv"), "--output", str(gold))[0],
                         f"{gold} exists; pass --overwrite to replace it")

    def test_invalid_bundle_exits_nonzero(self):
        (self.dir / "passages.csv").write_text("case_id\n", encoding="utf-8")
        self.assertEqual(self.run_cli("validate")[0], 1)


if __name__ == "__main__":
    unittest.main()
