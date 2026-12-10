# Outstanding validation issue: extractor claim-structure breaches

**Status:** corrected offline on 10 December 2026 (`pipeline/extract.py`, test `test_invalid_claim_structures_are_rejected_before_verification`); not yet validated live. Recorded from validation run `edeee43a`.

## Observed

The validation run produced 99 claims and 126 links. Two kinds of claim broke the extractor rules:

| Breach | Claims | Links | Outcome |
|---|---|---|---|
| A claim cites passages of several documents | 7 | 23 | 22 rejected, 1 verified |
| Claim text quotes request labels ("D1 is titled…", "D4 is titled…") | 4 | 4 | 4 rejected; each label pointed to the wrong document |

Most of the cross-document claims are limitation statements, for example "the supplied passages do not establish any drought indicator…".

Verification caught every breach, so nothing invalid reached the report. The cost is wasted verification: about a fifth of the links, a comparable share of verifier spend, and some real findings lost with the rejected claims.

## Correction (implemented offline)

Clearly invalid claim structures should be detected in code before paid verification, with no additional model stage. Candidates:
- a claim whose evidence spans more than one document version;
- claim text that contains a request label, matched against the labels actually issued in that request (D*n*, P*n*, C*n*, E*n*, S*n*).

A detected claim is recorded as a rejected extraction result, with its reason, and never sent to the verifier. The passages it cited stay settled as they are, so historical records are not rewritten.

Whether to also re-ask the extractor within its existing validation retry is a separate decision.
