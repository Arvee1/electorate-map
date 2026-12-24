"""Interactive map of the 2025 Australian federal election results by division.

Run with:  streamlit run app.py
"""
from __future__ import annotations

import json
from html import escape
from pathlib import Path

import altair as alt
import branca.colormap as cm
import folium
import pandas as pd
import streamlit as st
from streamlit_folium import folium_static

DATA_DIR = Path(__file__).parent / "data"
GEOJSON_PATH = DATA_DIR / "electorates.geojson"
RESULTS_PATH = DATA_DIR / "results.csv"
DETAILS_PATH = DATA_DIR / "seat_details.json"

AUSTRALIA_CENTRE = (-25.6, 134.4)
DEFAULT_ZOOM = 4
MAP_HEIGHT = 620

# Colours per party (AEC party abbreviations).
PARTY_COLOURS = {
    "ALP": "#E13940",   # Australian Labor Party
    "LP": "#1B4F9C",    # Liberal
    "LNP": "#0A2A5E",   # Liberal National Party (Qld)
    "NP": "#007A33",    # The Nationals
    "GRN": "#8CC63F",   # The Greens
    "KAP": "#7B1E3B",   # Katter's Australian Party
    "XEN": "#F2C230",   # Centre Alliance
    "ON": "#F58220",    # Pauline Hanson's One Nation
    "IND": "#808080",   # Independent
}
DEFAULT_COLOUR = "#999999"

# Party names as written in the KML first-preference breakdown.
PARTY_NAME_COLOURS = {
    "Labor": PARTY_COLOURS["ALP"],
    "Liberal": PARTY_COLOURS["LP"],
    "LNP": PARTY_COLOURS["LNP"],
    "Country Liberal": PARTY_COLOURS["LP"],
    "Nationals": PARTY_COLOURS["NP"],
    "Greens": PARTY_COLOURS["GRN"],
    "Katter's Australian": PARTY_COLOURS["KAP"],
    "Centre Alliance": PARTY_COLOURS["XEN"],
    "One Nation": PARTY_COLOURS["ON"],
    "Independent": PARTY_COLOURS["IND"],
    "Independent(s)": PARTY_COLOURS["IND"],
}
OTHER_PARTY_COLOUR = "#BBBBBB"

MARGIN_CLASSES = ["marginal", "fairly safe", "safe"]
MARGIN_COLOURS = {"marginal": "#D7301F", "fairly safe": "#FC8D59", "safe": "#FDD9A8"}
SIDES = ["Government", "Opposition", "Crossbench"]

COLOUR_MODES = {
    "winner": "Winning party (2025 election)",
    "current": "Current party (after by-elections and defections)",
    "margin": "Seat margin (2CP)",
    "swing": "Two-party swing",
    "turnout": "Turnout",
    "donations": "Declared candidate donations (2025)",
}
# Donation bands: (lower bound inclusive, label, colour).  Totals are very
# skewed ($0 to over $2m), so bands read better than a continuous scale.
DONATION_BANDS = [
    (0, "$0", "#EEEEEE"),
    (1, "$1 – $9,999", "#DADAEB"),
    (10_000, "$10,000 – $99,999", "#BCBDDC"),
    (100_000, "$100,000 – $499,999", "#9E9AC8"),
    (500_000, "$500,000 – $999,999", "#756BB1"),
    (1_000_000, "$1 million or more", "#54278F"),
]
SWING_LIMIT = 10.0   # points; colour scale is clipped to ±this
MISSING_COLOUR = "#DDDDDD"


# ---- data ----------------------------------------------------------------

def donation_fields(d: dict) -> dict:
    """Flat donation columns for one seat's KML details."""
    don = d["donations_2025"] or {"total": 0, "returns_with_donations": 0,
                                  "returns": 0, "candidates": []}
    top = max(don["candidates"], key=lambda c: c["amount"], default=None)
    return {
        "Donations": don["total"],
        "DonationReturns": f"{don['returns_with_donations']} of {don['returns']}",
        "DonationsPerVote": don["total"] / d["formal_votes"],
        "TopRecipient": f"{top['candidate']} ({top['party']})" if top else None,
        "TopRecipientAmount": top["amount"] if top else 0,
    }


def donation_band(amount: float) -> tuple[str, str]:
    """(label, colour) of the band an amount falls in."""
    label, colour = DONATION_BANDS[0][1:]
    for lower, band_label, band_colour in DONATION_BANDS:
        if amount >= lower:
            label, colour = band_label, band_colour
    return label, colour


@st.cache_data(show_spinner="Loading election results…")
def load_seats() -> tuple[pd.DataFrame, dict]:
    """One row per division: AEC results joined with the KML seat details.

    Returns the table and the raw details dict (which holds the nested
    first-preference and donation lists).
    """
    results = pd.read_csv(RESULTS_PATH, dtype={"DivisionID": str})
    with open(DETAILS_PATH, encoding="utf-8") as f:
        details = json.load(f)
    flat = pd.DataFrame([
        {
            "Division": name,
            "SittingMP": d["sitting_mp"],
            "CurrentParty": d["current_party"],
            "CurrentPartyAb": d["current_party_ab"],
            "Side": d["side"],
            "Role": d["role"],
            "Note": d["note"],
            "RunnerUp": d["runner_up"],
            "RunnerUpParty": d["runner_up_party"],
            "MarginPts": d["margin_pts"],
            "MarginClass": d["margin_class"],
            "SwingToLabor": d["swing_to_labor"],
            "Turnout": d["turnout_pct"],
            "FormalVotes": d["formal_votes"],
            **donation_fields(d),
        }
        for name, d in details.items()
    ])
    seats = results.merge(flat, on="Division", how="left", validate="one_to_one")
    seats["Changed"] = seats["Note"].notna() & (seats["PartyAb"] != seats["CurrentPartyAb"])
    return seats.sort_values(["State", "Division"]).reset_index(drop=True), details


@st.cache_data(show_spinner="Loading electorate boundaries…")
def load_geojson() -> dict:
    """Simplified division boundaries as a GeoJSON FeatureCollection."""
    with open(GEOJSON_PATH, encoding="utf-8") as f:
        return json.load(f)


def party_colour(abbr: str) -> str:
    return PARTY_COLOURS.get(abbr, DEFAULT_COLOUR)


def fmt_swing(v) -> str:
    if pd.isna(v):
        return "n/a (non-classic contest)"
    return f"{abs(v):.2f} pts {'to' if v >= 0 else 'away from'} Labor"


def popup_html(division: str, row: pd.Series) -> str:
    """HTML for a division's map popup (all text escaped)."""
    e = lambda v: escape(str(v))  # noqa: E731
    rows = [
        ("State", row["State"]),
        ("Sitting MP", f"{row['SittingMP']} ({row['CurrentParty']})"),
        ("Side", row["Side"]),
    ]
    if pd.notna(row["Role"]):
        rows.append(("Role", row["Role"]))
    rows += [
        ("2025 winner", f"{row['Member']} ({row['Party']})"),
        ("Runner-up", f"{row['RunnerUp']} ({row['RunnerUpParty']})"),
        ("2CP", f"{row['TcpPct']:.2f}% ({row['TcpVotes']:,} votes)"),
        ("Margin", f"{row['MarginPts']:.2f} pts, {row['MarginClass']}"),
        ("Swing", fmt_swing(row["SwingToLabor"])),
        ("1st pref", f"{row['FirstPrefPct']:.2f}% ({row['FirstPrefVotes']:,} votes)"),
        ("Turnout", f"{row['Turnout']:.2f}%"),
        ("Donations", f"${row['Donations']:,} declared by candidates "
                      f"({row['DonationReturns']} returns)"),
    ]
    body = "".join(
        f'<tr><th style="text-align:left;padding-right:8px;vertical-align:top;">{e(k)}</th>'
        f"<td>{e(v)}</td></tr>" for k, v in rows
    )
    note = (f'<div style="margin-top:6px;color:#8a4b00;max-width:300px;">'
            f"{e(row['Note'])}</div>" if pd.notna(row["Note"]) else "")
    return (f'<div style="font-size:12px;min-width:260px;">'
            f'<div style="font-weight:700;font-size:14px;margin-bottom:4px;">'
            f"{e(division)}</div><table>{body}</table>{note}</div>")


def build_features(geojson: dict, seats: pd.DataFrame, colour_of) -> dict:
    """GeoJSON of the given seats with display properties merged on."""
    lookup = seats.set_index("Division")
    features = []
    for feat in geojson["features"]:
        name = feat["properties"]["division"]
        if name not in lookup.index:
            continue
        row = lookup.loc[name]
        props = {
            "division": name,
            "state": row["State"],
            "mp": f"{row['SittingMP']} ({row['CurrentParty']})",
            "margin": f"{row['MarginPts']:.2f} pts, {row['MarginClass']}",
            "fill": colour_of(row),
            "popup": popup_html(name, row),
        }
        features.append({"type": "Feature", "geometry": feat["geometry"],
                         "properties": props})
    return {"type": "FeatureCollection", "features": features}


def legend_html(title: str, items: list[tuple[str, str]] | None = None,
                gradient: tuple[list[str], list[str]] | None = None,
                note: str | None = None) -> str:
    """HTML for the legend shown beside the map.

    ``items`` are (label, colour) swatches; ``gradient`` is (colours, tick
    labels) for a continuous scale, drawn as a bar with evenly spaced ticks.
    """
    swatch = ('display:inline-block;width:14px;height:14px;flex:none;'
              'margin-right:8px;border:1px solid #555;border-radius:2px;')
    parts = [f'<div style="font-weight:600;font-size:14px;margin-bottom:8px;">'
             f"{escape(title)}</div>"]
    if gradient:
        colours, ticks = gradient
        parts.append(
            f'<div style="height:14px;border:1px solid #555;border-radius:2px;'
            f'background:linear-gradient(to right,{",".join(colours)});"></div>'
            '<div style="display:flex;justify-content:space-between;'
            'font-size:12px;margin:2px 0 8px;">'
            + "".join(f"<span>{escape(t)}</span>" for t in ticks) + "</div>")
    for label, colour in items or []:
        parts.append(
            f'<div style="display:flex;align-items:center;margin-bottom:5px;'
            f'font-size:13px;"><span style="{swatch}background:{colour};"></span>'
            f"<span>{escape(label)}</span></div>")
    if note:
        parts.append(f'<div style="font-size:12px;color:#666;margin-top:6px;">'
                     f"{escape(note)}</div>")
    return "".join(parts)


def colouring(mode: str, seats: pd.DataFrame, party_names: dict[str, str]):
    """Return (row -> colour function, legend HTML) for a colour mode."""
    if mode in ("winner", "current"):
        col = "PartyAb" if mode == "winner" else "CurrentPartyAb"
        counts = seats[col].value_counts()
        items = [(f"{party_names.get(p, p)} ({n})", party_colour(p))
                 for p, n in counts.items()]
        title = "Winning party (2025)" if mode == "winner" else "Current party"
        return (lambda r: party_colour(r[col])), legend_html(
            title, items, note="Number of seats in brackets.")
    if mode == "margin":
        counts = seats["MarginClass"].value_counts()
        items = [(f"{c.capitalize()} ({int(counts.get(c, 0))})", MARGIN_COLOURS[c])
                 for c in MARGIN_CLASSES]
        return (lambda r: MARGIN_COLOURS.get(r["MarginClass"], MISSING_COLOUR)), \
            legend_html("Seat margin (2CP)", items,
                        note="Marginal < 6 pts, fairly safe 6–10, safe > 10.")
    if mode == "swing":
        colours = ["#1B4F9C", "#F7F7F7", "#E13940"]
        cmap = cm.LinearColormap(colours, vmin=-SWING_LIMIT, vmax=SWING_LIMIT)

        def swing_colour(r):
            v = r["SwingToLabor"]
            if pd.isna(v):
                return MISSING_COLOUR
            return cmap(max(-SWING_LIMIT, min(SWING_LIMIT, v)))
        lim = int(SWING_LIMIT)
        return swing_colour, legend_html(
            "Two-party swing to Labor (pts)",
            [("No two-party figure", MISSING_COLOUR)],
            gradient=(colours, [f"≤ −{lim}", "0", f"≥ +{lim}"]),
            note="Blue: swing away from Labor. Red: swing to Labor.")
    if mode == "donations":
        counts = seats["Donations"].map(lambda a: donation_band(a)[0]).value_counts()
        items = [(f"{label} ({int(counts.get(label, 0))})", colour)
                 for _, label, colour in DONATION_BANDS]
        return (lambda r: donation_band(r["Donations"])[1]), legend_html(
            "Declared candidate donations, 2025", items,
            note="Seats per band in brackets. Total declared across all "
                 "candidate returns in the seat.")
    # turnout
    lo, hi = float(seats["Turnout"].min()), float(seats["Turnout"].max())
    cmap = cm.linear.YlGnBu_09.scale(lo, hi)
    colours = [cmap(lo + (hi - lo) * i / 8) for i in range(9)]
    return (lambda r: cmap(r["Turnout"])), legend_html(
        "Turnout (%)",
        gradient=(colours, [f"{lo:.1f}", f"{(lo + hi) / 2:.1f}", f"{hi:.1f}"]))


# ---- page sections -------------------------------------------------------

def headline_metrics(filtered: pd.DataFrame) -> None:
    sides = filtered["Side"].value_counts()
    cols = st.columns(6)
    cols[0].metric("Divisions", len(filtered))
    for col, side in zip(cols[1:4], SIDES):
        col.metric(side, int(sides.get(side, 0)))
    cols[4].metric("Marginal seats", int((filtered["MarginClass"] == "marginal").sum()))
    cols[5].metric("Changed party since 2025", int(filtered["Changed"].sum()),
                   help="By-elections and defections since the May 2025 election.")


def render_map(filtered: pd.DataFrame, geojson: dict, mode: str,
               party_names: dict[str, str]) -> None:
    fig = folium.Figure(width="100%", height=MAP_HEIGHT)
    m = folium.Map(location=AUSTRALIA_CENTRE, zoom_start=DEFAULT_ZOOM,
                   tiles="OpenStreetMap", control_scale=True,
                   height=MAP_HEIGHT)
    fig.add_child(m)

    legend = None
    if not filtered.empty:
        colour_of, legend = colouring(mode, filtered, party_names)
        features = build_features(geojson, filtered, colour_of)
        folium.GeoJson(
            features,
            name="Divisions",
            style_function=lambda f: {"fillColor": f["properties"]["fill"],
                                      "color": "#444444", "weight": 0.6,
                                      "fillOpacity": 0.8},
            highlight_function=lambda f: {"weight": 2.2, "color": "#111111",
                                          "fillOpacity": 0.95},
            tooltip=folium.GeoJsonTooltip(
                fields=["division", "state", "mp", "margin"],
                aliases=["Division", "State", "Sitting MP", "Margin"],
                sticky=False,
            ),
            popup=folium.GeoJsonPopup(fields=["popup"], labels=False,
                                      max_width=360),
        ).add_to(m)

    map_col, legend_col = st.columns([4, 1])
    with map_col:
        # folium_static renders the map at a fixed height.  st_folium is avoided
        # because its component iframe auto-sizes and leaves a large blank gap
        # below the map; popups/tooltips work either way.
        folium_static(fig, width=None, height=MAP_HEIGHT)
    if legend:
        legend_col.markdown(legend, unsafe_allow_html=True)


def first_prefs_chart(prefs: list[dict]) -> alt.Chart:
    df = pd.DataFrame(prefs)
    df["colour"] = df["party"].map(PARTY_NAME_COLOURS).fillna(OTHER_PARTY_COLOUR)
    return (
        alt.Chart(df)
        .mark_bar()
        .encode(
            x=alt.X("pct:Q", title="First-preference share (%)"),
            y=alt.Y("party:N", sort="-x", title=None),
            color=alt.Color("colour:N", scale=None, legend=None),
            tooltip=[alt.Tooltip("party:N", title="Party"),
                     alt.Tooltip("votes:Q", title="Votes", format=","),
                     alt.Tooltip("pct:Q", title="Share %", format=".2f")],
        )
        .properties(height=max(120, 28 * len(df)))
    )


def money_table(df: pd.DataFrame, money: list[str], counts: list[str] = (),
                **kwargs) -> None:
    """st.dataframe with $ and thousands separators on the given columns.

    Formatting is done with a pandas Styler (Streamlit 1.42 has no currency
    preset), so the columns still sort by their numeric values.
    """
    fmt = {c: "${:,.0f}" for c in money} | {c: "{:,.0f}" for c in counts}
    st.dataframe(df.style.format(fmt), hide_index=True,
                 use_container_width=True, **kwargs)


def donations_section(title: str, don: dict | None) -> None:
    if not don:
        return
    st.markdown(f"**{title}:** ${don['total']:,} declared, from "
                f"{don['returns_with_donations']} of {don['returns']} candidate returns")
    if don["candidates"]:
        money_table(pd.DataFrame(don["candidates"]).rename(columns=str.capitalize),
                    money=["Amount"], counts=["Donors"])
    if don["named_donors"]:
        st.caption("Largest named donors")
        money_table(pd.DataFrame(don["named_donors"]).rename(columns=str.capitalize),
                    money=["Amount"])


def funding_section(filtered: pd.DataFrame, details: dict) -> None:
    st.subheader("Funding and donations")
    st.caption(
        "Donations declared to the AEC by House candidates for the 2025 "
        "election, for the divisions currently shown. Many donations go to "
        "parties rather than candidates, so a low seat figure does not mean "
        "no money was raised. Named donors are shown only above $16,900.")
    if filtered.empty:
        st.info("No divisions match the current filters.")
        return

    c = st.columns(4)
    c[0].metric("Total declared", f"${int(filtered['Donations'].sum()):,}")
    c[1].metric("Seats with any declared donations",
                f"{int((filtered['Donations'] > 0).sum())} of {len(filtered)}")
    c[2].metric("Median per seat", f"${int(filtered['Donations'].median()):,}")
    top = filtered.loc[filtered["Donations"].idxmax()]
    c[3].metric(f"Highest seat: {top['Division']}", f"${int(top['Donations']):,}")

    left, right = st.columns([3, 4])
    with left:
        st.markdown("**Seats with the most declared candidate donations**")
        top_seats = filtered.nlargest(15, "Donations")
        top_seats = top_seats[top_seats["Donations"] > 0].assign(
            colour=lambda df: df["PartyAb"].map(party_colour),
            winner=lambda df: df["Member"] + " (" + df["Party"] + ")")
        chart = (
            alt.Chart(top_seats)
            .mark_bar()
            .encode(
                x=alt.X("Donations:Q", title="Declared donations ($)",
                        axis=alt.Axis(format="$.2~s")),
                y=alt.Y("Division:N", sort="-x", title=None),
                color=alt.Color("colour:N", scale=None, legend=None),
                tooltip=[alt.Tooltip("Division:N"),
                         alt.Tooltip("Donations:Q", title="Declared", format="$,"),
                         alt.Tooltip("TopRecipient:N", title="Largest recipient"),
                         alt.Tooltip("winner:N", title="2025 winner")],
            )
            .properties(height=max(120, 26 * len(top_seats)))
        )
        st.altair_chart(chart, use_container_width=True)
        st.caption("Bars coloured by the 2025 winning party.")
    with right:
        st.markdown("**Candidates with the most declared donations**")
        cands = pd.DataFrame([
            {**c, "division": name}
            for name in filtered["Division"]
            for c in (details[name]["donations_2025"] or {"candidates": []})["candidates"]
        ])
        if cands.empty:
            st.write("No candidate donations declared in these divisions.")
        else:
            money_table(
                cands.nlargest(15, "amount")[
                    ["candidate", "party", "division", "amount", "donors"]],
                money=["amount"], counts=["donors"],
                column_config={"candidate": "Candidate", "party": "Party",
                               "division": "Division", "amount": "Amount",
                               "donors": "Donors"},
            )

    named = pd.DataFrame([
        {**n, "division": name}
        for name in filtered["Division"]
        for n in (details[name]["donations_2025"] or {"named_donors": []})["named_donors"]
    ])
    if not named.empty:
        st.markdown("**Largest named donors to candidates**")
        money_table(
            named.nlargest(15, "amount")[["donor", "recipient", "division", "amount"]],
            money=["amount"],
            column_config={"donor": "Donor", "recipient": "Recipient",
                           "division": "Division", "amount": "Amount"},
        )

    money = {d["party_money_2024_25"]["party"]: d["party_money_2024_25"]
             for d in details.values() if d["party_money_2024_25"]}
    st.markdown("**Party-wide money, 2024–25 (all branches, national)**")
    money_table(
        pd.DataFrame(money.values())
        .sort_values("total_receipts", ascending=False)[
            ["party", "total_receipts", "itemised_donations"]],
        money=["total_receipts", "itemised_donations"],
        column_config={"party": "Party", "total_receipts": "Total receipts",
                       "itemised_donations": "Itemised as donations"},
    )
    st.caption("Annual returns for each party's branches combined, including "
               "money moved between branches. Not specific to any seat, and "
               "not affected by the filters.")


def seat_detail(filtered: pd.DataFrame, details: dict) -> None:
    st.subheader("Division detail")
    if filtered.empty:
        st.info("No divisions match the current filters.")
        return
    name = st.selectbox("Division", filtered["Division"].sort_values().tolist())
    row = filtered.set_index("Division").loc[name]
    d = details[name]

    who = f"**{row['SittingMP']}** ({row['CurrentParty']}, {row['Side']})"
    if pd.notna(row["Role"]):
        who += f" — {row['Role']}"
    st.markdown(f"Sitting MP: {who}")
    if pd.notna(row["Note"]):
        st.warning(row["Note"])

    c = st.columns(5)
    c[0].metric("2CP result", f"{row['TcpPct']:.2f}%",
                help=f"{row['Member']} ({row['Party']}) vs "
                     f"{row['RunnerUp']} ({row['RunnerUpParty']})")
    c[1].metric("Margin", f"{row['MarginPts']:.2f} pts", row["MarginClass"],
                delta_color="off")
    swing = row["SwingToLabor"]
    c[2].metric("Swing to Labor", "n/a" if pd.isna(swing) else f"{swing:+.2f} pts",
                help="Two-party swing; n/a where the final two were not Labor "
                     "vs Coalition in both elections.")
    c[3].metric("Turnout", f"{row['Turnout']:.2f}%")
    c[4].metric("Formal votes", f"{int(row['FormalVotes']):,}")

    st.markdown(f"2025: **{row['Member']}** ({row['Party']}) "
                f"{d['winner_tcp_pct']:.2f}% defeated **{row['RunnerUp']}** "
                f"({row['RunnerUpParty']}) {d['runner_up_tcp_pct']:.2f}% after preferences.")

    left, right = st.columns([3, 2])
    with left:
        st.markdown("**First preferences, 2025**")
        st.altair_chart(first_prefs_chart(d["first_prefs"]), use_container_width=True)
    with right:
        donations_section("Candidate donations, 2025", d["donations_2025"])
        donations_section("Candidate donations, 2026 by-election",
                          d["donations_2026_by_election"])
        if d["mp_annual_returns"]:
            st.caption("Sitting MP's own annual returns")
            money_table(
                pd.DataFrame([{"Year": y, **v} for y, v in d["mp_annual_returns"].items()])
                .rename(columns=str.capitalize),
                money=["Amount"], counts=["Donors"])
        if d["party_money_2024_25"]:
            st.caption(f"Party-wide money 2024–25: {d['party_money_2024_25']['text']}")
        if d["about_donations"]:
            st.caption(d["about_donations"])


def results_table(filtered: pd.DataFrame, total: int) -> None:
    st.subheader(f"Results ({len(filtered)} of {total} divisions)")
    table = filtered[["Division", "State", "SittingMP", "CurrentParty", "Side",
                      "Member", "Party", "RunnerUp", "RunnerUpParty",
                      "TcpPct", "MarginPts", "MarginClass", "SwingToLabor",
                      "FirstPrefPct", "Turnout", "FormalVotes",
                      "Donations", "DonationsPerVote", "TopRecipient"]]
    money_table(
        table,
        money=["Donations"], counts=["FormalVotes"],
        column_config={
            "SittingMP": "Sitting MP",
            "CurrentParty": "Current party",
            "Member": "2025 winner",
            "Party": "2025 party",
            "RunnerUp": "Runner-up",
            "RunnerUpParty": "Runner-up party",
            "TcpPct": st.column_config.NumberColumn("2CP %", format="%.2f"),
            "MarginPts": st.column_config.NumberColumn("Margin (pts)", format="%.2f"),
            "MarginClass": "Margin class",
            "SwingToLabor": st.column_config.NumberColumn("Swing to ALP", format="%+.2f"),
            "FirstPrefPct": st.column_config.NumberColumn("1st pref %", format="%.2f"),
            "Turnout": st.column_config.NumberColumn("Turnout %", format="%.2f"),
            "FormalVotes": "Formal votes",
            "Donations": "Candidate donations",
            "DonationsPerVote": st.column_config.NumberColumn(
                "Donations per formal vote", format="$%.2f"),
            "TopRecipient": "Largest recipient",
        },
    )


# ---- main ----------------------------------------------------------------

def main() -> None:
    st.set_page_config(page_title="2025 Federal Election – Electorate Map",
                       layout="wide")

    seats, details = load_seats()
    geojson = load_geojson()

    # Full AEC names where available; One Nation only appears as a current party.
    party_names = {
        **seats.drop_duplicates("CurrentPartyAb")
              .set_index("CurrentPartyAb")["CurrentParty"].to_dict(),
        **seats.drop_duplicates("PartyAb").set_index("PartyAb")["Party"].to_dict(),
    }

    st.title("2025 Australian Federal Election — Electorate Map")
    st.markdown(
        "House of Representatives divisions, coloured by your choice of "
        "measure. Hover for a summary, click a division for its full result, "
        "or pick it under **Division detail** below."
    )

    # ---- sidebar ---------------------------------------------------------
    mode = st.sidebar.radio("Colour divisions by", list(COLOUR_MODES),
                            format_func=COLOUR_MODES.get)
    st.sidebar.divider()

    states = sorted(seats["State"].unique())
    party_col = "CurrentPartyAb" if mode == "current" else "PartyAb"
    parties = seats[party_col].value_counts().index.tolist()

    sel_states = st.sidebar.multiselect("State / Territory", states, default=states)
    sel_parties = st.sidebar.multiselect(
        "Current party" if mode == "current" else "Winning party (2025)",
        parties, default=parties,
        format_func=lambda p: f"{party_names.get(p, p)} ({p})",
    )
    sel_sides = st.sidebar.multiselect("Side in parliament", SIDES, default=SIDES)
    sel_margins = st.sidebar.multiselect("Seat margin", MARGIN_CLASSES,
                                         default=MARGIN_CLASSES,
                                         format_func=str.capitalize)
    changed_only = st.sidebar.checkbox("Only seats that changed party since 2025")
    query = st.sidebar.text_input("Search division or member").strip().lower()

    mask = (seats["State"].isin(sel_states)
            & seats[party_col].isin(sel_parties)
            & seats["Side"].isin(sel_sides)
            & seats["MarginClass"].isin(sel_margins))
    if changed_only:
        mask &= seats["Changed"]
    if query:
        mask &= (
            seats["Division"].str.lower().str.contains(query, regex=False)
            | seats["Member"].str.lower().str.contains(query, regex=False)
            | seats["SittingMP"].str.lower().str.contains(query, regex=False)
        )
    filtered = seats[mask]

    headline_metrics(filtered)
    render_map(filtered, geojson, mode, party_names)
    funding_section(filtered, details)
    seat_detail(filtered, details)
    results_table(filtered, len(seats))

    st.divider()
    st.caption(
        "Unofficial map. Data: Australian Electoral Commission — "
        "2025 Federal Election results (Tally Room) and Federal Electoral "
        "Boundaries (March 2025). © Commonwealth of Australia — Australian "
        "Electoral Commission, licensed under CC BY 4.0 "
        "(https://creativecommons.org/licenses/by/4.0/). "
        "This map is not endorsed by or affiliated with the AEC. "
        "Source data: https://results.aec.gov.au/31496/ and "
        "https://www.aec.gov.au/Electorates/gis/gis_datadownload.htm. "
        "Sitting members, margins, swing, turnout, first preferences and "
        "donations from the 'Australian federal electorates' KML (AEC 2025 "
        "results via Plain Politics; AEC Transparency Register; Parliament of "
        "Australia; downloaded 25 Dec 2026). Not an official AEC product."
    )


if __name__ == "__main__":
    main()
