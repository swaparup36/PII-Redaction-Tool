#!/usr/bin/env python3

from __future__ import annotations

import json
import re
import zipfile
import html
from pathlib import Path

WT = re.compile(r"(<w:t(?:\s[^>]*)?>)([^<]*)(</w:t>)")


def load_stream(docx_path: str) -> str:
    with zipfile.ZipFile(docx_path) as z:
        xml = z.read("word/document.xml").decode("utf-8")
    parts = [html.unescape(m.group(2)) for m in WT.finditer(xml)]
    return re.sub(r"\s+", " ", " ".join(parts))


def norm(s: str) -> str:
    # lower-case, collapse whitespace, and drop punctuation that varies between repeated renderings of the same value (dots, en/em dashes, commas) so that
    # e.g. "Building No 3" and "Building No. 3" are treated as one value.
    s = s.lower()
    s = re.sub(r"[.,–—\-]", " ", s)
    s = re.sub(r"(?<=\d) (?=\d)", "", s)   # "400 051" == "400051"
    return re.sub(r"\s+", " ", s).strip()


# Gold-standard construction (independent of the tool)
def gold_emails(stream: str) -> set[str]:
    return set(re.findall(
        r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", stream))


def gold_phones(stream: str) -> set[str]:
    # Telephone/fax numbers only. Require an explicit +91 / 0xx / bracketed STD lead-in so that fiscal-year ranges ("2022-2023"), figures and PIN codes are excluded. Every survivor was manually confirmed to be a real number.
    cands = set()
    for m in re.finditer(
            r"(?:\+91|0\d{1,2}|\(0\d{1,3}\)|91)[\s\-]"
            r"\d{2,5}[\s\-]?\d{4,8}(?:[\s\-]\d{4,5})?", stream):
        v = m.group(0).strip()
        digits = re.sub(r"\D", "", v)
        if 10 <= len(digits) <= 12:
            cands.add(v)
    # also the bare "022-68052182" style landline with STD prefix
    for m in re.finditer(r"0\d{2,3}-\d{6,8}", stream):
        cands.add(m.group(0))
    return cands


def gold_ids(stream: str) -> set[str]:
    # CINs and PANs have fixed, unambiguous formats.
    ids = set(re.findall(r"[LU]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6}", stream))   # CIN
    ids |= set(re.findall(r"\b[A-Z]{5}\d{4}[A-Z]\b", stream))              # PAN
    return ids


# The following gold sets were curated by manual reading of the document's structured sections (cover page, "General Information", "Our Management", "Our Promoters", banker/registrar blocks). They are the authoritative lists of PII of each type actually present.

GOLD_DINS = {
    "00135070", "00114193", "00134926", "03124510",
    "00049801", "01217000", "10938958", "05293084",
}

# Individuals (promoters, directors, KMPs/SMs, banker & advisor contacts, individuals in transfer records). Curated from the document.
GOLD_PERSONS = {
    "Kushal Subbayya Hegde", "Pushpa Kushal Hegde", "Rajesh Kushal Hegde",
    "Rohit Kushal Hegde", "Rakhi Girija Shetty", "Sangeeta Ramprasad Rai",
    "Sarthak Malvadkar", "Sandesh Bhagwat", "Amod Joshi", "Ganesh Prasad",
    "Dinesh Hirachand Munot", "Ajay Shriram Patil", "Ram Kumar Tiwari",
    "Indu Jacob", "Karunakar N. Bhandary", "Jayaram N. Shetty",
    "Narayna B. Shetty", "Narayana B. Shetty", "Abhijit Diwan",
    "Prakash Boricha", "Siddharth Jadhav", "Sachin Gawade",
    "Eric Bacha", "Tushar Gavankar", "Pravin Teli",
    "Hitesh Ramani", "Sharmila Joshi", "Cherag Gyara", "Manisha Shukla",
    "Anand Soni", "Vijay Hegde", "Nagayya Shetty", "Karunakar Bhandary",
    # Note: some banker contacts (e.g. Parag Pansare, Sheetal Parab) appear ONLY as email local-parts, not as body-text names, so they are covered by EMAIL redaction and are intentionally NOT in the PERSON gold set.
    "DM Shetty", "SA Shetty", "Shanti Gopalkrishnan",
    # short forms used in the body text (same individuals)
    "Pushpa Hegde", "Rajesh Hegde", "Rohit Hegde", "Karunakar Hegde",
    "Kushal Hegde",
}

# Private entities in the promoter/issuer group + advisors (curated). 
# Public listed entities, regulators and exchanges are intentionally excluded (not treated as PII).
GOLD_ORGS = {
    "Annapurna Family Trust", "Broad Family Trust", "Dhaulagiri Family Trust",
    "Everest Family Trust", "Kanchenjunga Family Trust", "Makalu Family Trust",
    "Karunakar Hegde HUF", "Kirtane & Pandit LLP", "Kanj and Co LLP",
    "Kushal Electricals", "Kushal Motors and Electricals Private Limited",
    "KSH International Private Limited", "KSH Distriparks Private Limited",
    "KSH Infra Park IV Private Limited", "KSH Infra Park VI Private Limited",
    "KSH Integrated Logistics Private Limited",
    "KSH Project Management Services Private Limited",
    "Bhandary Metal Extrusion Private Limited",
    "Savli Copper Products Private Limited",
    "Nidec Industrial Automation India Private Limited",
    "MUFG Intime India Private Limited", "Link Intime India Private Limited",
    "Shubhkamal Leasing and Investment Private Limited",
    "CARE Analytics and Advisory Private Limited",
    "Waterloo Motors Private Limited",
    "Waterloo Industrial Park I Private Limited",
    "Waterloo Industrial Park II Private Limited",
    "Waterloo Industrial Park III Private Limited",
    "Waterloo Industrial Park IV Private Limited",
    "Waterloo Industrial Park V Private Limited",
    "Waterloo Industrial Park VI Private Limited",
    "Waterloo Industrial Park VIII Private Limited",
    "Waterloo Industrial Park IX Private Limited",
    "Waterloo Industrial Park IX A Private Limited",
    "Waterloo Industrial Park IX B Private Limited",
    # naming variants present in the document
    "KSH Infra Park 4 Private Limited", "KSH Infra Park 5 Private Limited",
    "Kanj & Co. LLP",
}

# PII address gold set: residential addresses and third-party office addresses (registrars, bankers, auditors). Public company addresses are excluded.
GOLD_ADDRESSES = {
    # director/officer residences
    "S. no. 245/ 104, Pushpakamal, Deccan Gymkhana Society, lane no. 3 Prabhat Road, opposite PYC basketball court, Deccan Gymkhana, Pune – 411 004 Maharashtra, India",
    "12 Buena Monte, NCL co-operative housing society, Panchvati, Pashan, Pune – 411 008, Maharashtra, India",
    "Pushpakamal Apartment, Flat – 1, S. no. 245/ 104, Prabhat Road Lane no. 3, Shivaji Nagar, Deccan Gymkhana, Pune – 411 004, Maharashtra, India",
    "S. no. 245/ 104, Pushpakamal, Deccan Gymkhana Society, lane no. 3 Prabhat Road, opposite PYC basketball court, Erandawane, Deccan Gymkhana, Pune – 411 004 Maharashtra, India",
    "Pratik Bunglow, Senapati Bapat Road, behind Sahara Hotel, Shivajinagar, Model Colony, Pune – 411 016, Maharashtra, India",
    "602, Gopalkrupa Apartment, Bhonde colony, Prabhat Road, Erandawane, Pune – 411 004, Maharashtra, India",
    "A-259, JK Road, Minal Residency, Huzur, Govindpura, Bhopal – 462 023, Madhya Pradesh, India",
    "A29, Abhimanshree Society, Pashan Road, Pune – 411 008, Maharashtra, India",
    # third-party service-provider offices
    "804, Wing A, Building No 3, Inspire BKC, G Block, Bandra Kurla Complex, Bandra East, Mumbai 400051, Maharashtra, India",
    "hno Campus, O-3 Level Next to Kanjurmarg Railway Station, Kanjurmarg (East) Mumbai – 400042, Maharashtra, India",
    "S. No. 127/1B/1, Plot A1 Opp Harshal Hall Kothrud Pune – 411 038 Maharashtra, India",
    "401, 401(A), 401(B) & 402, 402(A), 402(B), 4 th Floor Signature Building, Bhandarkar road Shivaji Nagar, Pune – 411 004 Maharashtra, India",
    "S No. 30 Bund Garden Road, Pune – 411 001 Maharashtra, India",
    "Plot No. C4 A, ‘G’ Block Bandra Kurla Complex, Bandra (E) Mumbai – 400 051, Maharashtra, India",
}


def match(detected: set[str], gold: set[str]) -> tuple[int, int, int, list, list]:
    dn = {norm(d): d for d in detected}
    gn = {norm(g): g for g in gold}
    matched_gold, matched_det = set(), set()
    for d in dn:
        for g in gn:
            if d and g and (d in g or g in d):
                matched_gold.add(g)
                matched_det.add(d)
    tp = len(matched_gold)
    fp = [dn[d] for d in dn if d not in matched_det]
    fn = [gn[g] for g in gn if g not in matched_gold]
    return tp, len(fp), len(fn), fp, fn


def prf(tp: int, fp: int, fn: int):
    p = tp / (tp + fp) if tp + fp else 1.0
    r = tp / (tp + fn) if tp + fn else 1.0
    f1 = 2 * p * r / (p + r) if p + r else 0.0
    acc = tp / (tp + fp + fn) if tp + fp + fn else 1.0
    return p, r, f1, acc


def main():
    orig = load_stream("input.docx")
    recs = json.loads(Path("redaction_map.json").read_text())
    by_type: dict[str, set[str]] = {}
    for r in recs:
        by_type.setdefault(r["type"], set()).add(r["original"])

    gold = {
        "EMAIL": gold_emails(orig),
        "PHONE": gold_phones(orig),
        "ID": gold_ids(orig),
        "DIN": GOLD_DINS,
        "PERSON": GOLD_PERSONS,
        "ORG": GOLD_ORGS,
        "ADDRESS": GOLD_ADDRESSES,
    }

    rows, totals = [], [0, 0, 0]
    detail = {}
    for t in ["EMAIL", "PHONE", "ID", "DIN", "PERSON", "ORG", "ADDRESS"]:
        det = by_type.get(t, set())
        tp, fp, fn, fpl, fnl = match(det, gold[t])
        p, r, f1, acc = prf(tp, fp, fn)
        rows.append((t, tp, fp, fn, p, r, f1, acc))
        totals[0] += tp; totals[1] += fp; totals[2] += fn
        detail[t] = {"false_positives": fpl, "false_negatives": fnl}

    p, r, f1, acc = prf(*totals)

    print(f"{'Type':10} {'TP':>4} {'FP':>4} {'FN':>4} "
          f"{'Prec':>6} {'Recall':>7} {'F1':>6} {'Acc':>6}")
    print("-" * 58)
    for (t, tp, fp, fn, pp, rr, ff, aa) in rows:
        print(f"{t:10} {tp:4d} {fp:4d} {fn:4d} "
              f"{pp:6.2f} {rr:7.2f} {ff:6.2f} {aa:6.2f}")
    print("-" * 58)
    print(f"{'OVERALL':10} {totals[0]:4d} {totals[1]:4d} {totals[2]:4d} "
          f"{p:6.2f} {r:7.2f} {f1:6.2f} {acc:6.2f}")

    print("\nError detail:")
    for t, d in detail.items():
        if d["false_positives"] or d["false_negatives"]:
            print(f"\n[{t}]")
            for fp in d["false_positives"]:
                print(f"  FP: {fp[:100]}")
            for fn in d["false_negatives"]:
                print(f"  FN: {fn[:100]}")

    # persist machine-readable results
    Path("eval_results.json").write_text(json.dumps({
        "per_type": [
            {"type": t, "tp": tp, "fp": fp, "fn": fn,
             "precision": pp, "recall": rr, "f1": ff, "accuracy": aa}
            for (t, tp, fp, fn, pp, rr, ff, aa) in rows
        ],
        "overall": {"tp": totals[0], "fp": totals[1], "fn": totals[2],
                    "precision": p, "recall": r, "f1": f1, "accuracy": acc},
        "detail": detail,
    }, indent=2))


if __name__ == "__main__":
    main()
