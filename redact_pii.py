#!/usr/bin/env python3

from __future__ import annotations

import argparse
import html
import json
import re
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from faker import Faker

Faker.seed(42)
_fake = Faker("en_IN")
Faker.seed(42)

# fake generators for each PII type. These are used to produce consistent fake values for each distinct original value, so that a name or email is replaced with the same fake everywhere it occurs in the document.
def _fake_person() -> str:
    return _fake.name()


def _fake_email() -> str:
    return f"{_fake.user_name()}@example.com"


def _fake_phone() -> str:
    return f"+91 {_fake.msisdn()[3:8]} {_fake.msisdn()[8:]}"


def _fake_org() -> str:
    return _fake.company()


def _fake_address() -> str:
    return _fake.address().replace("\n", ", ")


def _fake_ssn() -> str:
    return _fake.ssn()


def _fake_cc() -> str:
    return _fake.credit_card_number()


def _fake_ip() -> str:
    return _fake.ipv4()


def _fake_dob() -> str:
    return _fake.date_of_birth().strftime("%B %d, %Y")


def _fake_id() -> str:
    # generic alphanumeric identifier (CIN / PAN / DIN style)
    return _fake.bothify("??######??######").upper()


def _fake_din() -> str:
    return _fake.numerify("########")


# label -> fake generator
FAKE_GENERATORS: dict[str, Callable[[], str]] = {
    "PERSON": _fake_person,
    "EMAIL": _fake_email,
    "PHONE": _fake_phone,
    "ORG": _fake_org,
    "ADDRESS": _fake_address,
    "SSN": _fake_ssn,
    "CREDIT_CARD": _fake_cc,
    "IP": _fake_ip,
    "DOB": _fake_dob,
    "ID": _fake_id,
    "DIN": _fake_din,
}


# Regex detectors for structured PII (email, phone, credit card, etc.). Each detector has a label and a compiled regex pattern. The find method returns all matches of the pattern in the given text.
@dataclass
class RegexDetector:
    label: str
    pattern: re.Pattern

    def find(self, text: str) -> list[str]:
        return [m.group(0) for m in self.pattern.finditer(text)]


REGEX_DETECTORS: list[RegexDetector] = [
    RegexDetector("EMAIL", re.compile(
        r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")),

    RegexDetector("PHONE", re.compile(
        r"(?<![\w])(?:\+?91[\s\-]?)?(?:\(0\)|0)?"
        r"(?:\d{2,4}[\s\-]\d{4,5}[\s\-]\d{4,5}"      # area + two groups
        r"|\d{2,4}[\s\-]\d{6,8}"                       # area + contiguous
        r"|\d{5}[\s\-]?\d{5})"                          # mobile 5+5
        r"(?![\w])")),

    # Credit card: 13-16 digits, optionally in 4-digit groups. Checked with Luhn downstream to keep precision high.
    RegexDetector("CREDIT_CARD", re.compile(
        r"(?<!\d)(?:\d[ -]?){13,16}(?!\d)")),

    # US SSN.
    RegexDetector("SSN", re.compile(
        r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")),

    # IPv4.
    RegexDetector("IP", re.compile(
        r"(?<!\d)(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}"
        r"(?:25[0-5]|2[0-4]\d|1?\d?\d)(?!\d)")),

    # Indian Corporate Identity Number (CIN) and PAN.
    RegexDetector("ID", re.compile(
        r"(?<![A-Z0-9])[LU]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6}(?![A-Z0-9])")),   # CIN
    RegexDetector("ID", re.compile(
        r"(?<![A-Z0-9])[A-Z]{5}\d{4}[A-Z](?![A-Z0-9])")),                    # PAN

    # Residential/mailing address
    RegexDetector("ADDRESS", re.compile(
        r"(?:S\.?\s?no\.?|Flat\b|Plot\b|Gat\s+No\.?|H\.?\s?No\.?|House\s+No\.?"
        r"|A-\d|A\d{1,3}\b|\d{1,4}[,/]\s?\d{1,4}\b|\b\d{1,4},\s+[A-Z]"
        r"|\b[A-Z][a-z]+\s+(?:Bunglow|Bungalow|Apartment|Residency|Society|Building))"
        r".{8,220}?\d{3}\s?\d{3},?\s*"
        r"(?:Maharashtra|Madhya Pradesh|Karnataka|Gujarat|Delhi|Tamil Nadu"
        r"|Telangana|Rajasthan|Uttar Pradesh|West Bengal),\s*India",
        re.IGNORECASE | re.DOTALL)),

    # Dates of birth expressed as "born on <date>" or "date of birth: <date>".
    RegexDetector("DOB", re.compile(
        r"(?:born on|date of birth[:\s])\s*"
        r"(?:\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4}"
        r"|(?:January|February|March|April|May|June|July|August|September|"
        r"October|November|December)\s+\d{1,2},?\s+\d{4})",
        re.IGNORECASE)),
]

# Distinctive tokens of the issuer's own registered / corporate / RoC office addresses. These are public in a prospectus, so an ADDRESS match containing any of them is NOT treated as personal PII (precision choice; see README).
COMPANY_OFFICE_MARKERS = (
    "birdewadi", "montreal business centre", "pallod farms",
    "pcntda green building", "akurdi",
    "taloja industrial area", "chakan industrial area",
)


def _is_company_office(addr: str) -> bool:
    low = addr.lower()
    return any(marker in low for marker in COMPANY_OFFICE_MARKERS)


# Address matches that begin with a "DD, YYYY" fragment are date/text bleed from adjacent table cells in the collapsed stream, not real addresses.
_ADDR_DATE_BLEED = re.compile(r"^\d{1,2},\s*(?:19|20)\d{2}\b")


def _is_address_bleed(addr: str) -> bool:
    return bool(_ADDR_DATE_BLEED.match(addr.strip()))


def _luhn_ok(value: str) -> bool:
    digits = [int(c) for c in re.sub(r"\D", "", value)]
    if not 13 <= len(digits) <= 16:
        return False
    checksum, parity = 0, len(digits) % 2
    for i, d in enumerate(digits):
        if i % 2 == parity:
            d *= 2
            if d > 9:
                d -= 9
        checksum += d
    return checksum % 10 == 0


# NER + gazetteer detectors
def load_spacy():
    import spacy
    return spacy.load("en_core_web_sm")


# spaCy NER can misclassify legal boilerplate (e.g. "Offer", "Registered Office")
# and public institutions (e.g. "SEBI", "Stock Exchanges") as PII. To reduce
# false positives, we filter common document terms, require PERSON entities to
# look like real names, and avoid redacting public regulators/exchanges.

# Curated list of people extracted from structured sections (promoters,
# directors, KMPs, etc.). This serves as the primary source of PII, while NER
# is only used as a fallback for additional names.
GAZETTEER_PERSONS = {
    "Kushal Subbayya Hegde", "Pushpa Kushal Hegde", "Rajesh Kushal Hegde",
    "Rohit Kushal Hegde", "Rakhi Girija Shetty", "Sangeeta Ramprasad Rai",
    "Sarthak Malvadkar", "Sandesh Bhagwat", "Amod Joshi", "Ganesh Prasad",
    "Dinesh Hirachand Munot", "Ajay Shriram Patil", "Ram Kumar Tiwari",
    "Indu Jacob", "Karunakar N. Bhandary", "Jayaram N. Shetty",
    "Narayna B. Shetty", "Abhijit Diwan",
    "Prakash Boricha", "Sheetal Parab", "Siddharth Jadhav", "Sachin Gawade",
    "Eric Bacha", "Tushar Gavankar", "Pravin Teli", "Parag Pansare",
    "Hitesh Ramani", "Sharmila Joshi", "Cherag Gyara", "Manisha Shukla",
    "Anand Soni", "Ashish M P",
    "Vijay Hegde", "Nagayya Shetty", "Narayana B. Shetty", "Narayna B. Shetty",
    "Karunakar Bhandary", "DM Shetty", "SA Shetty",
}

# Auditor / advisor firms carrying partner surnames - treated as ORG.
GAZETTEER_ORGS = {
    "Kirtane & Pandit LLP", "Kirtane & Pandit, LLP", "Kanj and Co LLP",
    "Kanj & Co. LLP", "Kushal Electricals",
}

# Director Identification Numbers (8-digit, government-issued) from the board table. 
# A bare 8-digit regex would over-match phone fragments and registration numbers, so DINs are gazetteered for precision. 
# Extending to a new document: read the DIN column, or wire a "DIN"-context regex.
GAZETTEER_DINS = {
    "00135070", "00114193", "00134926", "03124510",
    "00049801", "01217000", "10938958", "05293084",
}

# If any of these tokens appear in a candidate PERSON span, it is really an organisation / building / place fragment, not a personal name.
ORG_MARKER_TOKENS = {
    "limited", "ltd", "huf", "bhavan", "hospital", "showroom", "park",
    "industrial", "trust", "facility", "complex", "society", "apartment",
    "bunglow", "bungalow", "residency", "hotel",
}

# Tokens that, if a NER "PERSON" span ends with them, are role/label bleed from adjacent table cells -> strip them off.
TRAILING_LABELS = {
    "Website", "Company", "SEBI", "DFI", "BO", "Email", "Telephone",
    "Tel", "Fax", "Address", "Designation", "Director",
}

# Place-name / geography tokens that NER mis-tags as PERSON in Indian addresses. A span consisting only of these is a place, not a person.
PLACE_TOKENS = {
    "nagar", "colony", "road", "lane", "pune", "bandra", "kurla", "complex",
    "gymkhana", "deccan", "shivaji", "shivajinagar", "baner", "taluka", "khed",
    "parner", "model", "hospital", "showroom", "facility", "park", "bhavan",
    "east", "west", "mumbai", "maharashtra", "industrial", "supa",
}

NON_PII_SPANS = {
    # document / offer jargon frequently mis-tagged as PERSON or ORG
    "offer", "the offer", "offer price", "offer period", "floor price",
    "price band", "bid amount", "bid", "bidders", "qib bidders",
    "upi bidders", "anchor investors", "allotment", "challan", "directors",
    "board of directors", "key managerial personnel", "registered office",
    "corporate office", "equity shares", "red herring prospectus",
    "draft red herring prospectus", "companies act", "operations", "sec",
    "brlm", "share transfer agents", "contact person", "net proceeds",
    "cap price", "floor price", "mutual funds", "upi circulars", "bill bill",
    "schedule xiii", "selling shareholder", "gopal bo", "jyoti dfi",
    # public bodies / regulators / exchanges -- deliberately NOT PII
    "sebi", "rbi", "reserve bank of india", "stock exchange", "stock exchanges",
    "bse", "nse", "npci", "european union", "government of india",
    "international energy agency", "the institute of chartered accountants of india",
    "solar energy corporation of india limited",
}

# A personal name: 2-4 capitalised tokens, letters/dots only, no digits.
PERSON_SHAPE = re.compile(
    r"^(?:[A-Z][a-zA-Z]+\.?|[A-Z]\.)"
    r"(?:\s+(?:[A-Z][a-zA-Z]+\.?|[A-Z]\.)){1,3}$")

# Private-entity company names (promoter group vehicles, HUFs, family trusts, named private/LLP companies). 
# Requires >=1 leading proper-noun word and a legal suffix; caps length to avoid swallowing a clause. 
# Public listed entities and regulators are excluded by NON_PII_SPANS.
COMPANY_REGEX = re.compile(
    r"\b([A-Z][A-Za-z&.\-]*"
    r"(?:\s+(?:[A-Z][A-Za-z&.\-]*|and|of|&|[IVX]+|[0-9]+))*?"
    r"\s+(?:Private\s+Limited|Family\s+Trust|LLP|HUF))\b")

# Words that must not START a company span (label/connector bleed from the space-joined stream). If a match begins with one, trim it off.
COMPANY_LEADING_BLEED = re.compile(
    r"^(?:Date|Offer|Corporate|Promoter|Trusts|Formerly|Services|received|"
    r"from|by|and|As|certified|Registrar|to|the|TELEPHONE|EMAIL|AND)\s+")


def _trim_company(name: str) -> str:
    prev = None
    while prev != name:
        prev = name
        name = COMPANY_LEADING_BLEED.sub("", name).strip()
    return name


def _norm(span: str) -> str:
    """Collapse internal whitespace/newlines introduced by node joins."""
    return re.sub(r"\s+", " ", span).strip()


def _strip_trailing_labels(span: str) -> str:
    tokens = span.split()
    while tokens and tokens[-1] in TRAILING_LABELS:
        tokens.pop()
    return " ".join(tokens)


def _is_place(span: str) -> bool:
    tokens = [t.lower().strip(".,") for t in span.split()]
    return bool(tokens) and all(t in PLACE_TOKENS for t in tokens)


def ner_detect(nlp, text: str) -> set[str]:
    """Return PERSON spans from spaCy, precision-filtered."""
    found: set[str] = set()
    window = 90_000
    for start in range(0, len(text), window):
        doc = nlp(text[start:start + window])
        for ent in doc.ents:
            if ent.label_ != "PERSON":
                continue
            val = _strip_trailing_labels(_norm(ent.text))
            tokens = {t.lower().strip(".,") for t in val.split()}
            if (len(val) < 4 or val.lower() in NON_PII_SPANS
                    or _is_place(val) or tokens & ORG_MARKER_TOKENS
                    or not PERSON_SHAPE.match(val)):
                continue
            found.add(val)
    return found


def gazetteer_detect(text: str) -> set[str]:
    """Positively-known individuals present in the document text.

    Matching is case-insensitive so an all-caps cover-page rendering
    ("RAKHI GIRIJA SHETTY") and a title-case body rendering are both caught.
    We return the actual-case variants found in the text so replacement is
    exact; consistent mapping across case variants is handled downstream.
    """
    variants: set[str] = set()
    for name in GAZETTEER_PERSONS:
        pattern = re.compile(re.escape(name).replace(r"\ ", r"\s+"),
                             re.IGNORECASE)
        for m in pattern.finditer(text):
            variants.add(_norm(m.group(0)))
    return variants


def company_detect(text: str) -> set[str]:
    """Detect private-entity company names via suffix patterns + gazetteer."""
    found = set()
    for m in COMPANY_REGEX.finditer(text):
        name = _trim_company(_norm(m.group(1)))
        words = name.split()
        # A real entity name here is 3-7 words
        if not (3 <= len(words) <= 7 and name[:1].isupper()):
            continue
        if sum(1 for w in words if w.isupper() and len(w) > 2) >= 2:
            continue 
        if "government of india" in name.lower():
            continue
        found.add(name)
    flat = _norm(text)
    found |= {org for org in GAZETTEER_ORGS if org in flat}
    return found


# Consistent fake-value mapping
class RedactionMap:
    CASE_INSENSITIVE_LABELS = {"PERSON", "ORG"}

    def __init__(self) -> None:
        self._map: dict[str, str] = {}
        self._label: dict[str, str] = {}
        self._by_key: dict[str, str] = {}  # lowercase value -> base fake

    def get(self, original: str, label: str) -> str:
        original = original.strip()
        if original in self._map:
            return self._map[original]

        if label in self.CASE_INSENSITIVE_LABELS:
            key = original.lower()
            base = self._by_key.setdefault(key, FAKE_GENERATORS[label]())
            fake = base.upper() if original.isupper() else base
        else:
            fake = FAKE_GENERATORS[label]()

        self._map[original] = fake
        self._label[original] = label
        return fake

    def items(self):
        return self._map.items()

    def label_of(self, original: str) -> str:
        return self._label[original]

    def base_fake(self, original: str) -> str:
        """Base (title-case) fake for a value, regardless of stored casing."""
        key = original.lower()
        return self._by_key.get(key, self._map[original])

    def as_records(self) -> list[dict]:
        return [
            {"original": o, "replacement": r, "type": self._label[o]}
            for o, r in self._map.items()
        ]


# Document I/O - redact directly on word/document.xml text nodes
_WT = re.compile(r"(<w:t(?:\s[^>]*)?>)([^<]*)(</w:t>)")


def read_document_xml(docx_path: Path, workdir: Path) -> tuple[Path, str]:
    """Unzip, merge runs, return (unpacked_dir, document.xml text)."""
    unpacked = workdir / "unpacked"
    with zipfile.ZipFile(docx_path) as z:
        z.extractall(unpacked)
    # Merge fragmented runs so PII strings are contiguous inside <w:t>.
    merge = Path("/mnt/skills/public/docx/scripts/merge_runs.py")
    if merge.exists():
        subprocess.run(["python", str(merge), str(unpacked)],
                       check=True, capture_output=True)
    doc_xml = (unpacked / "word" / "document.xml").read_text(encoding="utf-8")
    return unpacked, doc_xml


def extract_visible_text(doc_xml: str) -> str:
    parts = [html.unescape(m.group(2)) for m in _WT.finditer(doc_xml)]
    return re.sub(r"\s+", " ", " ".join(parts))


def extract_ner_text(doc_xml: str) -> str:
    parts = [html.unescape(m.group(2)) for m in _WT.finditer(doc_xml)]
    return "\n".join(parts)


def _build_stream(doc_xml: str):
    nodes = []          # list of dicts: match, text, start, end (in stream)
    stream_parts = []
    cursor = 0
    for m in _WT.finditer(doc_xml):
        text = html.unescape(m.group(2))
        start = cursor
        stream_parts.append(text)
        cursor += len(text)
        nodes.append({"match": m, "text": text, "start": start, "end": cursor})
        stream_parts.append(" ")     # separator (also part of the stream)
        cursor += 1
    return "".join(stream_parts), nodes


def apply_redactions(doc_xml: str, rmap: RedactionMap) -> tuple[str, int]:
    stream, nodes = _build_stream(doc_xml)

    pairs = sorted(rmap.items(), key=lambda kv: len(kv[0]), reverse=True)
    patterns = []
    for original, fake in pairs:
        label = rmap.label_of(original)
        flags = re.IGNORECASE if label in rmap.CASE_INSENSITIVE_LABELS else 0
        pat = re.compile(
            r"\s+".join(re.escape(tok) for tok in original.split()), flags)
        patterns.append((pat, rmap.base_fake(original), label))

    # Collect non-overlapping matches over the stream (longest values first).
    claimed = [False] * len(stream)
    edits = []  # (stream_start, stream_end, fake)
    for pattern, base_fake, label in patterns:
        for m in pattern.finditer(stream):
            s, e = m.span()
            if any(claimed[s:e]):
                continue
            for i in range(s, e):
                claimed[i] = True
            # Preserve the casing shape of the matched occurrence.
            matched = m.group(0)
            fake = base_fake.upper() if matched.isupper() else base_fake
            edits.append((s, e, fake))

    # Group edits by XML node and store each replacement in the node's local character range. Each node is rebuilt once from its original text, so multiple edits don't affect each other's offsets.
    import bisect
    starts = [nd["start"] for nd in nodes]
    per_node: dict[int, list[tuple[int, int, str]]] = {}
    total = 0

    for s, e, fake in edits:
        first = bisect.bisect_right(starts, s) - 1
        if first < 0:
            first = 0
        i, is_first = first, True
        while i < len(nodes) and nodes[i]["start"] < e:
            nd = nodes[i]
            if nd["end"] > s:
                ls = max(s, nd["start"]) - nd["start"]
                le = min(e, nd["end"]) - nd["start"]
                per_node.setdefault(i, []).append(
                    (ls, le, fake if is_first else ""))
                is_first = False
            i += 1
        total += 1

    def rebuild(node_idx: int) -> str:
        original = nodes[node_idx]["text"]
        spans = sorted(per_node[node_idx])
        out_parts, cursor = [], 0
        for ls, le, ins in spans:
            if ls < cursor:      # overlapping fragments within a node: skip
                continue
            out_parts.append(original[cursor:ls])
            out_parts.append(ins)
            cursor = le
        out_parts.append(original[cursor:])
        return "".join(out_parts)

    new_text = {
        i: (rebuild(i) if i in per_node else nd["text"])
        for i, nd in enumerate(nodes)
    }

    # Emit the document with node texts replaced in order.
    out = []
    last = 0
    for i, nd in enumerate(nodes):
        m = nd["match"]
        out.append(doc_xml[last:m.start()])
        open_tag, _, close_tag = m.groups()
        text = new_text[i]
        # If the (possibly edited) text now has leading/trailing whitespace, make sure the run carries xml:space="preserve" so Word keeps it.
        if text[:1].isspace() or text[-1:].isspace():
            if "xml:space" not in open_tag:
                open_tag = open_tag[:-1] + ' xml:space="preserve">'
        out.append(f"{open_tag}{html.escape(text, quote=False)}{close_tag}")
        last = m.end()
    out.append(doc_xml[last:])
    return "".join(out), total


def write_docx(unpacked: Path, doc_xml: str, out_path: Path) -> None:
    (unpacked / "word" / "document.xml").write_text(doc_xml, encoding="utf-8")
    if out_path.exists():
        out_path.unlink()
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(unpacked.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(unpacked))


# Orchestration
@dataclass
class DetectionResult:
    rmap: RedactionMap = field(default_factory=RedactionMap)
    counts: dict[str, int] = field(default_factory=dict)


def detect_all(text: str, ner_text: str, nlp) -> DetectionResult:
    result = DetectionResult()

    # regex structured PII (on the space-joined stream)
    for det in REGEX_DETECTORS:
        for value in det.find(text):
            if det.label == "CREDIT_CARD" and not _luhn_ok(value):
                continue
            if det.label == "ADDRESS":
                value = _norm(value)
                if _is_company_office(value) or _is_address_bleed(value):
                    continue  # public office address or date/text bleed
            result.rmap.get(value, det.label)
            result.counts[det.label] = result.counts.get(det.label, 0) + 1

    # persons: gazetteer (space stream) + NER (newline text, precise)
    persons = gazetteer_detect(text) | ner_detect(nlp, ner_text)
    for value in persons:
        result.rmap.get(value, "PERSON")
        result.counts["PERSON"] = result.counts.get("PERSON", 0) + 1

    # private-entity company names (ORG)
    for value in company_detect(text):
        result.rmap.get(value, "ORG")
        result.counts["ORG"] = result.counts.get("ORG", 0) + 1

    # Director Identification Numbers (gazetteer)
    flat = _norm(text)
    for din in GAZETTEER_DINS:
        if din in flat:
            result.rmap.get(din, "DIN")
            result.counts["DIN"] = result.counts.get("DIN", 0) + 1

    return result


def main() -> None:
    ap = argparse.ArgumentParser(description="Redact PII from a .docx file.")
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--report", default=None,
                    help="optional path to write a JSON redaction map/report")
    args = ap.parse_args()

    in_path, out_path = Path(args.input), Path(args.output)
    print(f"[*] Loading spaCy model ...")
    nlp = load_spacy()

    with tempfile.TemporaryDirectory() as tmp:
        workdir = Path(tmp)
        print(f"[*] Reading {in_path.name} ...")
        unpacked, doc_xml = read_document_xml(in_path, workdir)

        text = extract_visible_text(doc_xml)
        ner_text = extract_ner_text(doc_xml)
        print(f"[*] Extracted {len(text):,} chars of visible text.")

        print("[*] Detecting PII (regex + NER) ...")
        result = detect_all(text, ner_text, nlp)
        print(f"[*] {len(list(result.rmap.items()))} distinct PII values found:")
        for label, n in sorted(result.counts.items()):
            print(f"      {label:12s}: {n}")

        print("[*] Applying redactions to document.xml ...")
        redacted_xml, n_nodes = apply_redactions(doc_xml, result.rmap)
        write_docx(unpacked, redacted_xml, out_path)
        print(f"[*] Wrote {out_path} ({n_nodes} node replacements).")

    if args.report:
        Path(args.report).write_text(
            json.dumps(result.rmap.as_records(), indent=2, ensure_ascii=False),
            encoding="utf-8")
        print(f"[*] Redaction map written to {args.report}")


if __name__ == "__main__":
    main()
