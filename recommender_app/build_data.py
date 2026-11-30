"""
Build the SQLite database the web app ships with: app_data/recommender.db

The project's data/ folder is git-ignored, so a deployed copy of the app (for
example on Render, which builds from GitHub) cannot see data/processed/. This
script copies just what the recommender needs into one SQLite file:

    places     one row per NC tract/ZIP zone (5,466), only the columns the
               recommender reads (BUNDLE_COLUMNS in recommender.py), with the
               regression model's predicted cost and 90% interval
    counties   simplified NC county outlines for the map (JSON per county)
    build_info when and from what the database was built

Run it from the project root after re-running the notebooks, then commit
recommender_app/app_data/recommender.db:

    python recommender_app/build_data.py
"""

import json
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))

from geo import nc_county_outlines                     # noqa: E402
from recommender import (BUNDLE_COLUMNS, DB_FILE, ID_DTYPES,  # noqa: E402
                         PERSONAS, Recommender, UserProfile, load_counties_from_db)

PROJECT_DIR = APP_DIR.parent
COUNTY_ZIP = PROJECT_DIR / "data" / "cb_2024_us_county_500k.zip"
TEXT_COLUMNS = set(ID_DTYPES) | {"zillow_City", "place_label", "county_name", "setting_type"}


def main():
    DB_FILE.parent.mkdir(exist_ok=True)
    tmp = DB_FILE.with_suffix(".db.tmp")
    tmp.unlink(missing_ok=True)

    print("Building from data/processed/ ...")
    full = Recommender(PROJECT_DIR, prefer_db=False)
    places = full.places[BUNDLE_COLUMNS].copy()
    places.insert(0, "row_order", np.arange(len(places)))

    counties = nc_county_outlines(COUNTY_ZIP)
    if not counties:
        sys.exit(f"County boundaries not found at {COUNTY_ZIP}")

    with closing(sqlite3.connect(tmp)) as con, con:
        types = {c: ("TEXT" if c in TEXT_COLUMNS else "REAL") for c in BUNDLE_COLUMNS}
        types["row_order"] = "INTEGER PRIMARY KEY"
        places.to_sql("places", con, index=False, dtype=types)
        con.execute("CREATE INDEX idx_places_zip ON places(zip)")
        con.execute("CREATE TABLE counties (name TEXT PRIMARY KEY, rings TEXT NOT NULL)")
        con.executemany("INSERT INTO counties VALUES (?, ?)",
                        [(c["name"], json.dumps(c["rings"], separators=(",", ":"))) for c in counties])
        con.execute("CREATE TABLE build_info (key TEXT PRIMARY KEY, value TEXT)")
        con.executemany("INSERT INTO build_info VALUES (?, ?)", [
            ("built_at_utc", datetime.now(timezone.utc).isoformat(timespec="seconds")),
            ("source", "data/processed: nc_housing_features.csv, nc_tract_recommender_features.csv, "
                       "zone_predicted_housing_cost.csv; data/cb_2024_us_county_500k.zip"),
            ("zones", str(len(places))),
            ("tracts", str(places["GEOID"].nunique())),
        ])
    with closing(sqlite3.connect(tmp)) as con:
        con.execute("VACUUM")
    tmp.replace(DB_FILE)
    print(f"  wrote {DB_FILE.relative_to(PROJECT_DIR)}: {len(places):,} zones, "
          f"{len(BUNDLE_COLUMNS)} columns, {len(counties)} counties, "
          f"{DB_FILE.stat().st_size / 1e6:.1f} MB")

    # The database must give exactly the same recommendations as the full data.
    print("Checking the database against the full data ...")
    db = Recommender(prefer_db=True)
    assert np.array_equal(full.percentiles.to_numpy(), db.percentiles.to_numpy()), "percentiles differ"
    assert (full.places["neighborhood_type"] == db.places["neighborhood_type"]).all(), "types differ"
    assert len(load_counties_from_db(DB_FILE)) == len(counties)
    for name, settings in PERSONAS.items():
        a = full.recommend(UserProfile(name=name, **settings))["picks"]
        b = db.recommend(UserProfile(name=name, **settings))["picks"]
        assert [(p["area_id"], p["score"]) for p in a] == [(p["area_id"], p["score"]) for p in b], name
    sim_a = full.more_like_this("27701", 1300)["matches"]
    sim_b = db.more_like_this("27701", 1300)["matches"]
    assert [m["area_id"] for m in sim_a] == [m["area_id"] for m in sim_b], "more-like-this differs"
    print(f"  identical results for all {len(PERSONAS)} profiles and 'more like this'. "
          f"Commit {DB_FILE.relative_to(PROJECT_DIR)}.")


if __name__ == "__main__":
    main()
