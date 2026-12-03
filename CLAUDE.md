# CCA Scheduler

## What is this
Cricket fixture scheduling system using Google OR-Tools constraint programming.
Migrated from `/Users/saheerbabu/work/old_cca_fixtures` to build an optimised version with a web UI.

## Project Goal
- Optimise the existing constraint solver
- Build a web UI in front of it
- Test using 2026 data (in `data/2026/`)

## How it works
- Input: `data.xlsx` — teams, divisions, grounds, dates, constraints (No Play, No Home, Home, Off Request)
- Output: `results.xlsx` — fixture schedule
- Solver: OR-Tools CP-SAT (`fixture.py`)
- Partial results can be provided to lock in known fixtures

## Key files
- `fixture.py` — main solver, constraints, entry point
- `utils.py` — helpers (get_all_teams, get_all_dates, get_grounds, etc.)
- `excel.py` — read/write xlsx
- `result_meta.py` — adds metadata to results
- `test.py` — validates results
- `setup/` — scripts to generate data.xlsx from Play Cricket API and Onyx CSV
- `play-cricket-utils/` — convert fixtures to/from Play Cricket upload format
- `data/2026/workspace/data.xlsx` — 2026 input data (use for testing)
- `data/2026/results/results.xlsx` — 2026 results (reference output)
- `data/2026/results/partial.xlsx` — 2026 partial/locked fixtures

## Running the solver
```bash
pip install -r requirements.txt
python fixture.py
```
Paths in `fixture.py` `__main__` block point to `data/2026/` for testing.

## Solver constraints (fixture.py)
- `home_opposition_constraint` — every team plays every other team exactly once home and once away
- `ground_constraint` — at most one match per ground per date
- `teams_on_a_day_constraint` — a team plays at most one match per date
- `invlalid_constraints` — blocks No Play / No Home / Off Request dates
- `must_home_match_constraint` — forces Home dates from data.xlsx
- `must_constraint` — locks in partial results
- `home_oppostion_match_date_distribution` — spreads H vs A matches across two halves of season
- `home_opposition_match_date_gap` — prevents same pairing playing within 3 consecutive weeks
- `consecutive_home_or_aways` — limits consecutive home or away runs (Max Consecutive column)

## get_halves()
Hardcoded cutoff dates for two-half distribution. Must be updated per season:
```python
def get_halves(team, rows):
    return "2026/06/20", "2026/07/11"
```

## Divisions (2026)
- Premier League Division 1, 2, 3
- CCA Senior League Division 1, 2, 3
- CCA Junior League 1–5 (South/North, some West)

## Next steps
1. Decide web stack (FastAPI + React suggested)
2. Build API around solver (upload data.xlsx, trigger solve, download results)
3. Add in-browser constraint editing
4. Optimise solver performance
