"""
NC Housing Recommender - Flask app.

Locally, from the project root:

    pip install -r recommender_app/requirements.txt
    python recommender_app/app.py

then open http://127.0.0.1:5000 in a browser.

In production (Render) it runs under gunicorn: see render.yaml at the repo root.
The app reads the SQLite database app_data/recommender.db (built by
build_data.py); without it, it falls back to the project's data/processed/ files.
"""

import os
from dataclasses import asdict
from pathlib import Path

from flask import Flask, jsonify, render_template, request

from geo import nc_county_outlines
from recommender import (CITY_COLUMNS, DB_FILE, DIMENSIONS, FEATURE_SPEC, GRADE_POINTS,
                         PERSONAS, SETTINGS, Recommender, UserProfile, city_name,
                         load_counties_from_db)

APP_DIR = Path(__file__).resolve().parent
# The project root is the folder above this one; override with NC_PROJECT_DIR if needed.
PROJECT_DIR = Path(os.environ.get("NC_PROJECT_DIR", APP_DIR.parent))

print("Loading data and preparing the recommender ...", flush=True)
engine = Recommender(PROJECT_DIR)
if DB_FILE.exists():
    counties = load_counties_from_db(DB_FILE)
else:
    counties = nc_county_outlines(PROJECT_DIR / "data" / "cb_2024_us_county_500k.zip")
print(f"Ready ({engine.source}): {len(engine.places):,} NC zones, "
      f"{engine.places['GEOID'].nunique():,} tracts, {len(counties)} county outlines.", flush=True)

app = Flask(__name__)
app.json.sort_keys = False   # keep personas and facts in the order they are defined

DIMENSION_GROUPS = [
    ("Things to do", ["restaurants", "shopping", "culture", "parks", "fitness"]),
    ("Getting around", ["walkability", "transit", "intercity_bus", "city_access", "low_traffic"]),
    ("Family and health", ["schools", "school_access", "hospitals", "family_space", "small_homes"]),
    ("Lifestyle", ["quiet", "beach"]),
]


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/healthz")
def healthz():
    # Render's health check: the data is loaded once at start-up, so being able
    # to answer means the recommender is ready.
    return {"status": "ok", "zones": int(len(engine.places))}


@app.get("/api/meta")
def meta():
    return jsonify({
        "dimensions": {d: FEATURE_SPEC[d][2] for d in DIMENSIONS},
        "groups": DIMENSION_GROUPS,
        "cities": [{"key": k, "name": city_name(k), **engine.city_center(k)} for k in CITY_COLUMNS],
        "settings": list(SETTINGS),
        "grades": list(GRADE_POINTS),
        "types": engine.types,
        "personas": PERSONAS,
        "zips": engine.zips,
        "counties": counties,
        "summary": {
            "zones": int(len(engine.places)),
            "tracts": int(engine.places["GEOID"].nunique()),
        },
    })


def _profile_from(body):
    def opt_float(key):
        v = body.get(key)
        return None if v in (None, "", False) else float(v)

    return UserProfile(
        name=body.get("name") or "My search",
        budget=float(body.get("budget", 1400)),
        city=body.get("city", "raleigh"),
        max_distance_km=float(body.get("max_distance_km", 50)),
        settings=tuple(body.get("settings") or SETTINGS),
        min_school_grade=body.get("min_school_grade") or None,
        max_beach_km=opt_float("max_beach_km"),
        neighborhood_type=body.get("neighborhood_type") or None,
        weights={k: float(v) for k, v in (body.get("weights") or {}).items()},
        budget_weight=float(body.get("budget_weight", 3)),
        safe_mode=bool(body.get("safe_mode", False)),
        top_n=max(1, min(25, int(body.get("top_n", 10)))),
    )


@app.post("/api/recommend")
def recommend():
    try:
        profile = _profile_from(request.get_json(force=True))
        result = engine.recommend(profile)
        result["profile"] = asdict(profile)
        result["city_name"] = city_name(profile.city)
        return jsonify(result)
    except (ValueError, KeyError) as error:
        return jsonify({"error": str(error)}), 400


@app.post("/api/similar")
def similar():
    body = request.get_json(force=True)
    try:
        result = engine.more_like_this(
            str(body.get("zip", "")).strip(),
            float(body.get("budget", 1400)),
            n=int(body.get("n", 8)),
            safe_mode=bool(body.get("safe_mode", False)),
        )
        return jsonify(result)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)), debug=False)
