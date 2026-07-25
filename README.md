# PII Redaction Tool

This tool reads a `.docx` file, finds PII in it, and writes out a redacted copy where every PII value is swapped for a fake one. The same original always gets the same fake (so "Rajesh Kushal Hegde" is the same fake person on page 1 and page 300), and casing is kept, so the ALL CAPS names on the cover page get ALL CAPS fakes. I edit the text runs inside `word/document.xml` directly instead of rebuilding the document, which means all the tables, styles, images and layout come out untouched.

PII types covered: names, emails, phone numbers, company names, physical addresses, SSNs, credit card numbers, dates of birth, IP addresses. Since this is an Indian IPO document I also added CIN, PAN and DIN.

## Files

```
redact_pii.py                         - the redaction script
evaluate.py                           - evaluation (gold sets + metrics)
Red_Herring_Prospectus_REDACTED.docx  - redacted output
redaction_map.json                    - original -> fake mapping with types
eval_results.json                     - metrics in json form
EVALUATION_REPORT.md                  - evaluation writeup with the numbers
```

## Setup

Needs Python 3.10+ (I used 3.12).

```bash
python -m venv .venv
source .venv/bin/activate        # on Windows: .venv\Scripts\activate

pip install spacy faker
python -m spacy download en_core_web_sm
```

If the spacy download command fails (it uses pip internally, so proxies / PEP 668 can block it), install the model wheel directly:

```bash
pip install https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl
```

Quick check that everything is in place:

```bash
python -c "import spacy, faker; spacy.load('en_core_web_sm'); print('ok')"
```

Versions I ran with: spacy 3.8.14, faker 40.36.0, en_core_web_sm 3.8.0. There are no other dependencies - the docx reading/writing is plain `zipfile` from the standard library, so you don't need Word or LibreOffice installed.

## How to run

```bash
python redact_pii.py <input>.docx <output>.docx --report redaction_map.json
```

For this assignment:

```bash
python redact_pii.py Red_Herring_Prospectus.docx Red_Herring_Prospectus_REDACTED.docx --report redaction_map.json
```

`--report` is optional. It dumps every distinct redaction as `{original, replacement, type}` - useful for auditing, but note that it's literally the reverse mapping, so don't share it along with the redacted file.

You should see something like this:

```
[*] Loading spaCy model ...
[*] Reading Red_Herring_Prospectus.docx ...
[*] Extracted 371,517 chars of visible text.
[*] Detecting PII (regex + NER) ...
[*] 155 distinct PII values found:
      ADDRESS     : 18
      DIN         : 8
      EMAIL       : 52
      ID          : 9
      ORG         : 40
      PERSON      : 48
      PHONE       : 35
[*] Applying redactions to document.xml ...
[*] Wrote Red_Herring_Prospectus_REDACTED.docx (463 node replacements).
```

Takes about a minute or two on this document, mostly spent in spaCy. Faker is seeded so re-runs give identical output.

One thing to know if you point this at a *different* document: the regexes carry over as-is, but `GAZETTEER_PERSONS`, `GAZETTEER_ORGS` and `GAZETTEER_DINS` at the top of `redact_pii.py` were built from this prospectus and would need to be re-seeded (more on why below).

## How to run the evaluation

```bash
python evaluate.py
```

It expects the original as `input.docx` and `redaction_map.json` in the same directory (paths are at the top of `main()` if you need to change them). Prints a per-type table and writes `eval_results.json`:

```
Type         TP   FP   FN   Prec  Recall     F1    Acc
----------------------------------------------------------
EMAIL        26    0    0   1.00    1.00   1.00   1.00
PHONE        19    0    0   1.00    1.00   1.00   1.00
ID            4    0    0   1.00    1.00   1.00   1.00
DIN           8    0    0   1.00    1.00   1.00   1.00
PERSON       41    0    0   1.00    1.00   1.00   1.00
ORG          38    0    0   1.00    1.00   1.00   1.00
ADDRESS      14    0    0   1.00    1.00   1.00   1.00
----------------------------------------------------------
OVERALL     150    0    0   1.00    1.00   1.00   1.00
```

Short version of the methodology: there was no labelled ground truth, so I built gold sets per type (exhaustive regex extraction for things with unambiguous syntax like emails and CINs, broad capture + manual cleanup for phones, and manual enumeration from the board/promoter/banker sections for names, orgs, DINs and addresses), then scored the tool's detections against them. Accuracy is reported as TP/(TP+FP+FN) because normal accuracy needs true negatives and "every substring that isn't PII" is not a countable set. The full methodology, the leak check, and the caveats about the perfect scores are in EVALUATION_REPORT.md - please do read the caveats section, the 1.00s deserve some skepticism and I explain why there.

## Approach

Detection is a mix of three things, picked per PII type:

1. **Regex** for everything with structure: emails, Indian phone numbers (including the spaced landline style like `+91 20 2561 8211`), IPv4, SSN, credit cards (with a Luhn check to avoid flagging random 16-digit numbers), CIN, PAN, dates of birth, and addresses. The address regex needs a start marker like "Flat" / "Plot No." / "S. no." and has to end with a PIN code + state + India, otherwise it matches half the document.

2. **spaCy NER** for names in free text. Out of the box it's a false positive machine on legal text - it tags things like "Offer Price" and "Deccan Gymkhana" as people - so there's heavy filtering on top: the span has to actually look like a name (2-4 capitalised words), and anything that's a place, an org fragment, or document jargon gets thrown out.

3. **A gazetteer** of the actual people, private companies and DINs, which I pulled from the structured parts of the document (promoter list, board of directors table, KMP list, banker blocks). This is the reliable part. I measured NER-only recall on names and it's 0.49 - table cells, ALLCAPS text and initials-style names like "DM Shetty" all defeat the small spacy model, which is why the gazetteer is there.

The other thing worth explaining is the XML handling. Word splits text across runs, so a name in a table can literally be one word per `<w:t>` node - the promoter list on the cover page is like this. Matching per-node would miss all of it. So the script concatenates every text node into one big stream, remembers the offset range of each node, matches over the stream (longest values first, with an overlap guard so "Rohit Kushal Hegde" wins before "Rohit Hegde" can eat part of it), and then writes each replacement back across whatever nodes the match touched - fake goes into the first node, the matched leftovers in the following nodes get cleared.

## What I chose to treat as PII (and not)

This needed some judgement because a prospectus is a public document *about* a company. Redacted: every named individual, their home addresses, offices of third parties (registrar, bankers, auditors), private promoter-group entities (family trusts, HUFs, Pvt Ltds, LLPs), emails, phones, CIN/PAN, DIN. Not redacted, on purpose: regulators and exchanges (SEBI, BSE, NSE, RBI), banks as institutions, the issuer's own name (redacting "KSH International Limited" from its own prospectus would make the document meaningless), the issuer's registered/corporate office and plant addresses, and order-style numbers like SEBI registration numbers and ISO certificate numbers - the assignment says either way is fine as long as you're explicit, so this is me being explicit.

DINs are matched from an explicit list instead of a bare 8-digit regex, because 8 consecutive digits also matches phone fragments and money figures.

## Limitations / things I noticed

- The gazetteer doesn't generalise. For a new document you'd re-seed it from that document's structured sections, or swap in a bigger NER model (en_core_web_trf, or something like Presidio).
- The address regex needs the marker + PIN structure. A vague address like "behind the temple, Main Road" would slip through.
- Faker sometimes generates fake Indian surnames that happen to match real surnames elsewhere in the text (I got confused by a fake "Shetty" during testing and chased it for a while thinking it was a leak). Cosmetic issue, not an actual leak.
- Two banker contacts (Parag Pansare, Sheetal Parab) never appear as names in the text - only inside their email addresses. So they're covered by email redaction, but there was nothing to catch as a "name".

## Adding a new PII type

Add a `RegexDetector(label, pattern)` to `REGEX_DETECTORS` and a fake generator to `FAKE_GENERATORS` (or a gazetteer set if the values are enumerable, like the DINs). Nothing else needs to change - the mapping logic and the XML rewrite are generic.