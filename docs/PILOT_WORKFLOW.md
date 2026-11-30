# Pilot dataset workflow (issue #2)

This guide covers building the 20-case pilot, from evidence bundles to the gold JSONL that the baselines and evaluator read. The tooling lives in `realitycheck/dataset.py` and uses only the standard library. Labelling rules are in [ANNOTATION_GUIDELINES.md](ANNOTATION_GUIDELINES.md).

```text
data/pilot/claims.csv ─┐
data/pilot/passages.csv┴─► sheet ─► ann A sheet ─┐
                           sheet ─► ann B sheet ─┴─► agreement ─► kappa report
                                                               └► adjudication sheet ─► build ─► gold JSONL
```

The validator catches structural and consistency errors. It cannot tell you whether a label is correct; that is what independent annotation and adjudication are for.

## 1. Curate the evidence bundles

Fill the two CSVs in `data/pilot/` (open them in a spreadsheet and export as CSV, UTF-8).

**`claims.csv`** has one row per **atomic claim**. A claim with two conjuncts gets two rows, and the claim-level fields must be identical on both.

| Column | Rule |
|---|---|
| `case_id` | Stable ID, e.g. `P001`. Never reuse or renumber. |
| `claim_family_id` | Shared by a claim and all its variants (condition-swapped, product-swapped, …). |
| `split` | `dev` or `test`. A family must stay inside one split. |
| `claim_text` | Claim as written in the source. |
| `claim_date` | `YYYY-MM-DD` when the claim was made. Leaving it blank gives a warning and skips temporal checks. |
| `claim_source_url` | Optional. Where the claim came from. |
| `claim_logic` | `AND` or blank. OR and negated quantifiers are out of scope. |
| `atomic_id`, `atomic_text` | Atomic proposition, e.g. `a1`. Fix atoms **before** annotation so both annotators label the same pairs. |
| `edge_case` | Short tag, e.g. `condition mismatch`, `predecessor model`, `up to vs typical`, `press-release echo`. |

**`passages.csv`** has one row per passage. Every case needs **3–5** passages.

| Column | Rule |
|---|---|
| `case_id`, `evidence_id` | `evidence_id` is unique within the case, e.g. `p1`. |
| `evidence_text` | The fixed excerpt the models will see. Keep it short; quote, don't paraphrase. |
| `evidence_source_url` | A real http(s) URL. Placeholder domains (`example.com`, `.invalid`, …) are rejected. |
| `evidence_pub_date` | `YYYY-MM-DD`. A date after the claim date gives a warning; document why the passage is still valid. |
| `publisher` | Author or outlet. Blank gives a warning. |
| `source_type` | One of `peer_reviewed`, `independent_test`, `government`, `reputable_news`, `manufacturer`, `forum`, `unknown`. |
| `source_group` | Origin group. Articles echoing the same press release share one group. |

Check the bundle as you go:

```bash
python -m realitycheck.dataset validate
```

The command prints errors, warnings and a summary: case count, splits, edge-case tags and source types.

## 2. Make one labelling sheet per annotator

```bash
python -m realitycheck.dataset sheet --annotator jane   --output data/private/annotations/jane.csv
python -m realitycheck.dataset sheet --annotator akshat --output data/private/annotations/akshat.csv
```

Each sheet has one row per (case, atom, passage) pair. The `claim_text`, `atomic_text` and `evidence_text` columns are reading aids and are ignored when the sheet is loaded. `data/private/` is gitignored, so independent sheets are never pushed by accident.

## 3. Label independently

Annotate without seeing the other annotator's sheet or any model prediction. Fill in:

| Column | Values |
|---|---|
| `relation` | `SUPPORTS`, `REFUTES`, `RELATED_NOT_APPLICABLE`, `IRRELEVANT` |
| `applicable` | Optional. If filled, must be `true` exactly for SUPPORTS/REFUTES. |
| `mismatch_type` | Required for `RELATED_NOT_APPLICABLE`; must be empty for SUPPORTS/REFUTES. One or more of `entity`, `version`, `metric`, `comparison_baseline`, `condition`, `quantifier`, `quantity`, `time_period`, `other`, separated by `;`. |
| `is_decisive` | `true`/`false`, always filled. Only applicable passages can be decisive. |
| `claim_verdict` | `SUPPORTED`, `REFUTED`, `CONFLICTING`, `NEE`. Use the same value on every row of a case. |
| `annotator_notes` | Free text: reasoning, especially credibility trade-offs. |

```bash
python -m realitycheck.dataset validate --labels data/private/annotations/jane.csv
```

Besides vocabulary and completeness, the validator checks each verdict against the pair labels:

- **SUPPORTED:** every atom needs a SUPPORTS passage.
- **REFUTED:** needs a REFUTES passage.
- **CONFLICTING:** needs SUPPORTS and REFUTES on the *same* atom.
- **Any verdict other than NEE:** needs at least one decisive passage.

Unusual but allowed combinations produce warnings, such as SUPPORTED despite a REFUTES passage. Explain those in the notes.

## 4. Measure agreement before adjudication

```bash
python -m realitycheck.dataset agreement \
    --a data/private/annotations/jane.csv --b data/private/annotations/akshat.csv \
    --report outputs/pilot_agreement.json \
    --adjudication-sheet data/private/annotations/adjudicated.csv
```

This prints Cohen's kappa for the claim verdict, the pair relation and applicability, and flags any below the 0.60 target. The JSON report lists every disagreement and the annotator-vs-annotator confusion matrices. **Record these numbers in the milestone report before adjudicating.**

## 5. Adjudicate

The third team member opens the adjudication sheet. Fields both annotators agreed on are pre-filled, and every disagreement is **blank**, with the two original answers shown in the `*_a` / `*_b` columns. Filter on `needs_review = yes`, fill in the blanks, and explain each decision in `annotator_notes`. Validation fails until every blank is resolved:

```bash
python -m realitycheck.dataset validate --labels data/private/annotations/adjudicated.csv
```

## 6. Build the gold file

```bash
python -m realitycheck.dataset build \
    --labels data/private/annotations/adjudicated.csv --output data/pilot/pilot_gold.jsonl
```

Each line contains `id`, `claim`, `atoms`, `evidence` (with provenance), `gold_pairs`, `gold_verdict`, `decisive_evidence_ids`, `split` and `claim_family_id`. It plugs directly into the existing tools:

```bash
python -m realitycheck.baselines --mode b1 --input data/pilot/pilot_gold.jsonl --output outputs/b1_pilot.jsonl
python eval_predictions.py data/pilot/pilot_gold.jsonl outputs/b1_pilot.jsonl
```

The B1 prompt only reads `claim` and each passage's `id` and `text`, so gold labels never reach the model. Thresholds and prompts may be tuned on `split == "dev"` cases only.

## What gets committed

| File | Commit? |
|---|---|
| `data/pilot/claims.csv`, `passages.csv` | Yes, once excerpts are short enough to redistribute. |
| `data/private/annotations/*` (independent and adjudicated sheets) | No. Gitignored. |
| `data/pilot/pilot_gold.jsonl` | Yes, together with `data/pilot/README.md` describing origin, selection, licence and adjudication. |
| `outputs/*` (agreement report, model predictions) | No. Quote the numbers in the report instead. |
