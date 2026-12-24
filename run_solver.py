"""
Solver wrapper — called by the API as a subprocess.
Usage: python3 -u run_solver.py <year> [division] [--skip c1,c2,...] [--run-until-optimal]
"""
import sys
import os
import re
import logging

# Load .env from project root
try:
    from dotenv import load_dotenv
    from pathlib import Path
    load_dotenv(Path(__file__).parent / ".env")
except ImportError:
    pass

year = sys.argv[1]

# Parse optional args
division = None
skip_constraints = set()
run_until_optimal = False
time_limit = 1800
consec_buffer = 6
min_gap = 3
weight_consecutive = 10
quality_order = None
args = sys.argv[2:]
i = 0
while i < len(args):
    if args[i] == "--skip" and i + 1 < len(args):
        skip_constraints = set(c.strip() for c in args[i+1].split(",") if c.strip())
        i += 2
    elif args[i] == "--run-until-optimal":
        run_until_optimal = True
        i += 1
    elif args[i] == "--time-limit" and i + 1 < len(args):
        time_limit = int(args[i+1])
        i += 2
    elif args[i] == "--consec-buffer" and i + 1 < len(args):
        consec_buffer = int(args[i+1])
        i += 2
    elif args[i] == "--min-gap" and i + 1 < len(args):
        min_gap = int(args[i+1])
        i += 2
    elif args[i] == "--weight-consecutive" and i + 1 < len(args):
        weight_consecutive = int(args[i+1])
        i += 2
    elif args[i] == "--quality-order" and i + 1 < len(args):
        quality_order = [c.strip() for c in args[i+1].split(",") if c.strip()]
        i += 2
    else:
        division = args[i]
        i += 1

import yaml as _yaml

season_path = f"data/{year}/season.yaml"
if not os.path.exists(season_path):
    season_path = f"data/{year}/season.json"
    import json as _json
    with open(season_path) as _f:
        _season = _json.load(_f)
else:
    with open(season_path) as _f:
        _season = _yaml.safe_load(_f)
first_cut  = _season.get("first_cut")
second_cut = _season.get("second_cut")
print(f"Season cuts: first={first_cut}  second={second_cut}")

from utils import load_yaml_rows
teams_path = f"data/{year}/workspace/teams.yaml"
if not os.path.exists(teams_path):
    teams_path = f"data/{year}/workspace/teams.json"
all_rows = load_yaml_rows(teams_path)

if division:
    safe = re.sub(r'[^\w]+', '_', division).strip('_')
    result_file = f"data/{year}/results/results_{safe}.csv"
    print(f"Solving single division: {division}")
    print(f"Output: {result_file}")
else:
    result_file = f"data/{year}/results/results.csv"

# locked_divisions from season config → fixtures for these divisions are hard locked
# All other fixtures (from any partial file) are warm-start hints only
locked_divisions = set(_season.get("locked_divisions") or [])

def _load_all_partial(year):
    """Load all partial fixture rows from xlsx and csv sources."""
    rows = []
    from excel import read_excel as _rx
    for _pf in [f"data/{year}/results/partial_full.xlsx", f"data/{year}/results/partial.xlsx"]:
        if os.path.exists(_pf):
            rows.extend(_rx(_pf, "Fixtures"))
            break
    _pcsv = f"data/{year}/results/partial.csv"
    if os.path.exists(_pcsv):
        import csv as _csv
        with open(_pcsv, newline="", encoding="utf-8") as _f:
            rows.extend(_csv.DictReader(_f))
    return rows

_all_partial = _load_all_partial(year)
partial_results = [r for r in _all_partial if r.get("Division","") in locked_divisions]
hint_results    = [r for r in _all_partial if r.get("Division","") not in locked_divisions]

if locked_divisions:
    print(f"Locked divisions: {', '.join(sorted(locked_divisions))}  ({len(partial_results)} fixtures)")

os.makedirs(f"data/{year}/results", exist_ok=True)
logging.basicConfig(stream=sys.stdout, level=logging.INFO)

if skip_constraints:
    print(f"Skipping constraints: {', '.join(sorted(skip_constraints))}")
print(f"Consecutive buffer K={consec_buffer}  Min gap={min_gap}  Consecutive weight={weight_consecutive}")
if quality_order:
    print(f"Quality order: {' → '.join(quality_order)}")

import csv as _csv
import db as _db

_db.set_solving(int(year), True)

def _push_to_db():
    """Push current result CSV to DB — called after each phase completes."""
    if not os.path.exists(result_file):
        return
    try:
        with open(result_file, newline="", encoding="utf-8") as _f:
            _rows = list(_csv.DictReader(_f))
        if _rows:
            _db.upsert_fixtures(int(year), _rows)
            print(f"[db] pushed {len(_rows)} fixtures to database")
    except Exception as _e:
        print(f"[db] push skipped: {_e}")

from fixture import main_rows
main_rows(all_rows, result_file, partial_results=partial_results,
          divisions=[division] if division else None,
          skip_constraints=skip_constraints or None,
          first_cut=first_cut, second_cut=second_cut,
          time_limit=None if run_until_optimal else time_limit,
          consec_buffer=consec_buffer,
          min_gap=min_gap,
          weight_consecutive=weight_consecutive,
          quality_order=quality_order,
          hint_results=hint_results,
          on_phase_complete=_push_to_db)

# Final push — covers Phase 3 results and diagnostic/non-optimize runs
_push_to_db()
_db.set_solving(int(year), False)
