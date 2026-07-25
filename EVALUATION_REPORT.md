# Evaluation Strategy & Metrics

This doc explains how I evaluated the redaction run on `Red_Herring_Prospectus.docx` - how the ground truth was built, how detections were scored, what the numbers came out to, and where the numbers should be taken with a grain of salt. The scoring code is in `evaluate.py` so everything here is reproducible, not just claimed.

## The problem: no ground truth exists

To compute precision and recall you need a definitive list of what PII is actually in the document, and nobody hands you that. So the first job of the evaluation was building a gold standard. The one rule I followed: the gold sets have to be built *independently* of the tool's own detection logic. If I built the gold set by running my own detectors, I'd just be grading the tool against itself and everything would trivially be 100%.

I used a different method per PII type, depending on how ambiguous the type is:

**Types with unambiguous syntax (emails, CIN, PAN).** For these, a plain exhaustive regex sweep over the full document text IS reliable ground truth - email syntax is email syntax. I ran the sweep, eyeballed the results to confirm there was no junk in them, and that's the gold set. 26 emails, 4 CIN/PAN identifiers.

**Phone numbers.** Trickier, because digit strings are everywhere in a financial document. My approach was to cast a deliberately *wider* net than the tool itself uses (any +91 / STD-code prefixed digit grouping) and then manually clean the results. Worth admitting: my first version of this over-captured fiscal year ranges like "2022-2023" and counted them as "phones the tool missed", which made the tool look worse than it was. The lesson from that is in the strategy now - a sloppy gold set produces wrong conclusions about the tool, in either direction. After tightening the capture to require a real phone lead-in, the gold set is 19 distinct numbers, each one manually confirmed to be an actual phone/fax number in the document.

**Names, companies, DINs, addresses.** No regex gives you ground truth for "every person named in this document", so these were built by manually reading the structured sections - the cover page, the General Information section, the full Board of Directors table (names, DINs, home addresses), the promoter and KMP lists, and every banker/registrar/auditor contact block. This gave 41 people, 38 private entities, 8 DINs and 14 in-scope addresses.

Two curation decisions worth calling out because they moved items in or out of the gold sets. First, two banker contacts (Parag Pansare, Sheetal Parab) appear *only* inside their email addresses, never as names in the body text - so they're not in the PERSON gold set, since the email redaction is what covers them and there is literally no name-string in the document to detect. Second, the gold sets encode the scope policy: the ADDRESS gold contains director residences and third-party offices but deliberately excludes the issuer's own registered office and plants, which I treat as public (a prospectus is supposed to tell you where the company is). If a reviewer disagrees with any of these lines, the fix is moving a string between two sets in `evaluate.py` and re-running - the policy is in code, not buried in prose.

## How detections get matched against gold

Detections come from `redaction_map.json` (the distinct originals the tool found, with types). Matching against gold is substring-tolerant after normalisation: lowercase everything, strip dots/commas/dashes, collapse whitespace, and join spaced digit groups so "400 051" equals "400051". A detection counts as a hit if it contains a gold entry or vice versa after normalising.

The normalisation matters more than it sounds. The same real-world value shows up in this document with cosmetic variation - the registrar's office address appears three times with slightly different punctuation ("Building No 3" vs "Building No. 3"), and the same phone number appears both as "40094400" and "4009 4400". Without normalisation those get counted as separate hits and misses and the numbers stop meaning anything.

## The metrics

Per type, I count TP / FP / FN over distinct values and report:

- precision = TP / (TP + FP) - of what got redacted, how much was actually PII
- recall = TP / (TP + FN) - of the PII that exists, how much got caught
- F1 - harmonic mean of the two
- accuracy = TP / (TP + FP + FN)

That accuracy definition needs a sentence of defense since the assignment asks for "accuracy" specifically. Classic accuracy is (TP+TN)/total, which needs a count of true negatives - and for span extraction the true negatives are "every substring of the document that isn't PII", which is unbounded. Include them and you get a number like 0.9999 no matter how bad the tool is. So I report the standard alternative for this situation, TP/(TP+FP+FN) (aka critical success index / Jaccard), and say so rather than quietly picking whichever formula looks best.

## Results

Final run: 463 node replacements in the document, 150 distinct gold instances.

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

## The leak check (the metric that actually matters for privacy)

Instance-level detection isn't the whole story. If a name occurs 40 times and the tool replaces 39 of them, instance-level scoring says "detected" while the redacted file still leaks. So on top of the table above I ran an occurrence-level scan: normalise the entire redacted document the same way as the matcher, and check whether *any* gold value still appears *anywhere*, in any casing or punctuation variant.

Result: **0 leaks.** And this check earned its keep - an earlier run showed 8 surviving ORG occurrences, which turned out to be the ALL-CAPS family trust names on the cover page ("MAKALU FAMILY TRUST") slipping past case-sensitive org matching. That was a real bug the instance-level table did not show, fixed by making org replacement case-insensitive, same as names.

I also validated the output docx against the OOXML schema and re-rendered it to PDF: paragraph count unchanged (4,561), formatting intact.

## Why you should be skeptical of the 1.00s (I am)

A wall of perfect scores should raise eyebrows, so let me say plainly what they do and don't mean. The detector includes a gazetteer of people/entities/DINs that I curated *from this same document*. So for PERSON, ORG, DIN and partly ADDRESS, the evaluation is partly measuring my curation, not an algorithm's ability to generalise. That's legitimate for the task as given - "redact this document, completely" - but presenting 1.00 recall as expected performance on an unseen document would be misleading.

To put an honest number on generalisation, I re-scored person detection using only the NER component with the gazetteer switched off: spaCy `en_core_web_sm` plus my shape filters gets **0.49 recall** on the 41 gold names. The failures are consistent - names inside table cells, ALL-CAPS renderings, and initials-style names like "DM Shetty" all defeat the small model. That 0.49 is the honest "new document, no re-seeding" number for names; the regex-based types (email, phone, CIN/PAN, IP, SSN, credit card, DOB) carry over unchanged and their scores are representative.

## Errors seen along the way (how the final config got to zero)

The zero-error final state was reached by iterating on the FP/FN lists the harness prints, and the failure modes are worth recording since they're where a fresh document would bite:

- NER on legal text produced piles of fake "people": "Offer Price", "Bid Amount", place names like "Deccan Gymkhana", and cross-table-cell fusions like "Anand Soni Website". Killed by shape filters, place/org token rejection, and running NER on text that preserves run boundaries as line breaks.
- The company-suffix regex first swallowed leading clause text ("Registrar to the Offer MUFG Intime...") and then, after I over-corrected, spat out bare fragments ("LLP", "Private Limited"). Settled on requiring 3-7 words with a proper-noun start.
- The board-table home addresses were completely invisible at first: run-merging had left triple spaces between words, which pushed every address past the regex's length bound. Fixed by collapsing whitespace in the detection text.
- Two date fragments ("30, 2024 Appointment as the Statutory Auditors...") matched as addresses until I added a filter for matches starting with a "DD, YYYY" pattern.
- I rejected a bare 8-digit regex for DINs early on - it matches phone fragments and money figures - and used an explicit DIN list instead. Precision over cleverness.

Residual risks on a new document, being realistic: addresses fragmented too finely across table cells, people invisible to both NER and a stale gazetteer, and phone formats I haven't seen. The leak scan is cheap to run and I'd treat it as a mandatory post-check on any future run, not an evaluation nicety.