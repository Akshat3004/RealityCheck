# Pilot evaluation set (20 cases)

**Status:** 20 draft bundles curated on 2026-11-30 (`claims.csv`, `passages.csv`); not yet annotated. See [candidates.md](candidates.md) for the curation log.

Workflow and column definitions: [docs/PILOT_WORKFLOW.md](../../docs/PILOT_WORKFLOW.md).
Labelling rules: [docs/ANNOTATION_GUIDELINES.md](../../docs/ANNOTATION_GUIDELINES.md).

Fill in each section below before committing `pilot_gold.jsonl`.

## Origin and selection

- Where the claims came from: curator-written claims about 2023–2024 phone and laptop battery and performance, grounded in manufacturer spec pages, independent lab tests (Laptop Mag, DXOMARK, Notebookcheck, Beebom) and news reports of YouTube tests (Mrwhosetheboss, PhoneBuff).
- How passages were found and excerpted: web search to find candidate pages, then the pages themselves were fetched and short passages copied out. See candidates.md.
- Edge cases targeted, and how many cases cover each:

## Licence and redistribution

- Passage excerpts are short quotations for research; full articles are not redistributed.
- Licence of any reused dataset:

## Annotation

- Annotators (independent): TBD
- Adjudicator: TBD
- Guideline version used:
- Pre-adjudication Cohen's kappa (verdict / relation / applicable):
- Guideline changes made after the pilot:

## Splits

- `dev` / `test` counts:
- Families never cross splits (enforced by `python -m realitycheck.dataset validate`).
