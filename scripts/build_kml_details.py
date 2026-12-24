#!/usr/bin/env python3
"""Extract per-division detail from the "Australian federal electorates" KML.

The KML carries far more per-seat information than the AEC results CSVs the
app was built on: the *current* sitting member and party (after by-elections
and defections), side in parliament and ministerial role, runner-up, margin
and margin category, two-party swing, turnout, formal votes, the full
first-preference breakdown, and declared candidate/party donations.

Only the attributes are used; the app keeps its own AEC boundary GeoJSON.

Usage:
    python scripts/build_kml_details.py [path/to/australian-electorates.kml]

Default input:  build_cache/australian-electorates.kml
Output:         data/seat_details.json   (keyed by division name)

Standard library only.
"""
from __future__ import annotations

import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_KML = ROOT / "build_cache" / "australian-electorates.kml"
OUT_PATH = ROOT / "data" / "seat_details.json"
NS = {"k": "http://www.opengis.net/kml/2.2"}

# KML party names (current party) -> AEC abbreviations used by the app.
PARTY_ABBR = {
    "Labor": "ALP",
    "Liberal": "LP",
    "LNP": "LNP",
    "Nationals": "NP",
    "Greens": "GRN",
    "Independent": "IND",
    "One Nation": "ON",
    "Katter's Australian": "KAP",
    "Centre Alliance": "XEN",
}

RE_CANDIDATE = re.compile(r"^(?P<name>.*) \((?P<party>.*)\) (?P<pct>[\d.]+)%$")
RE_MARGIN = re.compile(r"^(?P<pts>[\d.]+) points, (?P<cls>.+)$")
RE_SWING = re.compile(r"^(?P<pts>[\d.]+) points (?P<dir>to|away from) Labor$")
RE_PREF = re.compile(r"^(?P<party>.+): (?P<votes>[\d,]+) \((?P<pct>[\d.]+)%\)$")
RE_DON_TOTAL = re.compile(
    r"^\$(?P<amt>[\d,]+) in total, from (?P<n>\d+) of (?P<of>\d+) candidate returns?$")
RE_CAND_DON = re.compile(
    r"^(?P<cand>.+) \((?P<party>.+)\): \$(?P<amt>[\d,]+) from (?P<donors>[\d,]+) donors?$")
RE_NAMED = re.compile(r"^(?P<donor>.+): \$(?P<amt>[\d,]+) to (?P<to>.+)$")
RE_PARTY_MONEY = re.compile(
    r"^(?P<party>.+), all branches: \$(?P<total>[\d,]+) total receipts, "
    r"including \$(?P<don>[\d,]+) itemised as donations\.")
RE_ANNUAL = re.compile(r"^\$(?P<amt>[\d,]+) from (?P<donors>[\d,]+) donor\(s\)$")


def num(s: str) -> int:
    return int(s.replace(",", ""))


def must(regex: re.Pattern, text: str, where: str) -> re.Match:
    m = regex.match(text)
    if not m:
        raise ValueError(f"{where}: unexpected format {text!r}")
    return m


def numbered(data: dict, prefix: str) -> list[str]:
    """Values of '<prefix> #1', '<prefix> #2', … in order."""
    out, i = [], 1
    while f"{prefix} #{i}" in data:
        out.append(data[f"{prefix} #{i}"])
        i += 1
    return out


def donations(data: dict, event: str, where: str) -> dict | None:
    total_key = f"{event} donations declared by candidates"
    if total_key not in data:
        return None
    t = must(RE_DON_TOTAL, data[total_key], where)
    cands = []
    for v in numbered(data, f"{event} candidate donations"):
        m = must(RE_CAND_DON, v, where)
        cands.append({"candidate": m["cand"], "party": m["party"],
                      "amount": num(m["amt"]), "donors": num(m["donors"])})
    named = []
    for v in numbered(data, f"{event} largest named donor"):
        m = must(RE_NAMED, v, where)
        named.append({"donor": m["donor"], "amount": num(m["amt"]),
                      "recipient": m["to"]})
    return {"total": num(t["amt"]), "returns_with_donations": int(t["n"]),
            "returns": int(t["of"]), "candidates": cands, "named_donors": named}


def parse_placemark(pm: ET.Element) -> tuple[str, dict]:
    name = pm.findtext("k:name", namespaces=NS).strip()
    d = {e.get("name"): (e.findtext("k:value", default="", namespaces=NS) or "").strip()
         for e in pm.findall("k:ExtendedData/k:Data", NS)}

    winner = must(RE_CANDIDATE, d["2025 winner"], name)
    runner = must(RE_CANDIDATE, d["2025 runner-up"], name)
    margin = must(RE_MARGIN, d["2025 margin"], name)

    swing = None
    if d.get("2025 two-party swing"):
        s = must(RE_SWING, d["2025 two-party swing"], name)
        swing = float(s["pts"]) * (1 if s["dir"] == "to" else -1)

    prefs = []
    for v in numbered(d, "2025 first preferences"):
        m = must(RE_PREF, v, name)
        prefs.append({"party": m["party"], "votes": num(m["votes"]),
                      "pct": float(m["pct"])})

    annual = {}
    for k, v in d.items():
        if k.startswith("MP's own annual return "):
            m = must(RE_ANNUAL, v, name)
            annual[k.rsplit(" ", 1)[-1]] = {"amount": num(m["amt"]),
                                            "donors": num(m["donors"])}

    party_money = None
    if d.get("Party-wide money 2024-25"):
        m = must(RE_PARTY_MONEY, d["Party-wide money 2024-25"], name)
        party_money = {"party": m["party"], "total_receipts": num(m["total"]),
                       "itemised_donations": num(m["don"]),
                       "text": d["Party-wide money 2024-25"]}

    party = d["Party"]
    if party not in PARTY_ABBR:
        raise ValueError(f"{name}: unknown party {party!r}; add it to PARTY_ABBR")

    return name, {
        "state": d["State"],
        "sitting_mp": d["Sitting MP"],
        "current_party": party,
        "current_party_ab": PARTY_ABBR[party],
        "side": d["Side in Parliament"],
        "role": d.get("Role") or None,
        "note": d.get("Note") or None,
        "winner": winner["name"],
        "winner_party": winner["party"],
        "winner_tcp_pct": float(winner["pct"]),
        "runner_up": runner["name"],
        "runner_up_party": runner["party"],
        "runner_up_tcp_pct": float(runner["pct"]),
        "margin_pts": float(margin["pts"]),
        "margin_class": margin["cls"],
        "swing_to_labor": swing,
        "turnout_pct": float(d["2025 turnout"].rstrip("%")),
        "formal_votes": num(d["2025 formal votes"]),
        "first_prefs": prefs,
        "donations_2025": donations(d, "2025", name),
        "donations_2026_by_election": donations(d, "2026 by-election", name),
        "mp_annual_returns": dict(sorted(annual.items())) or None,
        "party_money_2024_25": party_money,
        "about_donations": d.get("About the donations") or None,
        "sources": d.get("Sources") or None,
    }


def main(argv: list[str]) -> None:
    kml = Path(argv[1]) if len(argv) > 1 else DEFAULT_KML
    root = ET.parse(kml).getroot()
    seats = dict(parse_placemark(pm) for pm in root.iter(f"{{{NS['k']}}}Placemark"))
    OUT_PATH.write_text(
        json.dumps(dict(sorted(seats.items())), ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8")
    print(f"Wrote {len(seats)} divisions to {OUT_PATH.relative_to(ROOT)} "
          f"({OUT_PATH.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main(sys.argv)
