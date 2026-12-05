# NC Housing Recommender — web app

A Flask app that lets anyone try the project's recommender in a browser. You pick a budget, a city and the things you care about, and it returns the top 10 North Carolina neighborhoods, with a map and the reasons for each pick.

## Run it locally

From the project root:

```
pip install -r recommender_app/requirements.txt
python recommender_app/app.py
```

Then open **http://127.0.0.1:5000**. On Windows you can also double-click `run_app.bat`.

Start-up takes about 10 seconds, because the app loads the data and fits the percentiles and KMeans once.

## Deploy on Render

The project's `data/` folder is git-ignored, so the app ships its data as one SQLite database, `app_data/recommender.db` (2.2 MB, committed to git). Python reads SQLite natively, so no database server or extra package is needed. It has three tables:

| Table | Contents |
|---|---|
| `places` | One row per NC tract/ZIP zone (5,466): the regression model's predicted cost and 90% interval, actual ACS cost, and the 38 columns the recommender reads |
| `counties` | NC county outlines for the map |
| `build_info` | When the database was built and from which files |

`render.yaml` at the **repo root** describes the service: a Python web service on Render's Starter plan (the cheapest paid plan) with `rootDir: recommender_app`, started with gunicorn (1 worker, 4 threads), Python 3.13, and a `/healthz` health check. It uses about 190 MB of memory, well inside the plan's 512 MB.

1. Commit and push `render.yaml` and the `recommender_app/` folder, including `app_data/recommender.db`, to GitHub.
2. In Render: **New > Blueprint**, connect the GitHub repo, and apply. Render builds with `pip install -r requirements.txt` and starts the service.
3. Open the `onrender.com` URL Render gives you.

The Starter plan stays awake. On the free plan the service would sleep after 15 minutes without traffic and take up to a minute to wake.

**After re-running the notebooks**, rebuild the database and commit it again:

```
python recommender_app/build_data.py
```

The script checks that the database gives exactly the same picks, scores and "more like this" matches as the full data before you commit it. When the database is missing, the app falls back to reading `data/processed/` directly.

## What it uses

The app has no model of its own. Its data comes from the files that `nc_housing_main.ipynb` writes to `data/processed/` (packed into `app_data/recommender.db` by `build_data.py`):

| File | Used for |
|---|---|
| `zone_predicted_housing_cost.csv` | Monthly cost estimate and 90% interval from the project's **multiple linear regression** |
| `nc_housing_features.csv` | Amenities, walkability, transit, beach, EPA and ACS features for every tract/ZIP zone |
| `nc_tract_recommender_features.csv` | City distances, RUCA setting, household mix, schools, hospitals |
| `../data/cb_2024_us_county_500k.zip` | County outlines for the map (optional) |

`recommender.py` is the recommender from `Recommender3.ipynb`, moved into a module with the logic unchanged:

- **Hard filters:** budget, distance to a city, setting, minimum school grade, beach distance and KMeans neighborhood type.
- **Score (0–100):** a weighted average of statewide NC percentiles, plus budget headroom (capped at 40%). The top 3 contributors are shown as the reasons for each pick.
- **Safe mode:** checks the budget against the top of the regression's 90% interval instead of the point estimate.
- **More like this:** a cosine nearest-neighbour search on the 17 z-scored features.
- **Neighborhood types:** K=6 KMeans with the notebook's naming rules.
- **Personas:** the five preset profiles are the notebook's running example plus the four personas from Step 11.

The app's picks for the notebook's example profiles match the notebook output exactly. KMeans can assign a handful of zones (about 3 of 5,466) to a different cluster depending on the scikit-learn version.

## Files

```
recommender_app/
├── app.py              Flask routes: /, /healthz, /api/meta, /api/recommend, /api/similar
├── recommender.py      Recommender engine (from Recommender3.ipynb)
├── build_data.py       Builds app_data/recommender.db from data/processed/ and checks it
├── app_data/recommender.db   SQLite database used by the deployed app (commit this)
├── geo.py              Reads NC county outlines (no geopandas needed)
├── templates/index.html
├── static/app.js       Interface: controls, map, result cards
├── static/style.css
├── requirements.txt
└── run_app.bat         Windows shortcut
```

The Render service itself is defined in `render.yaml` at the repo root.
