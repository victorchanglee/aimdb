"""Derive state-energy and spectroscopic keys in `properties` from the
structured entries of `electronic_structure_description`.

`properties` began as the magnetic observables (D, E/D, g, Ueff, A, B(k,q)),
which tools_properties.py lifts from prose. The other quantities this corpus
reports -- excitation energies, spin-state and singlet-triplet gaps, barriers,
dissociation energies and spectroscopic constants, ionisation energies,
exchange couplings, ligand-field parameters -- were already being written in
`electronic_structure_description` as `E(<state>)=`, `gap(<A>-<B>)=`,
`barrier(<path>)=`, `param(<name>)=` and `f(<state>)=` entries (user ruling
2026-11-06), with free-form labels and whatever unit the paper used. That is
readable but not filterable: 38k of the E() values are in eV, 20k in cm-1,
15k in kcal/mol, and nothing says which of them are excitations.

This tool reads those entries, classifies each by its label, converts it to
one canonical unit per key, and writes it to `properties` as
`KEY[METHOD]@STATE=VALUE UNIT SOURCE`, the grammar the magnetic keys use.

**`electronic_structure_description` stays the source.** The keys below are
DERIVED: every run deletes all of them from every row and writes them again,
so a value can never drift from the entry it came from, and a review that
changes an E() entry changes the property on the next run. Review agents
therefore never write these keys in `properties_add`; they write the E(),
gap(), barrier() or param() entry, and this tool does the rest. The magnetic
keys are not touched.

Keys and canonical units:

    Eexc    vertical or unspecified excitation energy        eV
    Eadia   adiabatic excitation (label says adiabatic,
            0-0, or a diatomic Te/T0)                         eV
    Eem     emission energy                                   eV
    Ecore   core / X-ray excitation (K-, L-edge, 1s->, 2p->)  eV
    f       oscillator strength                               -
    EKD     Kramers-doublet energy above the ground doublet   cm-1
    EST     singlet-triplet gap, sign as printed in label     eV
    Espin   other spin-state gap or spin-state energy         eV
    ESO     spin-orbit / fine-structure splitting             cm-1
    Ea      reaction or photochemical barrier                 eV
    De D0 BDE   dissociation energies                         eV
    re      equilibrium bond length (diatomic constant)       Angstrom
    we wexe Be  vibrational / rotational constants            cm-1
    IE EA   ionisation energy, electron affinity              eV
    J 2J    exchange coupling, AS PRINTED: the Hamiltonian
            convention (-2J, -J, +J) is not normalised,
            which is why 2J is its own key                    cm-1
    10Dq RacahB RacahC  ligand-field parameters               cm-1
    zeta    one-electron spin-orbit coupling constant         cm-1

The label becomes the state tag (`Eexc[MS-CASPT2]@S1_1B2`): spaces become
underscores and the characters the grammar forbids are dropped, nothing is
reworded. The method tag is the first word after the source.

What is refused, because a wrong number is worse than a missing one:
  * a value with an uncertainty, a range, an approximation sign or a list;
  * an E() whose label names a geometry or a reaction-path point (TS, MECI,
    CI, minimum, intermediate, product, scan) -- a relative energy on a
    surface, not an excitation;
  * an E() in hartree with a magnitude above 50 eV (a total energy);
  * zero (the reference state) and, for excitations, negative values;
  * a barrier in a magnetic context (that is Ueff, a magnetic key);
  * anything whose label the rules below do not recognise.
  * two values for the same key, state, method and source in one row: the
    row offers no single number, so neither is written.

Usage, from code/:
    .venv/bin/python tools/tools_state_properties.py --dry-run
    .venv/bin/python tools/tools_state_properties.py --sample 40 --key Eexc
    .venv/bin/python tools/tools_state_properties.py --apply
"""
import argparse
import csv
import os
import random
import re
import sys
from collections import Counter, defaultdict

import _bootstrap  # noqa: F401  (puts code/ on sys.path)

import tools_properties as tp
from tools_esd_format import split_entries

DB = tp.DB
ESD = "electronic_structure_description"

EV, CM, ANG, NONE = "eV", "cm-1", "Angstrom", ""
DERIVED = {
    "Eexc": EV, "Eadia": EV, "Eem": EV, "Ecore": EV, "f": NONE,
    "EKD": CM, "EST": EV, "Espin": EV, "ESO": CM, "Ea": EV,
    "De": EV, "D0": EV, "BDE": EV, "re": ANG, "we": CM, "wexe": CM, "Be": CM,
    "IE": EV, "EA": EV, "J": CM, "2J": CM,
    "10Dq": CM, "RacahB": CM, "RacahC": CM, "zeta": CM,
}
ORDER = tuple(DERIVED)

# Energy units to eV. nm is handled separately: it is a wavelength, valid only
# for a transition energy and inverse in the value.
TO_EV = {"ev": 1.0, "mev": 1e-3, "cm-1": 1 / 8065.54429, "kcal/mol": 1 / 23.060548,
         "kj/mol": 1 / 96.485332, "eh": 27.211386, "ha": 27.211386,
         "hartree": 27.211386, "au": 27.211386, "a.u.": 27.211386,
         "k": 1 / 11604.518, "mk": 1e-3 / 11604.518}
NM_EV = 1239.84198
TO_ANG = {"a": 1.0, "angstrom": 1.0, "å": 1.0, "ang": 1.0, "pm": 0.01,
          "bohr": 0.529177211, "a0": 0.529177211, "nm": 10.0}

ENTRY = re.compile(r"^(E|gap|barrier|f|param)\((.*)\)=(.*)$", re.S)
# VALUE [UNIT] [(printed conversion)] SOURCE [METHOD ...]. The parenthetical
# is the paper's own restatement in another unit, "13351 cm-1 (1.655 eV)",
# and is dropped; the first value is the one stored.
NUM = re.compile(r"^([+\-−]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)(?:[eE][+\-−]?\d+)?)"
                 r"(?:\s+([^\s(]+))?(?:\s+\([^()]*\))?\s+(calc|exp)\b\s*(.*)$")


def norm_unit(u):
    u = (u or "").strip().lower().replace("^", "").replace("−", "-")
    u = {"cm-1": "cm-1", "cm−1": "cm-1", "cm1": "cm-1", "1/cm": "cm-1",
         "kcal": "kcal/mol", "kcal/mole": "kcal/mol", "kj": "kj/mol",
         "e_h": "eh", "hartrees": "hartree", "ångström": "å", "angstroms": "angstrom"
         }.get(u, u)
    return u


def parse_value(rest):
    """(value, unit, source, method) or a refusal reason string."""
    rest = rest.strip()
    if re.match(r"^[~<>≈≤≥]", rest):
        return "approximate or bounded value"
    m = NUM.match(rest)
    if not m:
        return "not a single number with a source"
    head = rest[:m.end(1)]
    after = rest[m.end(1):m.start(3)] if m.group(2) else ""
    if re.search(r"±|\+/-|\d\(\d+\)|\(\d+\)\s", rest[:m.start(3)]) \
            or re.search(r"\d\s*(?:/|,)\s*\d", rest[:m.start(3)].split("(")[0].replace(m.group(1), "", 1)) or re.match(r"^\s*(?:/|-\s*\d|to\s)", rest[len(head):]):
        return "uncertainty, range or list"
    del after
    value = float(m.group(1).replace(",", "").replace("−", "-"))
    method = (m.group(4) or "").split()
    method = method[0].rstrip(",;:") if method else ""
    method = re.sub(r"[\[\]=;@]", "", method)
    if method.lower() in ("table", "fig", "fig.", "ref", "eq", "with", "and", "at"):
        method = ""
    return value, norm_unit(m.group(2)), m.group(3), method


def sanitize(label):
    s = re.sub(r"[=;@\[\]]", "", label.strip())
    return re.sub(r"\s+", "_", s).strip("_")


# --- label vocabularies ------------------------------------------------------
PES_POINT = re.compile(r"\b(TS\d*|transition state|MECI|MECP|CI\d*|conical|STC|ISC point|"
                       r"min(?:imum|ima)?|Min|intermediate|Int\d*|product|reactant|"
                       r"complex|adduct|IRC|LIIC|scan|path|conformer|isomer|rotamer|"
                       r"total|absolute|SCF|interaction|binding|stabili[sz]ation|"
                       r"relative|reaction|ZPE|ZPVE|enthalpy|Gibbs|free energy|"
                       r"geometry|geom|structure|at\s|v\d|v=|vib|E_?v\b|diss|crossing|asymptot|"
                       r"limit|channel|fragment|rel(?:\b|_|\.)|@|\d\s?K\b)"
                       r"|\s\+\s|[a-z0-9]\+\d?[A-Z][a-z]?\d", re.I)
GROUND = re.compile(r"^(S0|X|ground|GS)$|^X[ \d]", re.I)
STATE_NUM = re.compile(r"(?<![A-Za-z])[STDQ][1-9]\d*(?!\d*\s*K)\b")
# A term symbol or irrep with its multiplicity: 1A2, 3B1u, 4T2g, 1 1B2, 2^2A1,
# 4F5/2, 7F0, 3P0, A1Pi, b1Sigma+, (2)3Sigma+. The irrep letter may be followed
# by digits, g/u and primes, which is why a plain \b after it misses "1A2".
TERM = re.compile(r"""(?<![A-Za-z0-9])
    (?: (?:\(\d+\)|\d+)[\s_^]?)?  \d[\s^]?
    (?: [ABE]\d?[gu]?['"′″]* | T\d[gu]? | [SPDFGHIKL](?:\d+(?:/\d)?)?[gu]?
      | Sigma | Pi | Delta | Phi | Gamma )
    (?![a-z])
  | (?<![A-Za-z0-9])[A-Za-z]'?\s?\d\s?(?:Sigma|Pi|Delta|Phi|Gamma)
""", re.X)
NUMBERED_ROOT = re.compile(r"^(?:state|root|doublet|quartet|sextet|octet|singlet|"
                           r"triplet|quintet|septet)\s?#?\d+$", re.I)
EXC_WORD = re.compile(r"->|→|pi-?pi\*|n-?pi\*|pipi\*|npi\*|\bpi\*|sigma\*|d-?d\b|\b[ML]{2}CT\b|"
                      r"\bLLCT\b|\bCT\b|Rydberg|excit|absorption|band|vertical|\bVEE\b|"
                      r"transition|\bMC\b|f-?f\b|f-?d\b|4f\d?5d|Q-?band|Soret", re.I)
ADIA = re.compile(r"adiabatic|\badia\b|0-0|\bAEE\b|\bT[e0]\b", re.I)
EMIS = re.compile(r"emission|fluoresc|phosphoresc|\bem\b|\bEem\b", re.I)
CORE = re.compile(r"K-?edge|L-?edge|L[23]-?edge|pre-?edge|\bcore\b|1s\s*(?:->|→)|2p\s*(?:->|→)|XAS|RIXS|XES", re.I)
KD = re.compile(r"\bKD\s?\d+|Kramers", re.I)
SPIN_WORD = re.compile(r"\b(?:HS|LS|IS|high-?spin|low-?spin|intermediate-?spin|"
                       r"singlet|doublet|triplet|quartet|quintet|sextet|septet|octet|"
                       r"S\s?=\s?\d)", re.I)
SPIN_ONLY = re.compile(r"^(?:\d\s?)?(?:HS|LS|IS|high-?spin|low-?spin|intermediate-?spin|"
                       r"singlet|doublet|triplet|quartet|quintet|sextet|septet|octet)"
                       r"(?:\s+state)?$", re.I)
ST_GAP = re.compile(r"^(?:S\d?\s?-\s?T\d?|T\d?\s?-\s?S\d?|E?ST|Delta_?E_?ST|"
                    r"singlet\s?-\s?triplet|triplet\s?-\s?singlet)(?:\b|$)", re.I)
SO_WORD = re.compile(r"spin-?orbit|\bSO\b|fine-?structure|\d/2\s?-\s?\d?\w*\d/2|Omega", re.I)
MAGNETIC = re.compile(r"Orbach|magnet|reversal|Ueff|U_eff|relaxation|blocking|SMM|Raman", re.I)
IE_LBL = re.compile(r"^(?:IP|IE|VIP|AIP|VIE|AIE|ionization|ionisation)\b", re.I)
EA_LBL = re.compile(r"^(?:EA|VEA|AEA|electron affinity)\b", re.I)
IP_ANY = re.compile(r"\b(?:IP|IE|VIP|AIP|VIE|AIE)\b|ioni[sz]ation", re.I)
DE_LBL = re.compile(r"^(De|D_e|D0|D_0|BDE|dissociation energy|bond dissociation)\b", re.I)


def classify_E(label, unit, value):
    if IE_LBL.match(label) or IP_ANY.search(label):
        return "IE"
    if EA_LBL.match(label):
        return "EA"
    m = DE_LBL.match(label)
    if m and re.search(r"\bTS\d*\b|transition state|barrier", label, re.I):
        return None
    if m:
        t = m.group(1).lower().replace("_", "")
        return {"de": "De", "d0": "D0"}.get(t, "BDE")
    if KD.search(label):
        return "EKD"
    if PES_POINT.search(label):
        return None
    if GROUND.match(label.strip()):
        return None
    if SPIN_ONLY.match(label.strip()):
        return "Espin"
    if CORE.search(label):
        return "Ecore"
    if EMIS.search(label):
        return "Eem"
    looks_state = (STATE_NUM.search(label) or TERM.search(label)
                   or EXC_WORD.search(label) or NUMBERED_ROOT.match(label.strip()))
    if not looks_state:
        return None
    if ADIA.search(label):
        return "Eadia"
    return "Eexc"


def classify_gap(label):
    lab = label.strip()
    if PES_POINT.search(lab) and not re.search(r"adiabatic|vertical", lab, re.I):
        return None
    if SO_WORD.search(lab):
        return "ESO"
    if ST_GAP.match(lab):
        return "EST"
    parts = re.split(r"\s?-\s?(?=[A-Za-z0-9(])", lab, maxsplit=1)
    if len(parts) == 2:
        a, b = parts
        st = lambda s: re.match(r"^(?:[ST]\d+|\d?\s?(?:singlet|triplet))\b", s.strip(), re.I)
        if st(a) and st(b):
            ka = a.strip()[0].upper()
            kb = b.strip()[0].upper()
            if {ka, kb} == {"S", "T"}:
                return "EST"
            if re.match(r"^S\d+$", a.strip()) and b.strip().upper() == "S0":
                return "Eexc"
            return None
        if SPIN_WORD.search(a) and SPIN_WORD.search(b):
            return "Espin"
        mult = lambda s: re.match(r"^\(?\d\)?\s?[A-Z]", s.strip())
        if mult(a) and mult(b) and a.strip()[0] != b.strip()[0] and \
                not re.search(r"Sigma|Pi|Delta|Phi", lab):
            return "Espin"
    return None


PARAM_RULES = (
    (re.compile(r"^z\s?J\b", re.I), None),
    (re.compile(r"^2\s?J(?![a-z])"), "2J"),
    (re.compile(r"^J(?:_?\w*|\s.*|\(.*\)|\d+)?$"), "J"),
    (re.compile(r"^(?:10\s?Dq|Delta_?o(?:ct)?|Δo|Δ_o|LF splitting 10Dq)\b", re.I), "10Dq"),
    (re.compile(r"^Dq\b"), "Dq"),
    (re.compile(r"^(?:Racah\s?B|AILFT\s?B|B)(?:\b|$)(?![\s_]?[\^(\d_/])"), "RacahB"),
    (re.compile(r"^(?:Racah\s?C|AILFT\s?C|C)(?:\b|$)(?![\s_]?[\^(\d_/])"), "RacahC"),
    (re.compile(r"^(?:AILFT\s?)?(?:zeta|ζ)(?:_?\w*)?\b|^SOC constant", re.I), "zeta"),
    (re.compile(r"^(?:r_?e|R_?e)(?:\b|_|$)"), "re"),
    (re.compile(r"^(?:w_?e[\s_]?x_?e|omega_?e[\s_]?x_?e|ωe\s?xe|wexe)", re.I), "wexe"),
    (re.compile(r"^(?:w_?e|omega_?e|ωe)(?:\b|_|$)", re.I), "we"),
    (re.compile(r"^B_?e(?:\b|_|$)"), "Be"),
    (re.compile(r"^(?:D_?e)(?:\b|_|$)"), "De"),
    (re.compile(r"^(?:D_?0)(?:\b|_|$)"), "D0"),
    (re.compile(r"^(?:IP|IE|ionization energy|ionisation energy)\b", re.I), "IE"),
    (re.compile(r"^(?:EA|electron affinity)\b", re.I), "EA"),
)
PARAM_CAPS = {"RacahB": (50, 2500), "RacahC": (200, 10000), "zeta": (1, 10000),
              "10Dq": (100, 60000), "we": (1, 5000), "wexe": (0.01, 200),
              "Be": (0.001, 100), "re": (0.3, 6.0), "J": (-50000, 50000),
              "2J": (-50000, 50000)}


def param_key(label):
    for pat, key in PARAM_RULES:
        if pat.search(label.strip()):
            return key
    return None


def state_of(label, stem):
    """What is left of a param label once its quantity name is removed."""
    rest = re.sub(stem, "", label.strip(), count=1).strip(" _,:")
    return sanitize(rest)


STEMS = {"J": r"^J_?", "2J": r"^2\s?J_?", "10Dq": r"^\S+", "Dq": r"^Dq",
         "RacahB": r"^(?:Racah\s?|AILFT\s?)?B", "RacahC": r"^(?:Racah\s?|AILFT\s?)?C",
         "zeta": r"^(?:AILFT\s?)?(?:zeta|ζ|SOC constant)", "re": r"^[rR]_?e",
         "wexe": r"^\S*?x_?e|^(?:w_?e|omega_?e)[\s_]?x_?e", "we": r"^(?:w_?e|omega_?e|ωe)", "Be": r"^B_?e",
         "De": r"^D_?e", "D0": r"^D_?0", "IE": r"^\S+", "EA": r"^\S+"}


def convert(key, value, unit):
    """Value in the key's canonical unit, or a refusal string."""
    want = DERIVED[key]
    if want == NONE:
        return value if not unit else "unit %r on a dimensionless key" % unit
    if want == ANG:
        f = TO_ANG.get(unit)
        return value * f if f else "length unit %r" % (unit or "missing")
    if unit == "nm":
        if key not in ("Eexc", "Eadia", "Eem", "Ecore") or value <= 0:
            return "nm only converts a transition energy"
        e = NM_EV / value
        return e if want == EV else e * 8065.54429
    f = TO_EV.get(unit)
    if f is None:
        return "energy unit %r" % (unit or "missing")
    e = value * f
    return e if want == EV else e * 8065.54429


def derive(row):
    """{(key, source): (value, unit)} and a list of refusal reasons."""
    found = defaultdict(set)
    refused = []
    for entry in split_entries(row.get(ESD) or ""):
        m = ENTRY.match(entry)
        if not m:
            continue
        kind, label, rest = m.group(1), m.group(2), m.group(3)
        pv = parse_value(rest)
        if isinstance(pv, str):
            refused.append(pv)
            continue
        value, unit, src, method = pv
        state = sanitize(label)
        if kind == "f":
            key = "f"
            if not 0 <= value <= 10:
                refused.append("f outside 0..10")
                continue
            unit = ""
        elif kind == "E":
            key = classify_E(label, unit, value)
        elif kind == "gap":
            key = classify_gap(label)
        elif kind == "barrier":
            key = None if MAGNETIC.search(label) or unit in ("k",) else "Ea"
        else:
            key = param_key(label)
            if key:
                state = state_of(label, STEMS[key])
            if key == "Dq":
                key, value = "10Dq", value * 10
            if key in ("J", "2J") and not unit:
                unit = "cm-1"
        if key is None:
            refused.append("%s label not classified" % kind)
            continue
        if unit in ("eh", "ha", "hartree", "au", "a.u.") and abs(value) * 27.2 > 50:
            refused.append("total energy in hartree")
            continue
        v = convert(key, value, unit)
        if isinstance(v, str):
            refused.append(v)
            continue
        if key in ("Eexc", "Eadia", "Eem", "Ecore", "EKD", "IE", "EA", "De", "D0", "BDE", "Ea") and v <= 0:
            refused.append("%s not positive" % key)
            continue
        if v == 0 and key not in ("J", "2J"):
            refused.append("zero")
            continue
        lo_hi = PARAM_CAPS.get(key)
        if lo_hi and not lo_hi[0] <= v <= lo_hi[1]:
            refused.append("%s = %g outside %s" % (key, v, lo_hi))
            continue
        if key in ("Eexc", "Eadia", "Eem", "Espin", "EST", "IE", "EA") and abs(v) > 60:
            refused.append("%s above 60 eV" % key)
            continue
        if key == "Ecore" and not 40 <= v <= 20000:
            # a "2p->t2g" at 7 eV is a ligand-to-metal charge transfer, and a
            # few eV labelled 1s-> is a valence model; neither is a core edge
            refused.append("Ecore outside 40 eV..20 keV")
            continue
        name = key + ("[%s]" % method if method and src == "calc" else "")
        if key in ("f",) or state:
            name += "@" + state if state else ""
        if not state and key in ("Eexc", "Eadia", "Eem", "Ecore", "EKD", "Ea", "EST", "Espin", "ESO"):
            refused.append("%s has no state label" % key)
            continue
        found[(name, src)].add(num(v, key))
    out = {}
    for (name, src), vals in found.items():
        if len(vals) > 1:
            refused.append("two values for one key")
            continue
        out[(name, src)] = vals.pop()
    return out, refused


def is_derived(key):
    return tp.base_key(key) in DERIVED


def num(v, key):
    """A converted value as plain decimal text, never exponent notation.

    The site and tools_properties.parse() read `-?digits[.digits]` only, so
    5.8e-7 would be read as 5.8 with a unit of "e-7". Energies keep 4
    decimals in eV (0.1 meV), lengths 4 in Angstrom, cm-1 values 2; an
    oscillator strength keeps 4 significant figures however small it is.
    """
    if DERIVED[key] == NONE:
        text = "%.4g" % v
        if "e" in text:
            text = "%.12f" % float(text)
    else:
        text = "%.*f" % ({EV: 4, ANG: 4}.get(DERIVED[key], 2), v)
    text = text.rstrip("0").rstrip(".") if "." in text else text
    return "0" if text in ("-0", "") else text


def entry(name, src, value):
    unit = DERIVED[tp.base_key(name)]
    return "%s=%s%s %s" % (name, value, " " + unit if unit else "", src)


def merged(row, derived):
    """The row's properties with every derived key replaced by `derived`.

    Existing entries are kept as their original text, not re-serialised:
    tools_properties.fmt() prints with %g, which would round a hand-written
    gz=17.89471 to 17.8947 and turn 3.82e-06 into something parse() misreads.
    Derived entries follow, in key order.
    """
    keep = [p.strip() for p in (row.get(tp.COLUMN) or "").split(";")
            if p.strip() and not is_derived(p.strip().split("=", 1)[0])]
    order = {k: i for i, k in enumerate(ORDER)}
    new = [entry(n, s, v) for (n, s), v in sorted(
        derived.items(), key=lambda kv: (order[tp.base_key(kv[0][0])], kv[0][0],
                                         tp.SOURCE_ORDER.index(kv[0][1])))]
    return "; ".join(keep + new)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--sample", type=int, metavar="N")
    ap.add_argument("--key", help="with --sample, only entries of this key")
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args(argv)

    csv.field_size_limit(10 ** 9)
    with DB.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        fields = reader.fieldnames
        rows = list(reader)

    results = [(r, *derive(r)) for r in rows]
    if args.sample:
        pool = [(r, k, v) for r, d, _ in results for k, v in d.items()
                if not args.key or tp.base_key(k[0]) == args.key]
        for r, k, v in random.Random(args.seed).sample(pool, min(args.sample, len(pool))):
            print("%-16s %s" % (r["entry_id"], entry(k[0], k[1], v)))
        return 0

    keys = Counter()
    papers = defaultdict(set)
    for r, d, _ in results:
        for k in d:
            keys[tp.base_key(k[0])] += 1
            papers[tp.base_key(k[0])].add(r["reference_doi"])
    reasons = Counter(x for _, _, rs in results for x in rs)
    rows_with = sum(1 for _, d, _ in results if d)
    print("%d rows; %d carry at least one derived key" % (len(rows), rows_with))
    for k in ORDER:
        if keys[k]:
            print("   %-7s %6d entries  %5d papers" % (k, keys[k], len(papers[k])))
    print("\nrefused:")
    for reason, n in reasons.most_common(15):
        print("   %6d  %s" % (n, reason))
    if args.dry_run:
        print("\ndry run - nothing written")
        return 0

    changed = 0
    for r, d, _ in results:
        new = merged(r, d)
        if new != (r.get(tp.COLUMN) or ""):
            r[tp.COLUMN] = new
            changed += 1
    tmp = DB.with_suffix(".csv.tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, DB)
    print("\nwrote %d rows (%d changed)" % (len(rows), changed))
    return 0


if __name__ == "__main__":
    sys.exit(main())
