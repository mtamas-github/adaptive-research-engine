# Research-quality proposals (after Phase 5 review)

**Status:** Approved and implemented offline (plan §18), except the "further verified details" section, which was not built. | **Date:** 4 December 2026

Controller acceptance is separate from research quality. Each proposal stays inside the existing stage contracts:

- no new agent or stage;
- no new model call per round;
- no change to the agent output schemas.

The changes are instructions, selection rules in code, and how the output is organised. Each problem's diagnosis is drawn from the Phase 5 runs' own records (`docs/acceptance/reports/`).

## 1. Discovery repeats researched subjects instead of unresolved criteria

**What the records show:**
- **M3 attempt 4:** 21 of 24 searches were in Hungarian, and most targeted KSH crop tables that were already retained. No search reached `odp.met.hu` or `drought.emergency.copernicus.eu`, although both are permitted publishers.
- **Financing:** most searches went to provider sites that are refused (MFB, KAVOSZ, AVHGA, OTP), round after round.

**Causes in the code:**
- **Only the first criteria's searches run.** `unattempted()` keeps the first `queries_per_round` (6) proposed searches in list order. The assessor returns up to three per criterion, in criterion order, so each round mostly runs c1's and c2's searches, and later criteria rarely get one.
- **Partial criteria crowd out unanswered ones.** A partial criterion proposes searches exactly like an unanswered one, so already-researched subjects keep their share.
- **The assessor planned without discovery results.** During both runs it saw only verified evidence. It did not see which publishers had yielded nothing or which hosts were refused. The discovery summary added afterwards (`b8aad0d`) now supplies this, but it has not been tested live yet.

**Proposals:**
- **Selection rule, in code (`unattempted`):**
  - Take searches round-robin across criteria: one per criterion before any criterion gets a second.
  - Order unanswered criteria before partial ones.
  - Alternate the required languages within each pass.
  - Drop a proposed search aimed (by `site:`) at a host the policy refuses.
- **Selection rule, in code (`_select`):** among candidates of equal rank, prefer a permitted publisher with no retained documents.
- **Assessor instruction:** for each unresolved gap, name the permitted publisher most likely to hold the original, and search it by name or `site:`. If the discovery summary shows that a permitted publisher has yielded no documents yet, target it before searching a publisher that has already yielded some.
- **Expected effect:** M3's drought and meteorological criteria get searches every round; financing stops spending searches on refused provider sites and tries the permitted publishers (Magyar Közlöny, MNB, the Commission, EUR-Lex) instead.

## 2. Verification accepts supported but irrelevant or outdated material

**What the records show:**
- **Financing:** the run verified Eximbank tied-aid claims for the Republic of Chad, an agricultural degree curriculum, and conditions from a 2001 decree.
- **Why the verifier passed them:** each claim is faithfully stated in its passage, which is all the verifier checks. Its `jurisdiction_matches`, `scope_matches` and `time_matches` fields compare the claim with the passage, not with the question.

**Causes:**
- **The extractor doesn't know the question or the date.** Its request carries only the criteria and the passages: no question, no jurisdiction, no as-of date. So it pulls every agriculture-related claim from multi-topic documents such as the official gazette issues.
- **The claim fields that could filter are never used.** `applicable_jurisdictions` and `time_period` are extracted and stored, but nothing filters on them and neither the assessor nor the writer receives them.

**Proposals:**
- **Extractor request:** add the question, the jurisdiction and the as-of date (the run's start date).
- **Extractor instruction:**
  - Extract a claim only when it answers a criterion for this question and jurisdiction.
  - In documents that cover many subjects (gazettes, compilations), ignore acts and sections on other subjects.
  - Always fill `time_period` when the passage dates the claim.
- **Extractor instruction, continued:** a claim must concern the question's subject within its jurisdiction, not merely mention the jurisdiction.
  - A jurisdiction filter in code would not catch these cases. The claims about Chad are stored with the jurisdiction "Hungary, Republic of Chad", and the curriculum is a Hungarian document. Relevance has to come from the extractor's instruction and the question it is given.
- **Selection rule, in code:** none for relevance. The verifier is unchanged: it stays a faithfulness check.
- **Currency, in code and instructions:**
  - Pass `time_period` with each evidence item to the assessor and the writer.
  - Tell both to treat a claim whose period ended before the as-of date as historical, and to say so.
  - This changes what is reported, not what is verified, so outdated originals stay as evidence for the history.

## 3. The writer's material conditions are missing from the report

**What the records show:**
- **Financing:** the writer did state the 31 December 2026 contract window for dairy-processing loans. It also labelled the 2001 and 2020 schemes as historical and flagged what remained unestablished. It put all of this in each statement's `qualifications` field: 14 of 14 statements had qualifications.
- **M3:** all 23 statements had qualifications.
- **Where it was lost:** `write.render` prints only each statement's text and citations. It drops every qualification, and it also drops the writer's section titles (for financing, for example, "Recent subsidised working-capital programmes" and "Historical public loan and guarantee schemes").

**Proposals (output organisation only):**
- **Render what the writer already produced:**
  - Use the writer's section titles as headings, so the report is organised by programme or dataset rather than as one flat list. This gives the product-by-product structure the financing checklist asks for.
  - Print each statement's qualifications under it.
- **Give the writer what it needs to state conditions:** pass `time_period`, `units` and `applicable_jurisdictions` with each claim, so dates, deadlines and units reach it as data, not only inside the claim text.
- **Writer instruction:**
  - State dates, deadlines, amounts, rates and eligibility conditions in the statement text itself, not only as qualifications.
  - Keep Hungarian programme names first, with an English gloss.
  - Say that source links are added by the report, so the writer stops writing that "no URLs are supplied".
- **Completeness rule, in code:**
  - After writing, list each verified claim that no statement cites and whose `time_period` or `units` is set.
  - Add them to the report as a short "Further verified details" section, stated verbatim with citations, with no extra model call.
  - That way a material condition cannot vanish silently.

## Order and verification

1. **Problem 3 first.** It is a rendering defect with a large effect, and it can be checked offline by re-rendering the two Phase 5 runs from their stored writer output, with no paid call.
2. **Then problems 2 and 1.** Each gets scenario tests with boundary fakes:
   - The extractor request carries the question, the jurisdiction and the as-of date. Whether the extractor then skips off-subject claims can only be judged in a live run.
   - A 2001 claim is reported as historical.
   - A round runs searches for every open criterion before a second search for any criterion.
3. **A live check needs separate approval.** Only then should a paid run test the effect on research quality.
