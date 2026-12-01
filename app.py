"""Interactive map of the 2025 Australian federal election results by division.

Run with:  streamlit run app.py
"""
from __future__ import annotations

import json
from pathlib import Path

import folium
import pandas as pd
import streamlit as st
from streamlit_folium import folium_static

DATA_DIR = Path(__file__).parent / "data"
GEOJSON_PATH = DATA_DIR / "electorates.geojson"
RESULTS_PATH = DATA_DIR / "results.csv"

AUSTRALIA_CENTRE = (-25.6, 134.4)
DEFAULT_ZOOM = 4
MAP_HEIGHT = 620

# Colours per winning party (AEC party abbreviations).
PARTY_COLOURS = {
    "ALP": "#E13940",   # Australian Labor Party
    "LP": "#1B4F9C",    # Liberal
    "LNP": "#0A2A5E",   # Liberal National Party (Qld)
    "NP": "#007A33",    # The Nationals
    "GRN": "#8CC63F",   # The Greens
    "KAP": "#7B1E3B",   # Katter's Australian Party
    "XEN": "#F36F21",   # Centre Alliance
    "IND": "#808080",   # Independent
}
DEFAULT_COLOUR = "#999999"


@st.cache_data(show_spinner="Loading election results…")
def load_results() -> pd.DataFrame:
    """Per-division result attributes (cached across reruns)."""
    df = pd.read_csv(RESULTS_PATH, dtype={"DivisionID": str})
    return df.sort_values(["State", "Division"]).reset_index(drop=True)


@st.cache_data(show_spinner="Loading electorate boundaries…")
def load_geojson() -> dict:
    """Simplified division boundaries as a GeoJSON FeatureCollection."""
    with open(GEOJSON_PATH, encoding="utf-8") as f:
        return json.load(f)


def party_colour(abbr: str) -> str:
    return PARTY_COLOURS.get(abbr, DEFAULT_COLOUR)


def merge_properties(geojson: dict, results: pd.DataFrame) -> dict:
    """Return a copy of the GeoJSON with result attributes merged onto each
    feature so popups/tooltips can read them directly."""
    lookup = results.set_index("Division")
    features = []
    for feat in geojson["features"]:
        name = feat["properties"]["division"]
        row = lookup.loc[name] if name in lookup.index else None
        props = dict(feat["properties"])
        if row is not None:
            props.update({
                "member": row["Member"],
                "party_name": row["Party"],
                "first_pref_votes": int(row["FirstPrefVotes"]),
                "first_pref_pct": float(row["FirstPrefPct"]),
                "tcp_votes": int(row["TcpVotes"]),
                "tcp_pct": float(row["TcpPct"]),
            })
        features.append({**feat, "properties": props})
    return {"type": "FeatureCollection", "features": features}


def add_legend(target, parties: list[str], names: dict[str, str]) -> None:
    """Add a legend box (winning-party colours) to a folium Figure.

    The legend is added to the figure's HTML rather than the map so that the
    element renders in the page; a bare ``folium.Element`` attached to a Map
    is dropped by folium's renderer.
    """
    items = "".join(
        f'<div style="display:flex;align-items:center;margin-bottom:3px;">'
        f'<span style="background:{party_colour(p)};width:14px;height:14px;'
        f'display:inline-block;margin-right:6px;border:1px solid #555;'
        f'border-radius:2px;"></span>'
        f'<span style="font-size:12px;">{names.get(p, p)}</span></div>'
        for p in parties
    )
    html = (
        '<div style="position:absolute;bottom:30px;left:12px;z-index:9999;'
        'background:rgba(255,255,255,0.92);padding:8px 10px;border:1px solid #999;'
        'border-radius:5px;box-shadow:0 1px 4px rgba(0,0,0,0.3);">'
        '<div style="font-weight:600;font-size:12px;margin-bottom:5px;">'
        'Winning party</div>' + items + "</div>"
    )
    target.get_root().html.add_child(folium.Element(html))


def main() -> None:
    st.set_page_config(page_title="2025 Federal Election – Electorate Map",
                       layout="wide")

    results = load_results()
    geojson = load_geojson()
    merged = merge_properties(geojson, results)

    party_names = (
        results.drop_duplicates("PartyAb").set_index("PartyAb")["Party"].to_dict()
    )

    st.title("2025 Australian Federal Election — Electorate Map")
    st.markdown(
        "Winning party by House of Representatives division. "
        "Click a division for the elected member and vote detail."
    )

    # ---- sidebar filters -------------------------------------------------
    states = sorted(results["State"].unique())
    parties = sorted(results["PartyAb"].unique(),
                     key=lambda p: (-(results["PartyAb"] == p).sum(), p))

    sel_states = st.sidebar.multiselect("State / Territory", states, default=states)
    sel_parties = st.sidebar.multiselect(
        "Winning party", parties, default=parties,
        format_func=lambda p: f"{party_names.get(p, p)} ({p})",
    )
    query = st.sidebar.text_input("Search division or member").strip().lower()

    mask = results["State"].isin(sel_states) & results["PartyAb"].isin(sel_parties)
    if query:
        mask &= (
            results["Division"].str.lower().str.contains(query, regex=False)
            | results["Member"].str.lower().str.contains(query, regex=False)
        )
    filtered = results[mask]

    kept = set(filtered["Division"])
    show_geojson = {
        "type": "FeatureCollection",
        "features": [f for f in merged["features"]
                     if f["properties"]["division"] in kept],
    }

    # ---- map -------------------------------------------------------------
    fig = folium.Figure(width="100%", height=MAP_HEIGHT)
    m = folium.Map(location=AUSTRALIA_CENTRE, zoom_start=DEFAULT_ZOOM,
                   tiles="OpenStreetMap", control_scale=True,
                   height=MAP_HEIGHT)
    fig.add_child(m)

    def style_fn(feat):
        colour = party_colour(feat["properties"]["party"])
        return {"fillColor": colour, "color": "#444444",
                "weight": 0.6, "fillOpacity": 0.75}

    def highlight_fn(feat):
        return {"weight": 2.2, "color": "#111111", "fillOpacity": 0.9}

    if show_geojson["features"]:
        folium.GeoJson(
            show_geojson,
            name="Divisions",
            style_function=style_fn,
            highlight_function=highlight_fn,
            tooltip=folium.GeoJsonTooltip(
                fields=["division", "state", "party_name"],
                aliases=["Division", "State", "Winning party"],
                sticky=False,
            ),
            popup=folium.GeoJsonPopup(
                fields=["division", "state", "member", "party_name",
                        "first_pref_votes", "first_pref_pct",
                        "tcp_votes", "tcp_pct"],
                aliases=["Division", "State", "Member", "Party",
                         "First-preference votes", "First-preference %",
                         "2CP votes", "2CP %"],
                localize=True,
            ),
        ).add_to(m)
        add_legend(fig, [p for p in parties if p in set(filtered["PartyAb"])],
                   party_names)

    # folium_static renders the map at a fixed height.  st_folium is avoided
    # because its component iframe auto-sizes and leaves a large blank gap
    # below the map; popups/tooltips work either way.
    folium_static(fig, height=MAP_HEIGHT)

    # ---- results table ---------------------------------------------------
    st.subheader(f"Results ({len(filtered)} of {len(results)} divisions)")
    table = filtered[["Division", "State", "Member", "Party",
                      "FirstPrefVotes", "FirstPrefPct", "TcpVotes", "TcpPct"]]
    st.dataframe(
        table,
        use_container_width=True,
        hide_index=True,
        column_config={
            "FirstPrefVotes": st.column_config.NumberColumn("1st pref votes", format="%d"),
            "FirstPrefPct": st.column_config.NumberColumn("1st pref %", format="%.2f"),
            "TcpVotes": st.column_config.NumberColumn("2CP votes", format="%d"),
            "TcpPct": st.column_config.NumberColumn("2CP %", format="%.2f"),
        },
    )

    st.divider()
    st.caption(
        "Unofficial map. Data: Australian Electoral Commission — "
        "2025 Federal Election results (Tally Room) and Federal Electoral "
        "Boundaries (March 2025). © Commonwealth of Australia — Australian "
        "Electoral Commission, licensed under CC BY 4.0 "
        "(https://creativecommons.org/licenses/by/4.0/). "
        "This map is not endorsed by or affiliated with the AEC. "
        "Source data: https://results.aec.gov.au/31496/ and "
        "https://www.aec.gov.au/Electorates/gis/gis_datadownload.htm"
    )


if __name__ == "__main__":
    main()
