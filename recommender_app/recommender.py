"""
Recommender engine for the Flask app.

This is the recommender from Recommender3.ipynb, moved into a module so the
web app can call it. The logic is unchanged:

- costs come from the project's multiple linear regression
  (data/processed/zone_predicted_housing_cost.csv: point prediction + 90% interval)
- the same NC filter and joins (Step 1)
- the same 17 preference dimensions and statewide NC percentiles (Step 3)
- the same hard filters and 0-100 score with budget headroom (Step 4)
- safe mode against the top of the 90% interval (Step 6)
- "more like this" cosine nearest neighbours in z-scored space (Step 7)
- K=6 KMeans neighborhood types with the same naming rules (Step 8)

Everything is computed once when the app starts.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.cluster import KMeans
from sklearn.neighbors import NearestNeighbors
from sklearn.preprocessing import StandardScaler

NC_STATE_FIPS = "37"
RANDOM_STATE = 42
ID_DTYPES = {"GEOID": str, "zcta": str, "zip": str, "epa_tract": str, "area_id": str}

FEATURE_SPEC = {
    "restaurants":  ("osm_food_and_nightlife_within_5km",        +1, "Restaurants, cafes and nightlife nearby"),
    "shopping":     ("osm_shopping_and_daily_needs_within_5km",  +1, "Shops and daily errands nearby"),
    "culture":      ("osm_entertainment_and_culture_within_5km", +1, "Entertainment and culture nearby"),
    "parks":        ("osm_outdoor_recreation_within_5km",        +1, "Parks and outdoor recreation nearby"),
    "fitness":      ("osm_sports_and_fitness_within_5km",        +1, "Gyms and sports facilities nearby"),
    "walkability":  ("epa_NatWalkInd",                           +1, "Walkable streets (EPA walkability index)"),
    "transit":      ("nearest_passenger_rail_km",                -1, "Close to passenger rail"),
    "intercity_bus":("nearest_amtrak_bus_km",                    -1, "Close to an Amtrak or intercity bus stop"),
    "schools":      ("avg_grade_points_nearest_3_schools",       +1, "Well-graded nearby schools"),
    "school_access":("mean_dist_km_nearest_3_schools",           -1, "Short trip to the nearest schools"),
    "hospitals":    ("nearest_hospital_km",                      -1, "Close to a hospital"),
    "quiet":        ("osm_food_and_nightlife_within_5km",        -1, "Quiet: few bars and restaurants nearby"),
    "low_traffic":  ("epa_VMT_per_worker",                       -1, "Low vehicle miles driven per worker"),
    "beach":        ("nearest_beach_access_km",                  -1, "Close to beach access"),
    "city_access":  ("dist_km_nearest_major_city",               -1, "Close to a major NC city"),
    "family_space": ("share_units_3plus_bedroom",                +1, "Lots of 3+ bedroom homes"),
    "small_homes":  ("acs_share_units_0_1_bedroom",              +1, "Lots of studios and 1-bedrooms"),
}
DIMENSIONS = list(FEATURE_SPEC)

CITY_COLUMNS = {
    "charlotte": "dist_km_charlotte",
    "raleigh": "dist_km_raleigh",
    "durham": "dist_km_durham",
    "greensboro": "dist_km_greensboro",
    "winston_salem": "dist_km_winston_salem",
    "fayetteville": "dist_km_fayetteville",
    "wilmington": "dist_km_wilmington",
    "asheville": "dist_km_asheville",
}
SETTINGS = ("urban", "suburban/small town", "rural")
GRADE_POINTS = {"A": 4.0, "B": 3.0, "C": 2.0, "D": 1.0, "F": 0.0}
HEADROOM_CAP = 0.40

NAMING_DIMENSIONS = ["restaurants", "walkability", "transit", "parks", "quiet",
                     "schools", "beach", "city_access", "family_space"]
NAME_RULES = [
    ("walkable urban core", lambda r: r["walkability"] > 80 and r["restaurants"] > 80),
    ("coastal town",        lambda r: r["beach"] > 80 and r["restaurants"] > 55),
    ("quiet coast and countryside", lambda r: r["beach"] > 75 and r["quiet"] > 60),
    ("urban fringe",        lambda r: r["walkability"] > 65 and r["restaurants"] > 65),
    ("quiet rural",         lambda r: r["quiet"] > 60 and r["walkability"] < 40),
    ("mixed suburban",      lambda r: 40 <= r["walkability"] <= 65),
]

# The four personas from Step 11, plus the running example from Step 4.
PERSONAS = {
    "Walkable near Raleigh": dict(
        budget=1400, city="raleigh", max_distance_km=40,
        settings=["urban", "suburban/small town"], min_school_grade="C",
        weights={"restaurants": 4, "walkability": 5, "transit": 3, "parks": 2, "hospitals": 1},
        budget_weight=3),
    "Young professional": dict(
        budget=1300, city="charlotte", max_distance_km=25, settings=["urban"],
        weights={"restaurants": 5, "walkability": 5, "transit": 4, "culture": 3,
                 "fitness": 2, "small_homes": 2, "city_access": 3},
        budget_weight=3),
    "Family with kids": dict(
        budget=2000, city="raleigh", max_distance_km=45,
        settings=["suburban/small town", "urban"], min_school_grade="B",
        weights={"schools": 5, "school_access": 3, "parks": 4, "family_space": 4,
                 "hospitals": 3, "quiet": 2, "shopping": 2},
        budget_weight=2),
    "Retiree": dict(
        budget=1500, city="wilmington", max_distance_km=70,
        settings=["suburban/small town", "rural", "urban"], max_beach_km=60,
        weights={"quiet": 5, "hospitals": 5, "low_traffic": 4, "beach": 4,
                 "parks": 3, "shopping": 2},
        budget_weight=3),
    "Remote worker": dict(
        budget=1100, city="asheville", max_distance_km=90,
        settings=["suburban/small town", "rural"],
        weights={"parks": 5, "quiet": 4, "restaurants": 2, "low_traffic": 3, "family_space": 2},
        budget_weight=4),
}


@dataclass
class UserProfile:
    name: str = "My search"
    budget: float = 1400
    city: str = "raleigh"
    max_distance_km: float = 50.0
    settings: tuple = SETTINGS
    min_school_grade: str | None = None
    max_beach_km: float | None = None
    neighborhood_type: str | None = None
    weights: dict = field(default_factory=dict)
    budget_weight: float = 3.0
    safe_mode: bool = False
    top_n: int = 10

    def __post_init__(self):
        if self.city not in CITY_COLUMNS:
            raise ValueError(f"city must be one of {sorted(CITY_COLUMNS)}")
        unknown = set(self.weights) - set(DIMENSIONS)
        if unknown:
            raise ValueError(f"unknown preference dimensions: {sorted(unknown)}")
        if any(not 0 <= w <= 5 for w in self.weights.values()):
            raise ValueError("weights must be between 0 and 5")
        if self.min_school_grade is not None and self.min_school_grade not in GRADE_POINTS:
            raise ValueError("min_school_grade must be A-F")
        if set(self.settings) - set(SETTINGS) or not self.settings:
            raise ValueError("pick at least one setting")
        if self.budget <= 0:
            raise ValueError("budget must be positive")

    @property
    def city_column(self):
        return CITY_COLUMNS[self.city]

    @property
    def cost_column(self):
        return "predicted_cost_high_90" if self.safe_mode else "predicted_monthly_housing_cost"

    @property
    def active_weights(self):
        return {d: float(w) for d, w in self.weights.items() if w > 0}


# The app ships a SQLite database (app_data/recommender.db) holding exactly the
# columns below, built by build_data.py from data/processed/. The project's data/
# folder is not in git, so a deployed copy (e.g. on Render) runs from the database.
DB_FILE = Path(__file__).resolve().parent / "app_data" / "recommender.db"
BUNDLE_COLUMNS = list(dict.fromkeys(
    ["area_id", "GEOID", "zip", "zillow_City", "place_label", "county_name", "setting_type",
     "predicted_monthly_housing_cost", "predicted_cost_low_90", "predicted_cost_high_90",
     "acs_median_monthly_housing_cost", "acs_median_hh_income",
     "tract_internal_lat", "tract_internal_lon",
     "avg_grade_points_nearest_3_schools", "nearest_beach_access_km", "epa_NatWalkInd",
     "osm_food_and_nightlife_within_5km", "osm_outdoor_recreation_within_5km",
     "nearest_hospital_km", "nearest_passenger_rail_km"]
    + list(CITY_COLUMNS.values())
    + [col for col, _sign, _label in FEATURE_SPEC.values()]
))


def load_places_from_db(db_file: Path) -> pd.DataFrame:
    """Read the places table; SQLite REAL is 8-byte IEEE, so floats come back exactly."""
    with closing(sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)) as con:
        places = pd.read_sql_query("SELECT * FROM places ORDER BY row_order", con)
    return places[BUNDLE_COLUMNS]


def load_counties_from_db(db_file: Path) -> list:
    with closing(sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)) as con:
        rows = con.execute("SELECT name, rings FROM counties ORDER BY name").fetchall()
    return [{"name": name, "rings": json.loads(rings)} for name, rings in rows]


class Recommender:
    def __init__(self, project_dir: Path | None = None, prefer_db: bool = True):
        """Load the places table: from the SQLite database when present
        (deployments), else from the project's data/processed/ files."""
        if prefer_db and DB_FILE.exists():
            self.places = load_places_from_db(DB_FILE)
            self.source = f"SQLite {DB_FILE.name}"
        else:
            if project_dir is None:
                raise FileNotFoundError(f"No data: {DB_FILE} is missing and no project folder was given.")
            self.places = self._load(project_dir / "data" / "processed")
            self.source = "data/processed"
        self.percentiles = self._fit_percentiles(self.places)
        self.similarity = self._similarity_space(self.places)
        self.neighbors = NearestNeighbors(metric="cosine").fit(self.similarity)
        self.places["neighborhood_type"] = self._kmeans_types()
        self.types = sorted(self.places["neighborhood_type"].unique())
        self.zips = sorted(self.places["zip"].dropna().unique())

    # ---- Step 1: load, filter to NC, join ---------------------------------
    @staticmethod
    def _filter_to_nc(frame):
        kept = frame
        if "GEOID" in kept.columns:
            kept = kept[kept["GEOID"].str.startswith(NC_STATE_FIPS)]
        if "acs_state" in kept.columns:
            kept = kept[kept["acs_state"].astype(str).str.zfill(2) == NC_STATE_FIPS]
        if "zillow_State" in kept.columns:
            kept = kept[kept["zillow_State"].isna() | (kept["zillow_State"] == "NC")]
        return kept.reset_index(drop=True)

    def _load(self, processed):
        files = {
            "cost": processed / "zone_predicted_housing_cost.csv",
            "tract": processed / "nc_tract_recommender_features.csv",
            "zone": processed / "nc_housing_features.csv",
        }
        missing = [str(p) for p in files.values() if not p.exists()]
        if missing:
            raise FileNotFoundError("Missing project data (run nc_housing_main.ipynb first): "
                                    + ", ".join(missing))
        zone_cost = self._filter_to_nc(pd.read_csv(files["cost"], dtype=ID_DTYPES))
        tract_features = self._filter_to_nc(pd.read_csv(files["tract"], dtype=ID_DTYPES))
        zone_features = self._filter_to_nc(pd.read_csv(files["zone"], dtype=ID_DTYPES))

        cost_cols = ["area_id", "predicted_monthly_housing_cost", "predicted_cost_low_90",
                     "predicted_cost_high_90", "has_complete_features"]
        places = zone_features.merge(zone_cost[cost_cols], on="area_id",
                                     how="inner", validate="one_to_one")
        tract_cols = [c for c in tract_features.columns if c != "GEOID"]
        places = places.drop(columns=[c for c in tract_cols if c in places.columns])
        places = places.merge(tract_features, on="GEOID", how="left", validate="many_to_one")
        assert len(places) == len(zone_features), "the joins changed the number of zones"

        tract_part = (places["acs_NAME"].str.replace("; North Carolina", "", regex=False)
                      .str.replace(";", ",", regex=False))
        where = (places["zillow_City"].fillna("") + " " + places["zip"].fillna("")).str.strip()
        places["place_label"] = np.where(where == "", tract_part, tract_part + " (" + where + ")")
        places["county_name"] = places["acs_NAME"].str.extract(r";\s*([^;]+County)")[0]
        places["share_units_3plus_bedroom"] = (places["acs_share_units_3_bedroom"]
                                               + places["acs_share_units_4plus_bedroom"])
        return places

    # ---- Step 3: statewide NC percentiles ----------------------------------
    @staticmethod
    def _fit_percentiles(frame):
        scaled = pd.DataFrame(index=frame.index)
        for dim, (col, sign, _label) in FEATURE_SPEC.items():
            ref = np.sort(frame[col].dropna().to_numpy(dtype=float))
            vals = frame[col].to_numpy(dtype=float)
            pct = np.searchsorted(ref, vals, side="right") / len(ref) * 100.0
            pct = np.where(np.isnan(vals), 50.0, pct)
            scaled[dim] = pct if sign > 0 else 100.0 - pct
        return scaled

    # ---- Step 7 / 8: similarity space and KMeans types ---------------------
    @staticmethod
    def _similarity_space(frame):
        sim = frame[[FEATURE_SPEC[d][0] for d in DIMENSIONS]].copy()
        sim.columns = DIMENSIONS
        for dim, (col, _s, _l) in FEATURE_SPEC.items():
            if col.startswith("osm_") or col.endswith("_km"):
                sim[dim] = np.log1p(sim[dim])
        sim = sim.fillna(sim.median())
        return StandardScaler().fit_transform(sim)

    def _kmeans_types(self):
        clusters = KMeans(n_clusters=6, n_init=10,
                          random_state=RANDOM_STATE).fit_predict(self.similarity)
        prof = self.percentiles.copy()
        prof["cluster"] = clusters
        means = prof.groupby("cluster")[DIMENSIONS].mean()
        names, used = {}, set()
        for c in means["walkability"].sort_values(ascending=False).index:
            row = means.loc[c]
            name = next((n for n, rule in NAME_RULES if n not in used and rule(row)), None)
            if name is None:
                dev = (row[NAMING_DIMENSIONS] - 50).sort_values(key=np.abs, ascending=False)
                name = " / ".join(d.replace("_", " ") if dev[d] > 0
                                  else "not " + d.replace("_", " ") for d in dev.index[:2])
                while name in used:
                    name += "*"
            names[c] = name
            used.add(name)
        return pd.Series(clusters, index=self.places.index).map(names)

    # ---- Step 4: hard filters ---------------------------------------------
    def apply_hard_filters(self, profile: UserProfile):
        frame = self.places
        steps = []
        mask = pd.Series(True, index=frame.index)

        def step(label, condition):
            nonlocal mask
            before = int(mask.sum())
            mask = mask & condition.fillna(False)
            steps.append({"filter": label, "kept": int(mask.sum()),
                          "dropped": before - int(mask.sum())})

        steps.append({"filter": "all NC zones", "kept": int(mask.sum()), "dropped": 0})
        step("has a cost prediction", frame[profile.cost_column].notna())
        step("has a known setting", frame["setting_type"].notna())
        step(f"cost ≤ ${profile.budget:,.0f}"
             + (" (high end of interval)" if profile.safe_mode else ""),
             frame[profile.cost_column] <= profile.budget)
        step(f"within {profile.max_distance_km:.0f} km of {city_name(profile.city)}",
             frame[profile.city_column] <= profile.max_distance_km)
        step("setting: " + ", ".join(profile.settings), frame["setting_type"].isin(profile.settings))
        if profile.min_school_grade is not None:
            step(f"schools grade {profile.min_school_grade} or better",
                 frame["avg_grade_points_nearest_3_schools"]
                 >= GRADE_POINTS[profile.min_school_grade])
        if profile.max_beach_km is not None:
            step(f"beach within {profile.max_beach_km:.0f} km",
                 frame["nearest_beach_access_km"] <= profile.max_beach_km)
        if profile.neighborhood_type:
            step(f"type: {profile.neighborhood_type}",
                 frame["neighborhood_type"] == profile.neighborhood_type)
        return mask, steps

    # ---- Step 4: score ----------------------------------------------------
    def score(self, frame, profile: UserProfile):
        weights = profile.active_weights
        if not weights and profile.budget_weight <= 0:
            raise ValueError("Set at least one preference or a budget weight above 0.")
        dims = list(weights)
        contributions = self.percentiles.loc[frame.index, dims].mul(pd.Series(weights, dtype=float), axis=1)
        headroom = ((profile.budget - frame[profile.cost_column]) / profile.budget
                    / HEADROOM_CAP).clip(0.0, 1.0) * 100.0
        total = float(sum(weights.values())) + float(profile.budget_weight)
        score = (contributions.sum(axis=1) + profile.budget_weight * headroom) / total
        return score, contributions, headroom

    def recommend(self, profile: UserProfile):
        mask, funnel = self.apply_hard_filters(profile)
        candidates = self.places.loc[mask]
        out = {"funnel": funnel, "picks": [], "pool_tracts": int(candidates["GEOID"].nunique())}
        if candidates.empty:
            return out
        score, contributions, headroom = self.score(candidates, profile)
        results = candidates.assign(score=score, headroom=headroom,
                                    left_over=profile.budget - candidates[profile.cost_column])
        results = results.sort_values("score", ascending=False).drop_duplicates("GEOID")
        top = results.head(profile.top_n)
        for idx, row in top.iterrows():
            ranked = contributions.loc[idx].sort_values(ascending=False).head(3)
            reasons = [{"dimension": d, "label": FEATURE_SPEC[d][2],
                        "percentile": round(float(self.percentiles.at[idx, d]))}
                       for d in ranked.index]
            out["picks"].append(self._place_dict(idx, row, profile, reasons))
        # Every surviving tract (best zone each) for the map background.
        out["pool"] = [{"lat": _num(r.tract_internal_lat, 4), "lon": _num(r.tract_internal_lon, 4),
                        "score": _num(r.score, 1)}
                       for r in results.itertuples()]
        return out

    # ---- Step 7: more like this -------------------------------------------
    def more_like_this(self, seed_zip, max_budget, n=8, safe_mode=False):
        seed_rows = self.places.index[self.places["zip"] == seed_zip]
        if len(seed_rows) == 0:
            raise ValueError(f"ZIP {seed_zip} is not an NC ZIP in this dataset")
        seed_vector = self.similarity[self.places.index.get_indexer(seed_rows)].mean(axis=0, keepdims=True)
        distances, indices = self.neighbors.kneighbors(seed_vector, n_neighbors=len(self.places))
        found = self.places.iloc[indices[0]].copy()
        found["similarity"] = 1 - distances[0]
        cost_col = "predicted_cost_high_90" if safe_mode else "predicted_monthly_housing_cost"
        found = found[found[cost_col].notna() & (found[cost_col] <= max_budget)]
        found = found[found["zip"] != seed_zip].drop_duplicates("GEOID").head(n)

        dims = ["restaurants", "walkability", "transit", "culture", "shopping", "quiet", "parks", "schools"]
        seed_pct = self.percentiles.loc[seed_rows, dims].mean()
        seed_cost = float(self.places.loc[seed_rows, "predicted_monthly_housing_cost"].median())
        seed_label = self.places.loc[seed_rows[0], "zillow_City"]
        profile = UserProfile(budget=max_budget, safe_mode=safe_mode)
        matches = []
        for idx, row in found.iterrows():
            d = self._place_dict(idx, row, profile, [])
            d["similarity"] = round(float(row["similarity"]), 3)
            d["left_over"] = round(float(max_budget - row[cost_col]))
            d["compare"] = {k: round(float(self.percentiles.at[idx, k])) for k in dims}
            matches.append(d)
        return {
            "seed": {"zip": seed_zip, "city": None if pd.isna(seed_label) else seed_label,
                     "cost": round(seed_cost),
                     "compare": {k: round(float(v)) for k, v in seed_pct.items()}},
            "matches": matches,
        }

    def city_center(self, city):
        # Map marker: the tract point closest to the city center used for the distances.
        row = self.places.loc[self.places[CITY_COLUMNS[city]].idxmin()]
        return {"lat": float(row["tract_internal_lat"]), "lon": float(row["tract_internal_lon"])}

    # ---- helpers ----------------------------------------------------------
    def _place_dict(self, idx, row, profile, reasons):
        return {
            "area_id": row["area_id"],
            "geoid": row["GEOID"],
            "zip": row["zip"] if isinstance(row["zip"], str) else "",
            "label": row["place_label"],
            "county": row["county_name"] if isinstance(row["county_name"], str) else "",
            "setting": row["setting_type"],
            "type": row["neighborhood_type"],
            "score": _num(row.get("score"), 1),
            "cost": _num(row["predicted_monthly_housing_cost"], 0),
            "low": _num(row["predicted_cost_low_90"], 0),
            "high": _num(row["predicted_cost_high_90"], 0),
            "acs_cost": _num(row["acs_median_monthly_housing_cost"], 0),
            "left_over": _num(row.get("left_over"), 0),
            "city_km": _num(row[profile.city_column], 0),
            "lat": _num(row["tract_internal_lat"], 4),
            "lon": _num(row["tract_internal_lon"], 4),
            "facts": {
                "Median household income": _money(row["acs_median_hh_income"]),
                "Walkability (EPA, 1-20)": _fmt(row["epa_NatWalkInd"], 1),
                "Restaurants within 5 km": _fmt(row["osm_food_and_nightlife_within_5km"], 0),
                "Parks/recreation within 5 km": _fmt(row["osm_outdoor_recreation_within_5km"], 0),
                "School grade (nearest 3)": _grade(row["avg_grade_points_nearest_3_schools"]),
                "Nearest hospital": _km(row["nearest_hospital_km"]),
                "Nearest passenger rail": _km(row["nearest_passenger_rail_km"]),
                "Nearest beach access": _km(row["nearest_beach_access_km"]),
            },
            "reasons": reasons,
        }


def city_name(key):
    return key.replace("_", "-" if key == "winston_salem" else " ").title()


def _num(v, nd):
    if v is None or pd.isna(v):
        return None
    return round(float(v), nd) if nd else int(round(float(v)))


def _fmt(v, nd):
    return "n/a" if pd.isna(v) else f"{v:,.{nd}f}"


def _money(v):
    return "n/a" if pd.isna(v) else f"${v:,.0f}"


def _km(v):
    return "n/a" if pd.isna(v) else f"{v:,.1f} km"


def _grade(v):
    if pd.isna(v):
        return "n/a"
    letter = "FDCBA"[min(4, max(0, int(round(v))))]   # A=4 ... F=0, as in the project
    return f"{letter} ({v:.2f} pts)"
