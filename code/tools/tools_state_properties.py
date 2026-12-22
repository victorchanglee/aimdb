"""Move state-energy and spectroscopic entries from
`electronic_structure_description` into `properties`.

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

This tool classifies each entry by its label and MOVES it (user ruling
2026-12-14: a first version that copied them left every value stored twice):

    E(S1 1B2 pi-pi*)=33770 cm-1 calc MS-CASPT2
      -> Eexc[MS-CASPT2]@S1 1B2 pi-pi*=33770 cm-1 calc

The label, the printed value and unit, and the method text after the source
are kept verbatim, and an entry moves only if to_entry() rebuilds it character
for character, so moving loses nothing. The key's common unit (below) is not
stored; canonical() and the site compute it. inflate() writes the moved
entries back, which is what claim-review `prepare` shows the agents, and
every --apply starts from the inflated text, so a rule change re-keys or
returns entries and a run on unchanged data is a no-op. The magnetic keys
are never touched.

Keys and their common units:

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

What stays in electronic_structure_description, because a wrong number is
worse than a missing one:
  * a list of values (8.52/8.48), or text inside the value -- a printed
    range, bound, approximation or uncertainty is kept as printed;
  * an E() whose label names a geometry or a reaction-path point (TS, MECI,
    CI, minimum, intermediate, product, scan) -- a relative energy on a
    surface, not an excitation;
  * an E() in hartree with a magnitude above 50 eV (a total energy);
  * zero (the reference state) and, for excitations, negative values;
  * a barrier in a magnetic context (that is Ueff, a magnetic key);
  * anything whose label the rules below do not recognise.
  * two entries that would become the same key, state, method and source;
  * an entry that cannot be stored verbatim: a printed conversion aside, a
    thousands comma, or `=`, `;`, `@` or brackets in its label or method
    text.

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
         "kcal mol-1": "kcal/mol", "kcal mol1": "kcal/mol",
         "kj mol-1": "kj/mol", "kj mol1": "kj/mol",
         "e_h": "eh", "hartrees": "hartree", "ångström": "å", "angstroms": "angstrom"
         }.get(u, u)
    return u


VALUE_REST = re.compile(r"^(%s)(?:\s+(k(?:cal|J) mol-?1|[^\s(]+))?(?:\s+\([^()]*\))?"
                        r"\s+(calc|exp)\b\s*(.*)$" % tp.VALUE)


def parse_value(rest):
    """(central, low, high, unit, source, method) or a refusal reason string.

    The value is anything tools_properties.VALUE accepts -- one number, or a
    printed range, bound, approximation or uncertainty (user request
    2026-12-14: show the reported range rather than drop it). A list is not
    a value. For classification only, a thousands comma and a Unicode minus
    are read through; such an entry still cannot move, because it would not
    come back out verbatim.
    """
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", rest.strip()).replace("\u2212", "-")
    m = VALUE_REST.match(text)
    if not m:
        return "not a single value with a source (a list, or text in the value)"
    central, lo, hi, _ = tp.bounds(m.group(1))
    method = (m.group(4) or "").split()
    method = method[0].rstrip(",;:") if method else ""
    method = re.sub(r"[\[\]=;@]", "", method)
    if method.lower() in ("table", "fig", "fig.", "ref", "eq", "with", "and", "at"):
        method = ""
    return central, lo, hi, norm_unit(m.group(2)), m.group(3), method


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
    (?: [ABE]\d?[gu]?['"′″]* | T\d?[gu]?(?![A-Z]) | [SPDFGHIKL](?:\d+(?:/\d)?)?[gu]?
      | Sigma | Pi | Delta | Phi | Gamma )
    (?![a-z])
  | (?<![A-Za-z0-9])[A-Za-z]'?\s?\d\s?(?:Sigma|Pi|Delta|Phi|Gamma)
  # a letter-prefixed term, a4D, b3T1g, c3A2, A2A1; an upper-case prefix only
  # with an irrep, so C2H4 and B3LYP are not read as states
  | (?<![A-Za-z0-9])[a-z]'?\d(?:[ABE]\d?[gu]?['"′″]*|T\d?[gu]?(?![A-Z])|[SPDFGHIK](?:\d+(?:/\d)?)?[gu]?)(?![A-Za-z])
  | (?<![A-Za-z0-9])[A-Z]'?\d(?:[ABE]\d?[gu]?['"′″]*|T\d?[gu]?(?![A-Z]))(?![A-Za-z])
""", re.X)
# Labels that name an excited level without a term symbol: Hund's case (c)
# b 0+ and Omega 1, spin-orbit levels SO7 / SOC3 / SO level 3, atomic J
# levels J 3/2, configurations 5d1 / c3-5d4 / 4f2 no SOC, and irreps with
# their g/u parity alone, Ag, Bu+, B1u (polyene and centrosymmetric states).
LEVEL = re.compile(r"""^(?:
    [A-Za-z]'?\s\d[+-]?$
  | Omega\s?\d
  | SOC?\s?(?:level\s?)?\d+\b
  | J\s\d+(?:/2)?\b
  | (?:lowest\s|c\d+-)?\d[df]\d+(?:\s(?:no\s)?SOC)?$
  | \d?\s?[AB]\d?[gu][+-]?(?:\s(?:abs|vertical))?$
)""", re.X)
NUMBERED_ROOT = re.compile(r"^(?:lowest\s)?(?:state|root|doublet|quartet|sextet|octet|singlet|"
                           r"triplet|quintet|septet)(?:-?root)?\s?#?\d+$", re.I)
EXC_WORD = re.compile(r"->|→|pi-?pi\*|n-?pi\*|pipi\*|npi\*|\bpi\*|sigma\*|d-?d\b|\b[A-Z]?[ML]{2}CT\d*\b|"
                      r"\bES\d+\b|\bLE\b|"
                      r"\bLLCT\b|\bCT\b|Rydberg|excit|absorption|band|vertical|\bVEE\b|"
                      r"transition|\bMC\b|f-?f\b|f-?d\b|4f\d?5d|Q-?band|Soret", re.I)
ADIA = re.compile(r"adiabatic|\badiab?\b|0-0|\bAEE\b|\bT[e0]\b", re.I)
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
SO_WORD = re.compile(r"spin-?orbit|\bSO\b|^SO_|fine-?structure|\d/2\s?-\s?\d?\w*\d/2|Omega"
                     r"|^(\d[SPDFGHI])\d\s?-\s?\1\d$", re.I)
MAGNETIC = re.compile(r"Orbach|magnet|reversal|Ueff|U_eff|relaxation|blocking|SMM|Raman", re.I)
IE_LBL = re.compile(r"^(?:IP|IE|VIP|AIP|VIE|AIE|ionization|ionisation)\b", re.I)
EA_LBL = re.compile(r"^(?:EA|VEA|AEA|electron affinity)\b", re.I)
IP_ANY = re.compile(r"\b(?:IP|IE|VIP|AIP|VIE|AIE)\d?\b|ioni[sz]ation", re.I)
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
    looks_state = (STATE_NUM.search(label) or TERM.search(label) or LEVEL.match(label.strip())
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


def classify(kind, label, value, unit):
    """(key, None) for an entry this tool owns, or (None, refusal reason)."""
    if kind == "f":
        if not 0 <= value <= 10:
            return None, "f outside 0..10"
        return ("f", None) if not unit else (None, "unit on an oscillator strength")
    if kind == "E":
        key = classify_E(label, unit, value)
    elif kind == "gap":
        key = classify_gap(label)
    elif kind == "barrier":
        key = None if MAGNETIC.search(label) or unit in ("k",) else "Ea"
    else:
        key = param_key(label)
        if key == "Dq":
            # stored as printed would put a Dq under the 10Dq key
            return None, "Dq is not 10Dq"
        if key in ("J", "2J") and not unit:
            unit = "cm-1"
    if key is None:
        return None, "%s label not classified" % kind
    if unit in ("eh", "ha", "hartree", "au", "a.u.") and abs(value) * 27.2 > 50:
        return None, "total energy in hartree"
    v = convert(key, value, unit)
    if isinstance(v, str):
        return None, v
    if key in ("Eexc", "Eadia", "Eem", "Ecore", "EKD", "IE", "EA", "De", "D0", "BDE", "Ea") and v <= 0:
        return None, "%s not positive" % key
    if v == 0 and key not in ("J", "2J"):
        return None, "zero"
    lo_hi = PARAM_CAPS.get(key)
    if lo_hi and not lo_hi[0] <= v <= lo_hi[1]:
        return None, "%s = %g outside %s" % (key, v, lo_hi)
    if key in ("Eexc", "Eadia", "Eem", "Espin", "EST", "IE", "EA") and abs(v) > 60:
        return None, "%s above 60 eV" % key
    if key == "Ecore" and not 40 <= v <= 20000:
        # a "2p->t2g" at 7 eV is a ligand-to-metal charge transfer, and a
        # few eV labelled 1s-> is a valence model; neither is a core edge
        return None, "Ecore outside 40 eV..20 keV"
    return key, None


# The ESD entry type a key is written back as. A key reached from more than
# one type (De from E() and from param()) takes the commoner one; an entry of
# the other type does not round-trip and so is not moved.
KIND_OF = {k: "E" for k in ("Eexc", "Eadia", "Eem", "Ecore", "EKD", "IE", "EA", "BDE")}
KIND_OF.update({k: "gap" for k in ("EST", "Espin", "ESO")})
KIND_OF.update({k: "param" for k in ("De", "D0", "re", "we", "wexe", "Be", "J", "2J",
                                     "10Dq", "RacahB", "RacahC", "zeta")})
KIND_OF.update({"f": "f", "Ea": "barrier"})
# A param() whose label is exactly the quantity's name needs no state tag.
PARAM_NAME = {"RacahB": "B", "RacahC": "C", "J": "J", "2J": "2J", "zeta": "zeta",
              "10Dq": "10Dq", "re": "re", "we": "we", "wexe": "wexe", "Be": "Be",
              "De": "De", "D0": "D0"}
# What a moved entry may contain: no character the packed grammar reserves.
PLAIN = re.compile(r"^[^=;@\[\]]*$")
REST = re.compile(r"^(%s)(?: (k(?:cal|J) mol-?1|[^\s(]+))? (calc|exp)(?: (.+))?$" % tp.VALUE)


def kind_of(key, label):
    if key == "Espin" and SPIN_ONLY.match(label.strip()):
        return "E"
    return KIND_OF[key]


def to_property(key, label, value, unit, src, tail):
    name = key + ("[%s]" % tail if tail else "")
    if not (KIND_OF[key] == "param" and label == PARAM_NAME.get(key)):
        name += "@" + label
    return "%s=%s%s %s" % (name, value, " " + unit if unit else "", src)


PROP = re.compile(r"^(?P<key>[^\[@=]+)(?:\[(?P<tail>[^\]]*)\])?(?:@(?P<label>[^=]*))?"
                  r"=(?P<value>%s)(?: (?P<unit>%s))? (?P<src>calc|exp)$" % (tp.VALUE, tp.UNIT))


def to_entry(prop):
    """The electronic_structure_description entry a moved property came from."""
    m = PROP.match(prop.strip())
    if not m or m["key"] not in DERIVED:
        return None
    key = m["key"]
    label = m["label"] if m["label"] is not None else PARAM_NAME.get(key, key)
    return "%s(%s)=%s%s %s%s" % (kind_of(key, label), label, m["value"],
                                 " " + m["unit"] if m["unit"] else "", m["src"],
                                 " " + m["tail"] if m["tail"] else "")


def moves(row):
    """[(esd_entry, property_entry)] for every entry this row can give up, and
    the refusal reasons for the rest.

    An entry moves only if it classifies, passes every guard, and comes back
    out of to_entry() as exactly the text it went in as -- so nothing the paper
    printed (unit, method, qualifier, label) is lost by moving it, and
    prepare can show a review exactly what was there. Two entries that would
    become the same key, method, state and source both stay.
    """
    out, refused = [], []
    for entry in split_entries(row.get(ESD) or ""):
        m = ENTRY.match(entry)
        if not m:
            continue
        kind, label, rest = m.group(1), m.group(2), m.group(3)
        pv = parse_value(rest)
        if isinstance(pv, str):
            refused.append(pv)
            continue
        value, lo, hi, unit, src, _ = pv
        key, why = classify(kind, label, value, unit)
        # every printed bound must pass the same guards as the central value:
        # a range reaching below zero is not an excitation energy
        for b in (lo, hi):
            if key is not None and b is not None and b != value:
                k2, why2 = classify(kind, label, b, unit)
                if k2 != key:
                    key, why = None, why2 or "a bound classifies differently"
        if key is None:
            refused.append(why)
            continue
        r = REST.match(rest)
        if not r or not PLAIN.match(label) or not PLAIN.match(r.group(4) or ""):
            refused.append("not storable verbatim (printed aside, separator or "
                           "reserved character)")
            continue
        prop = to_property(key, label, r.group(1), r.group(2) or "", r.group(3),
                           r.group(4) or "")
        if to_entry(prop) != entry:
            refused.append("stored as %s() but written as %s()" % (kind_of(key, label), kind))
            continue
        out.append((entry, prop))
    seen = Counter(tp.parse(p).popitem()[0] for _, p in out)
    kept = [(e, p) for e, p in out if seen[tp.parse(p).popitem()[0]] == 1]
    refused += ["two entries would share one key"] * (len(out) - len(kept))
    return kept, refused


def is_derived(key):
    return tp.base_key(key) in DERIVED


def inflate(row):
    """The row's electronic_structure_description with its moved entries
    written back, for a claim review. Agents see the paper's whole state
    description; apply drops these keys and the next --apply moves them again."""
    back = [to_entry(p.strip()) for p in (row.get(tp.COLUMN) or "").split(";")
            if p.strip() and is_derived(p.strip().split("=", 1)[0])]
    back = [b for b in back if b]
    text = (row.get(ESD) or "").strip()
    return "; ".join(([text] if text else []) + back)


def canonical(prop):
    """(central, low, high, qualifier, unit) in the key's common unit for a
    moved property, or None. nm converts inversely, so low and high may swap."""
    m = PROP.match(prop.strip())
    if not m or m["key"] not in DERIVED:
        return None
    key = m["key"]
    unit = norm_unit(m["unit"])
    if key in ("J", "2J") and not unit:
        unit = "cm-1"
    central, lo, hi, q = tp.bounds(m["value"])
    out = [convert(key, x, unit) if x is not None else None for x in (central, lo, hi)]
    if any(isinstance(x, str) for x in out):
        return None
    return out[0], out[1], out[2], q, DERIVED[key]


def without_moved(row):
    """The row's properties minus every key this tool owns."""
    keep = [p.strip() for p in (row.get(tp.COLUMN) or "").split(";")
            if p.strip() and not is_derived(p.strip().split("=", 1)[0])]
    return "; ".join(keep)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true",
                      help="move every movable entry into properties")
    mode.add_argument("--sample", type=int, metavar="N")
    ap.add_argument("--key", help="with --sample, only entries of this key")
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args(argv)

    csv.field_size_limit(10 ** 9)
    with DB.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        fields = reader.fieldnames
        rows = list(reader)

    # Every run starts from the whole state description: entries moved by an
    # earlier run are written back and classified again, so a change to the
    # rules re-keys or returns them, and a run on unchanged data is a no-op.
    before = {id(r): (r[ESD], r.get(tp.COLUMN) or "") for r in rows}
    for r in rows:
        r[ESD] = inflate(r)
        r[tp.COLUMN] = without_moved(r)
    results = [(r, *moves(r)) for r in rows]
    if args.sample:
        pool = [(r, e, p) for r, mv, _ in results for e, p in mv
                if not args.key or tp.base_key(p.split("=", 1)[0]) == args.key]
        for r, e, p in random.Random(args.seed).sample(pool, min(args.sample, len(pool))):
            print("%-16s %s\n%16s -> %s" % (r["entry_id"], e, "", p))
        return 0

    keys, papers = Counter(), defaultdict(set)
    for r, mv, _ in results:
        for _, p in mv:
            k = tp.base_key(p.split("=", 1)[0])
            keys[k] += 1
            papers[k].add(r["reference_doi"])
    reasons = Counter(x for _, _, rs in results for x in rs)
    print("%d rows; %d give up at least one entry, %d entries in all"
          % (len(rows), sum(1 for _, mv, _ in results if mv), sum(keys.values())))
    for k in ORDER:
        if keys[k]:
            print("   %-7s %6d entries  %5d papers" % (k, keys[k], len(papers[k])))
    print("\nleft in electronic_structure_description:")
    for reason, n in reasons.most_common(15):
        print("   %6d  %s" % (n, reason))
    if args.dry_run:
        print("\ndry run - nothing written")
        return 0

    emptied = 0
    for r, mv, _ in results:
        if not mv:
            continue
        gone = {e for e, _ in mv}
        left = [e for e in split_entries(r[ESD]) if e not in gone]
        r[ESD] = "; ".join(left)
        emptied += not left
        props = [p.strip() for p in (r.get(tp.COLUMN) or "").split(";") if p.strip()]
        r[tp.COLUMN] = "; ".join(props + [p for _, p in mv])
    changed = sum(1 for r in rows if (r[ESD], r.get(tp.COLUMN) or "") != before[id(r)])
    tmp = DB.with_suffix(".csv.tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, DB)
    print("\nwrote %d rows (%d changed, %d left with an empty "
          "electronic_structure_description)" % (len(rows), changed, emptied))
    return 0


if __name__ == "__main__":
    sys.exit(main())
