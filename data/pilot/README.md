# Pilot evaluation set (20 cases)

**Status:** bundles not yet curated. The CSVs in this folder contain headers only.

Workflow and column definitions: [docs/PILOT_WORKFLOW.md](../../docs/PILOT_WORKFLOW.md).
Labelling rules: [docs/ANNOTATION_GUIDELINES.md](../../docs/ANNOTATION_GUIDELINES.md).

Fill in each section below before committing `pilot_gold.jsonl`.

## Origin and selection

- Where the claims came from (outlets, product pages, existing datasets such as AVeriTeC) and why each one was chosen:
- How passages were found and excerpted:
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
