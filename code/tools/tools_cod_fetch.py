"""Fetch Crystallography Open Database (COD) CIFs for papers whose rows lack a structure.

COD is open (user, 2026-11-05: "COD, PubChem, then a CCDC list"). For every
paper with at least one structureless row in aimdb.csv, query COD by the
paper's DOI and save each hit verbatim to papers/si/<key>/cod_<id>.cif. COD
refused bursts in November, so requests go one at a time with a pause of
--delay seconds (default 5), a slow backoff on failure, and a stop after five
consecutive failures (rerun to resume).

This only downloads. Which block belongs to which row is a reading decision,
applied afterwards with tools_save_cif_block.py.

Resumable: every DOI asked is recorded in logs/cod_status.csv (key, doi,
n_hits, cod_ids, checked), and a rerun skips DOIs already there unless
--recheck.

Usage (from code/):
  .venv/bin/python tools/tools_cod_fetch.py            # all structureless papers
  .venv/bin/python tools/tools_cod_fetch.py --limit 50
"""
import argparse
import csv
import json
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from pathlib import Path

# Paths are set here rather than imported from mining_agent.config, so this
# client never loads the contact address configured for the OpenAlex client.
ROOT = Path(__file__).resolve().parent.parent.parent
STATUS = ROOT / "logs" / "cod_status.csv"
UA = {"User-Agent": "aimdb-literature-client/1.0"}


def get(url, tries=3):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                return r.read()
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(60 * (i + 1))   # slow backoff: COD drops connections under load


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--delay", type=float, default=5.0)
    ap.add_argument("--recheck", action="store_true")
    ap.add_argument("--keys-file", help="only these paper keys, one per line")
    a = ap.parse_args()

    rows = list(csv.DictReader(open(ROOT / "database" / "aimdb.csv")))
    papers = {}
    for r in rows:
        if not r["structure_file"] and r["reference_doi"]:
            papers.setdefault(r["entry_id"].rsplit("-", 1)[0], r["reference_doi"].strip().lower())
    if a.keys_file:
        wanted = set(open(a.keys_file).read().split())
        papers = {k: d for k, d in papers.items() if k in wanted}
    done = set()
    if STATUS.exists() and not a.recheck:
        done = {x["doi"] for x in csv.DictReader(open(STATUS))}
    todo = [(k, d) for k, d in sorted(papers.items()) if d not in done]
    if a.limit:
        todo = todo[: a.limit]
    new = not STATUS.exists()
    out = open(STATUS, "a", newline="")
    w = csv.writer(out)
    if new:
        w.writerow(["key", "doi", "n_hits", "cod_ids", "checked"])
    hits_total = 0
    errors = 0
    for i, (k, d) in enumerate(todo, 1):
        # A DOI is recorded only after its query and every CIF download
        # succeed, so a failure anywhere leaves it for the next run.
        try:
            res = json.loads(get("https://www.crystallography.net/cod/result?format=json&doi=" + urllib.parse.quote(d)) or b"[]")
            ids = sorted({str(x.get("file")) for x in res if x.get("file")})
            for cid in ids:
                dest = ROOT / "papers" / "si" / k / f"cod_{cid}.cif"
                if not dest.exists():
                    time.sleep(a.delay)
                    data = get(f"https://www.crystallography.net/cod/{cid}.cif")
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(data)
        except Exception as e:
            print(f"error {k} {d}: {e}", flush=True)
            errors += 1
            if errors >= 5:
                print("5 consecutive errors: stopping; rerun later to resume", flush=True)
                break
            time.sleep(300)
            continue
        errors = 0
        w.writerow([k, d, len(ids), " ".join(ids), datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")])
        out.flush()
        hits_total += bool(ids)
        if ids:
            print(f"{i}/{len(todo)} {k} {d}: {len(ids)} CIF(s)", flush=True)
        time.sleep(a.delay)
    print(f"checked {len(todo)} DOIs, {hits_total} with COD entries")


if __name__ == "__main__":
    main()
