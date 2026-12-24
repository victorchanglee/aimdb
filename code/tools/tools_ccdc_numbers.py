"""List CCDC deposition numbers for papers whose rows lack a structure.

The CSD is licensed and is never fetched by the agent (CLAUDE.md): its
deposits go into a list the user downloads. This scans every local text of
such papers (text/<key>.txt and text/<key>_si_*.txt) for CCDC numbers printed
near "CCDC", "Cambridge Crystallographic" or "deposition", expanding ranges
("1234567-1234570") and lists, and writes logs/structures_needed_ccdc.csv:

  key, doi, rows_without_structure, entry_ids_without_structure,
  ccdc_numbers, already_downloaded, to_download

Deposits already present as papers/ccdc/ccdc_<n>.cif are reported as
downloaded. logs/ccdc_batches.txt groups the to-download numbers in lines of
at most 50, for CCDC's request-by-list form.

Usage (from code/):  .venv/bin/python tools/tools_ccdc_numbers.py
"""
import csv
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
OUT = ROOT / "logs" / "structures_needed_ccdc.csv"
BATCH = ROOT / "logs" / "ccdc_batches.txt"
ANCHOR = re.compile(r"CCDC|Cambridge\s+Crystallographic", re.I)
# Numbers printed beside the anchor that are not deposits: the CCDC fax and
# telephone numbers, and the postal codes of affiliation lines.
NOT_DEPOSIT = {336033, 336408, 336031}
POSTAL = re.compile(r"(?i)(india|china|pin|postal|zip|fax|tel|phone|e-?mail|kolkata|mumbai|chennai|kharagpur|bangalore|bengaluru|russia)[^\n]{0,25}$")
AFTER = re.compile(r"(?i)^[ ,]{0,3}(romania|india|china|p\.?\s?r\.?\s?china|russia|japan|korea|poland|spain|italy|france|germany|brazil|mexico|iran|turkey|taiwan|usa|u\.s\.a)")
NUM = re.compile(r"(?<![\d.])(\d{6,7})(?:\s*[-‐-―]\s*(\d{2,7}))?(?![\d.])")


def numbers(text):
    found = set()
    for m in ANCHOR.finditer(text):
        window = text[m.start(): m.start() + 250]
        for n in NUM.finditer(window):
            a = int(n.group(1))
            if not 100000 <= a <= 2999999 or a in NOT_DEPOSIT:
                continue
            if POSTAL.search(window[: n.start()]) or AFTER.search(window[n.end():]):
                continue
            found.add(a)
            if n.group(2):
                b_s = n.group(2)
                b = int(str(a)[: len(str(a)) - len(b_s)] + b_s) if len(b_s) < len(str(a)) else int(b_s)
                if a < b <= a + 40:
                    found.update(range(a, b + 1))
    return found


def main():
    rows = list(csv.DictReader(open(ROOT / "database" / "aimdb.csv")))
    missing = defaultdict(list)
    doi = {}
    for r in rows:
        k = r["entry_id"].rsplit("-", 1)[0]
        doi[k] = r["reference_doi"]
        if not r["structure_file"]:
            missing[k].append(r["entry_id"])
    have = {int(p.stem.split("_")[1]) for p in (ROOT / "papers" / "ccdc").glob("ccdc_*.cif")
            if p.stem.split("_")[1].isdigit()}
    out, allnew = [], set()
    for k in sorted(missing):
        found = set()
        for t in (ROOT / "text").glob(f"{k}*.txt"):
            if t.name == f"{k}.txt" or t.name.startswith(f"{k}_si"):
                found |= numbers(t.read_text(errors="replace"))
        if not found:
            continue
        new = sorted(found - have)
        allnew |= set(new)
        out.append([k, doi[k], len(missing[k]), " ".join(missing[k]), " ".join(map(str, sorted(found))),
                    " ".join(map(str, sorted(found & have))), " ".join(map(str, new))])
    with open(OUT, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["key", "doi", "rows_without_structure", "entry_ids_without_structure",
                    "ccdc_numbers", "already_downloaded", "to_download"])
        w.writerows(out)
    s = sorted(allnew)
    BATCH.write_text("\n".join(" ".join(map(str, s[i:i + 50])) for i in range(0, len(s), 50)) + "\n")
    print(f"{len(out)} papers cite CCDC numbers; {len(s)} deposits to download; {len(have)} already on disk")


if __name__ == "__main__":
    main()
