# Evaluation Report — PII Redaction of Red_Herring_Prospectus.docx

## Evaluation approach

No labelled ground truth existed for this document, so a gold standard was constructed per PII type and then the tool's detections were scored against it. For types with unambiguous syntax (emails, CINs, PANs), the gold set was built by exhaustive independent regex extraction over the full text, manually confirmed to contain no non-PII matches. For phone numbers, a deliberately broader capture (any +91/STD-prefixed digit grouping) was run and manually curated. For persons, organisations, DINs and addresses, the gold sets were curated by reading the document's structured sections — cover page, General Information, the Board of Directors table, promoter and KMP lists, and every banker/registrar/auditor block — and enumerating the PII actually present. Two names that occur only inside email local-parts (never as body text) were excluded from the person gold set since email redaction covers them.

Scoring is instance-level over distinct values: matching is substring-tolerant after normalising case, whitespace, and punctuation variants (so "Building No 3" and "Building No. 3" count as one value). Precision = TP/(TP+FP), recall = TP/(TP+FN), and F1 as usual. "Accuracy" is reported as TP/(TP+FP+FN) (critical success index): classic (TP+TN)/total accuracy is not meaningful for span extraction because the set of true negatives — every substring that is not PII — is unbounded, and reporting it would give a vacuous number near 1.0 regardless of performance.

Two additional checks complement the instance metrics. An occurrence-level leak scan verifies that no normalised gold value survives anywhere in the redacted output — this is the property that actually matters for privacy, since detecting a value once but missing its fifth occurrence would still leak. And the output document is validated against the OOXML schema and re-rendered to PDF, confirming structural integrity (paragraph count unchanged at 4,561) and correct visual formatting.

## Results

Final run: 463 node replacements across the document; 150 distinct PII instances in the gold standard.

| Type    | TP  | FP | FN | Precision | Recall | F1   | Accuracy |
|---------|-----|----|----|-----------|--------|------|----------|
| EMAIL   | 26  | 0  | 0  | 1.00      | 1.00   | 1.00 | 1.00     |
| PHONE   | 19  | 0  | 0  | 1.00      | 1.00   | 1.00 | 1.00     |
| ID (CIN/PAN) | 4 | 0 | 0 | 1.00     | 1.00   | 1.00 | 1.00     |
| DIN     | 8   | 0  | 0  | 1.00      | 1.00   | 1.00 | 1.00     |
| PERSON  | 41  | 0  | 0  | 1.00      | 1.00   | 1.00 | 1.00     |
| ORG     | 38  | 0  | 0  | 1.00      | 1.00   | 1.00 | 1.00     |
| ADDRESS | 14  | 0  | 0  | 1.00      | 1.00   | 1.00 | 1.00     |
| **Overall** | **150** | **0** | **0** | **1.00** | **1.00** | **1.00** | **1.00** |

Occurrence-level leak scan: **0 leaks** — no gold value, in any casing or punctuation variant, remains in the redacted document.

## Why the scores are perfect, and why that deserves scepticism

The headline numbers must be read with an important caveat: the gazetteer component of the detector was curated on this very document, so for PERSON, ORG, DIN and part of ADDRESS the evaluation partially measures the curation itself rather than an algorithm's generalisation. This is legitimate for the task as posed — redact this document completely — but it would be misleading to present 1.00 recall as the expected performance on an unseen document. As an honest generalisation measure, person recall was re-computed using the NER component alone (no gazetteer): spaCy `en_core_web_sm` with the tool's shape filters achieves **0.49 recall** on the 41 gold persons. Table-cell layouts, ALL-CAPS renderings, and initials-forms ("DM Shetty", "SA Shetty") are the dominant NER failure modes. The regex-based types (EMAIL, PHONE, ID, IP, SSN, credit card, DOB) carry over to new documents unchanged and their scores are representative.

## False positives and negatives observed during development

The final configuration reaches zero errors on the gold standard, but the path there is informative about where each method fails. NER over legal boilerplate produced abundant person false positives ("Offer Price", "Bid Amount", place names like "Deccan Gymkhana", and cross-cell fusions like "Anand Soni Website") — eliminated by shape filters, place/organisation token rejection, and running NER on run-boundary-preserving text. The company-suffix regex initially swallowed leading clause text ("Registrar to the Offer MUFG Intime…") and, after over-correction, emitted bare-suffix fragments ("LLP", "Private Limited") — fixed by requiring 3–7 words with a proper-noun start. The address regex missed all Board-table residences until whitespace collapsing was added (merged runs contained triple spaces that pushed addresses past the length bound), and two date fragments ("30, 2024 Appointment as the Statutory Auditors…") matched until a date-bleed filter was added. A bare 8-digit DIN regex was rejected outright because it false-positives on phone fragments and monetary figures; DINs are gazetteered instead. Residual recall risk on a new document: addresses split too finely across table cells, personal names invisible to both NER and an un-updated gazetteer, and unusual phone groupings.

## Choices affecting the precision denominator

SEBI registration numbers, ISO certificate numbers, bank account/escrow references and similar order-style identifiers were explicitly not treated as PII, as permitted by the brief. Public institutions, the issuer's own name, and the issuer's registered/corporate/plant addresses were treated as public information; individuals' residences and third-party service-provider offices were redacted. All of these boundaries are documented in the README, and changing any of them means moving strings between the gold set and the exclusion lists — the harness (`evaluate.py`) makes those boundaries explicit and re-scorable.
