#!/usr/bin/env python3
"""Build the static literature-browser site from the database CSVs.

Reads ../database/aimdb.csv into docs/data_1.js, data_2.js, ... as
`window.LIT = {...}` (see "Parts" below), and
../database/aimdb_llm_reproduced.csv into docs/data_reproduced.js as
`window.LIT_REPRODUCED = {...}`, both embedded so index.html works when opened
directly (file://) with no web server. Re-run this whenever either CSV changes:

    python3 docs/build_site.py

Two blobs rather than one because the reproduced rows are kept in a separate
CSV to stop aimdb.csv growing toward GitHub's 100 MB per-file limit, and
data.js is already 51 MB -- merging them would spend that headroom on the one
file the site cannot load without. The reproduced CSV is optional: if it is
absent, only the main blob is written.

Parts: the main blob passed GitHub's 50 MB warning size at 82 MB (2026-12-23)
and was heading for the 100 MB hard limit, so it is cut into files of at most
PART_BYTES each. data_1.js creates `window.LIT` with the first rows and every
later part appends its rows to `window.LIT.rows`; index.html loads them in
order through the script tags between the `data parts` markers, which this
script rewrites, so the number of parts can grow without a hand edit.
"""
import csv
import hashlib
import json
import re
import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
CSV = HERE.parent / "database" / "aimdb.csv"
OUT_STEM = "data"          # parts are data_1.js, data_2.js, ...
PART_BYTES = 25_000_000
# Reproduced calculations live in their own CSV and their own blob; see the
# module docstring for why they are not folded into the ones above.
REPRODUCED_CSV = HERE.parent / "database" / "aimdb_llm_reproduced.csv"
REPRODUCED_OUT = HERE / "data_reproduced.js"
INDEX = HERE / "index.html"

# Periodic-table symbols, used to pull real elements out of free-text
# metal_center / formula fields.
ELEMENTS = set("""H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr
Mn Fe Co Ni Cu Zn Ga Ge As Se Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn
Sb Te I Xe Cs Ba La Ce Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os Ir
Pt Au Hg Tl Pb Bi Po At Rn Fr Ra Ac Th Pa U Np Pu Am Cm Bk Cf Es Fm Md No Lr""".split())

SYMBOL_RE = re.compile(r"[A-Z][a-z]?")


def elements_in(text):
    """Return the set of real element symbols appearing as tokens in text."""
    if not text:
        return set()
    return {t for t in SYMBOL_RE.findall(text) if t in ELEMENTS}


def build(csv_path, out_path, global_name, part_bytes=None):
    """Write one CSV out as an embedded `window.<global_name>` blob.

    With part_bytes, write it as out_path's stem + `_1.js`, `_2.js`, ... each
    at most about part_bytes long, and return the list of files written.
    """
    with open(csv_path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        fields = reader.fieldnames
        rows = list(reader)

    out_rows = []
    for r in rows:
        row = {k: (r.get(k) or "").strip() for k in fields}
        # Elements to filter on come from the curated `element` column, which
        # is derived from metal_center and formula but masks ligand
        # abbreviations that elements_in() misreads as symbols (OAc -> Ac,
        # Por -> Po, Nor -> No, BArF -> Ar, the word Table -> Ta). Fall back to
        # deriving them here only if that column is absent, so this script
        # still works against a pre-36-column CSV.
        metal = row.get("metal_center", "")
        # "none" was emptied database-wide on 2026-08-20; the guard is kept so
        # the script still works against an older CSV.
        metals = sorted(elements_in(metal)) if metal.lower() != "none" else []
        row["_metals"] = metals
        if "element" in fields:
            row["_elements"] = row.get("element", "").split()
        else:
            formula_els = sorted(elements_in(row.get("formula", "")))
            row["_elements"] = sorted(set(metals) | set(formula_els))
        out_rows.append(row)

    head = {"generated": datetime.date.today().isoformat(), "fields": fields}
    if not part_bytes:
        js = f"window.{global_name} = " + json.dumps(dict(head, rows=out_rows), ensure_ascii=False) + ";\n"
        out_path.write_text(js, encoding="utf-8")
        print(f"Wrote {out_path} — {len(out_rows)} rows, {len(js)} bytes")
        return [out_path]

    chunks, cur, size = [], [], 0
    for row in out_rows:
        n = len(json.dumps(row, ensure_ascii=False).encode("utf-8")) + 2
        if cur and size + n > part_bytes:
            chunks.append(cur)
            cur, size = [], 0
        cur.append(row)
        size += n
    chunks.append(cur)

    written = []
    for i, chunk in enumerate(chunks, 1):
        rows_js = json.dumps(chunk, ensure_ascii=False)
        if i == 1:
            js = f"window.{global_name} = " + json.dumps(dict(head, rows=chunk), ensure_ascii=False) + ";\n"
        else:
            js = f"window.{global_name}.rows = window.{global_name}.rows.concat({rows_js});\n"
        path = out_path.with_name(f"{out_path.stem}_{i}.js")
        path.write_text(js, encoding="utf-8")
        print(f"Wrote {path.name} — {len(chunk)} rows, {len(js.encode('utf-8'))} bytes")
        written.append(path)
    # parts left over from a larger build would otherwise be loaded by nothing
    # but still published
    for stale in out_path.parent.glob(f"{out_path.stem}_*.js"):
        if stale not in written and re.fullmatch(rf"{out_path.stem}_\d+\.js", stale.name):
            stale.unlink()
            print(f"Removed stale {stale.name}")
    return written


def stamp_versions(parts):
    """Load the main blob's parts in index.html, each at its content hash.

    GitHub Pages caches for ten minutes, so a bare `src="data.js"` keeps a
    returning visitor on the previous blob and the page looks un-updated while
    the server serves new data. A hash in the query string changes exactly when
    the bytes change, so the browser cannot have the new URL cached, and an
    unchanged blob keeps its URL and stays cached.
    """
    if not INDEX.exists():
        return
    html = INDEX.read_text(encoding="utf-8")
    before = html
    tags = "\n".join(
        '<script src="%s?v=%s"></script>' % (p.name, hashlib.sha256(p.read_bytes()).hexdigest()[:8])
        for p in parts)
    html, n = re.subn(r"(<!-- data parts -->\n).*?(<!-- /data parts -->)",
                      lambda m: m.group(1) + tags + "\n" + m.group(2), html, flags=re.S)
    if not n:
        raise SystemExit(f"{INDEX.name} has no <!-- data parts --> markers")
    for out in (REPRODUCED_OUT,):
        if not out.exists():
            continue
        digest = hashlib.sha256(out.read_bytes()).hexdigest()[:8]
        html = re.sub(r'(<script src="%s)(\?v=[0-9a-f]+)?(")' % re.escape(out.name),
                      lambda m: "%s?v=%s%s" % (m.group(1), digest, m.group(3)),
                      html)
    if html != before:
        INDEX.write_text(html, encoding="utf-8")
        print(f"Stamped blob versions into {INDEX.name}")


def main():
    parts = build(CSV, HERE / f"{OUT_STEM}.js", "LIT", PART_BYTES)
    if REPRODUCED_CSV.exists():
        build(REPRODUCED_CSV, REPRODUCED_OUT, "LIT_REPRODUCED")
    else:
        print(f"{REPRODUCED_CSV.name} absent — skipping the reproduced blob")
    stamp_versions(parts)


if __name__ == "__main__":
    main()
