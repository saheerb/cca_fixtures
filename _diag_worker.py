"""
Isolated diagnostic worker — spawned per test by the API.
Runs with OR-Tools C++ logging enabled (capture_log=False) so all output is captured.
Outputs a sentinel line at the end: __RESULT__:{"count": N}
Usage: python3 _diag_worker.py <year> [division|__all__] [--skip c1,c2,...] [--consec-buffer N]
       Omit division (or pass __all__) to run all divisions together.
"""
import sys
import os
import json
import shutil
import tempfile
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

year = sys.argv[1]
division = None
skip_constraints = set()
consec_buffer = 6
min_gap = 3
args = sys.argv[2:]
i = 0
while i < len(args):
    if args[i] == "--skip" and i + 1 < len(args):
        skip_constraints = set(c.strip() for c in args[i+1].split(",") if c.strip())
        i += 2
    elif args[i] == "--consec-buffer" and i + 1 < len(args):
        consec_buffer = int(args[i+1])
        i += 2
    elif args[i] == "--min-gap" and i + 1 < len(args):
        min_gap = int(args[i+1])
        i += 2
    else:
        division = args[i]
        i += 1

import yaml as _yaml

season_path = f"data/{year}/season.yaml"
if not os.path.exists(season_path):
    season_path = f"data/{year}/season.json"
    with open(season_path) as f:
        season = json.load(f)
else:
    with open(season_path) as f:
        season = _yaml.safe_load(f)
first_cut  = season.get("first_cut")
second_cut = season.get("second_cut")

from utils import load_yaml_rows
teams_path = f"data/{year}/workspace/teams.yaml"
if not os.path.exists(teams_path):
    teams_path = f"data/{year}/workspace/teams.json"
all_rows = load_yaml_rows(teams_path)

run_all = (division is None or division == "__all__")
if run_all:
    rows_to_solve = all_rows
    print(f"Running all {len(set(r.get('Division') for r in all_rows))} divisions together")
else:
    rows_to_solve = [r for r in all_rows if r.get("Division") == division]

tmp_dir = tempfile.mkdtemp()
tmp_path = os.path.join(tmp_dir, "result.xlsx")

partial_results = []
from excel import read_excel as _rx
for pf in [f"data/{year}/results/partial_full.xlsx", f"data/{year}/results/partial.xlsx"]:
    if os.path.exists(pf):
        partial_results = _rx(pf, "Fixtures")
        break

try:
    from fixture import process, feasibility_analysis
    if not run_all:
        feasibility_analysis(rows_to_solve, first_cut=first_cut, second_cut=second_cut)
        sys.stdout.flush()
    # capture_log=False: OR-Tools C++ logs go directly to stdout (captured by subprocess pipe)
    print(f"Consecutive buffer K={consec_buffer}  Min gap={min_gap}")
    result = process(
        rows_to_solve, tmp_path, partial_results,
        skip_constraints if skip_constraints else None,
        first_cut, second_cut,
        capture_log=False,
        optimize=False,
        consec_buffer=consec_buffer,
        min_gap=min_gap,
    )
    count = result if isinstance(result, int) else result[0]
except Exception as e:
    count = 0
    print(f"Error: {e}\n\n{traceback.format_exc()}")
finally:
    shutil.rmtree(tmp_dir, ignore_errors=True)

sys.stdout.flush()
if count == 0:
    print("\nNo solution found (INFEASIBLE).")
else:
    print(f"\nFEASIBLE — {count} solution(s) found.")

# Sentinel for the API to extract the count without re-parsing the full log
print(f"__RESULT__:{json.dumps({'count': count})}")
