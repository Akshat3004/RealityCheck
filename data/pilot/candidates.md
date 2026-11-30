# Pilot curation log (2026-11-30)

The 20 pilot bundles are in `claims.csv` and `passages.csv`. This file records how they were built. It contains **no expected verdicts**; the curator's coverage hypotheses are in gitignored `data/private/curator_expectations.md`, and annotators should not open that file before labelling.

## How passages were collected

- Each passage is **copied from the fetched page**, joined with `...` where text was skipped. Table rows and spec-sheet lines are condensed and marked as such in `curation_note`.
- Search-result summaries were used only to find pages, **never as passage text**.
- `source_group` ties together articles that restate the same origin:
  - `apple-*`: Apple plus MacRumors, iMore and 9to5Mac restating Apple
  - `tomsguide-iphone16-test`: Laptop Mag, iDrop News and 9to5Mac reporting Tom's Guide's test
  - `mrwhosetheboss-2024-09`: BGR and Notebookcheck reporting the same YouTube test
  - `dxomark-s24ultra`: DXOMARK plus Notebookcheck's report of it
- Claims are curator-written and grounded in the sources, so `claim_date` is the curation date (2026-11-30). All evidence predates it.

## Dates to double-check

| Passage source | Issue |
|---|---|
| Apple support spec pages (121032, 121554) | Page undated; launch or announcement date used |
| Notebookcheck Pixel 9 Pro review | Date taken from rating badge "12/02/2024" |
| Notebookcheck MacBook Air M3 review | Date taken from ambiguous badge "03/07/2024" |
| Beebom M3 benchmarks | Only an "Updated 2025-10-15" date shown |
| iMore | Only a "last updated" date shown |

## Dropped from the first shortlist (source not readable)

| Claim idea | Reason |
|---|---|
| Pixel 9 lasts "up to 100 hours" (Extreme Battery Saver) | Google Store pages returned no text; PhoneArena blocked (403) |
| S24 Ultra beats iPhone 16 Pro Max in gaming | PhoneArena blocked (403) |
| Tom's Guide 3-run average (17:35) for the iPhone 16 Pro Max | Tom's Guide article bodies not returned; the figure appears in no readable source |
| Pixel 9 Pro XL distractor (Android Authority) | Blocked (403) |
| M4 Pro is "the longest-lasting laptop Tom's Guide has tested" | Tom's Guide body not returned |

Tom's Guide's own pages could not be read, so its iPhone 16 results enter only through the outlets that reprinted them. Where those outlets disagree (iPhone 15 Pro: 10:53 vs 10:21), that disagreement is kept as case P04.

## Open questions for the team

1. Is one domain acceptable, or should 4–5 cases be swapped for AVeriTeC claims (CC BY-NC 4.0)?
2. Is manufacturer-only support enough for SUPPORTED? This needs a guideline ruling.
3. When outlets report the same test with different numbers (P04), is that CONFLICTING, or NEE with a source-quality note?
4. Who are the two independent annotators and who adjudicates?
