# NC Housing Recommender — web app

A Flask app that lets anyone try the project's recommender in a browser. You pick a budget, a city and the things you care about, and it returns the top 10 North Carolina neighborhoods, with a map and the reasons for each pick.

## Run it

From the project root (the folder that contains `data/`):

```
pip install -r recommender_app/requirements.txt
python recommender_app/app.py
```

Then open **http://127.0.0.1:5000**. On Windows you can also double-click `run_app.bat`.

Start-up takes about 10 seconds, because the app loads the data and fits the percentiles and KMeans once.

## What it uses

The app has no data or model of its own. It reads the files that `nc_housing_main.ipynb` writes to `data/processed/`:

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
├── app.py              Flask routes: /, /api/meta, /api/recommend, /api/similar
├── recommender.py      Recommender engine (from Recommender3.ipynb)
├── geo.py              Reads NC county outlines (no geopandas needed)
├── templates/index.html
├── static/app.js       Interface: controls, map, result cards
├── static/style.css
├── requirements.txt
└── run_app.bat         Windows shortcut
```

If the app lives somewhere other than inside the project folder, set `NC_PROJECT_DIR` to the project root before starting it.
