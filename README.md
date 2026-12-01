# Electorate Map — 2025 Australian federal election

An interactive [Streamlit](https://streamlit.io/) app that maps every House of
Representatives division in Australia by its **winning party** for the 2025
federal election.

![Electorate map](docs/screenshot.png)

- Divisions shaded by the winning party, with an on-map **legend**
- **Popups** with division, state, elected member, party, first-preference
  votes and %, and two-candidate-preferred (2CP) votes and %
- **Sidebar filters** for state/territory and winning party, plus a
  **search box** (division or member name)
- **Results table** below the map

## Requirements

- Python 3.10+

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
streamlit run app.py
```

Then open the URL Streamlit prints (default <http://localhost:8501>).

The map is rendered with `streamlit_folium.folium_static` at a fixed height;
popups and tooltips are plain Leaflet and need no Python round-trip.

## Data

The app reads two committed files under `data/`:

| File | Contents |
|------|----------|
| `data/electorates.geojson` | Simplified division boundaries (WGS84 / GDA94), ~3.3 MB |
| `data/results.csv` | Per-division result: member, party, first-preference and 2CP votes and % |

Both are generated from official AEC downloads by `scripts/build_data.py`:

```bash
pip install shapely          # build-time only
python scripts/build_data.py
```

The script downloads the AEC results CSVs (event **31496**) and the March 2025
division boundary shapefile, simplifies the boundaries with a
topology-preserving algorithm (`shapely.simplify(..., preserve_topology=True)`)
so the GeoJSON stays well under 10 MB and remains geometrically valid, and
writes the two files above. `build_cache/` holds the raw downloads and is
git-ignored.

Sources:

- Results — <https://results.aec.gov.au/31496/Website/Downloads/>
- Boundaries — <https://www.aec.gov.au/Electorates/gis/gis_datadownload.htm>
  (`AUS-March-2025-esri.zip`)

## Attribution and licence

Unofficial map. Data: Australian Electoral Commission.

© Commonwealth of Australia — Australian Electoral Commission, *2025 Federal
Election results* (Tally Room) and *Federal Electoral Boundaries* (March 2025),
licensed under the **Creative Commons Attribution 4.0 International (CC BY
4.0)** licence (<https://creativecommons.org/licenses/by/4.0/>). Crown
copyright. Exceptions to the CC BY 4.0 licence apply to the Commonwealth Coat
of Arms, AEC logos and third-party content. This project is not endorsed by or
affiliated with the Australian Electoral Commission.

## Project structure

```
app.py                  Streamlit app
data/                   Generated data used by the app
scripts/build_data.py   Downloads + prepares the data (build-time only)
requirements.txt        Pinned runtime dependencies
```
