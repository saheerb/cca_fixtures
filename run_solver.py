"""
Solver wrapper — called by the API as a subprocess.
Usage: python3 -u run_solver.py <year> [division] [--skip c1,c2,...]
"""
import sys
import os
import re
import logging

year = sys.argv[1]

# Parse optional args
division = None
skip_constraints = set()
args = sys.argv[2:]
i = 0
while i < len(args):
    if args[i] == "--skip" and i + 1 < len(args):
        skip_constraints = set(c.strip() for c in args[i+1].split(",") if c.strip())
        i += 2
    else:
        division = args[i]
        i += 1

import json

season_path = f"data/{year}/season.json"
with open(season_path) as _f:
    _season = json.load(_f)
first_cut  = _season.get("first_cut")
second_cut = _season.get("second_cut")
print(f"Season cuts: first={first_cut}  second={second_cut}")

import yaml as _yaml
teams_path = f"data/{year}/workspace/teams.yaml"
if not os.path.exists(teams_path):
    teams_path = f"data/{year}/workspace/teams.json"
with open(teams_path) as _f:
    _teams = _yaml.safe_load(_f) if teams_path.endswith(".yaml") else json.load(_f)

def _teams_to_rows(teams):
    rows = []
    for t in teams:
        row = {
            "Division": t["division"], "Div URL": t.get("div_url", ""),
            "Club": t["club"], "Team": t["team"],
            "Team URL": t.get("team_url", ""), "Ground URL": t.get("ground_url", ""),
            "Ground": t.get("ground", ""),
            "Alternative Grounds": t.get("alternative_grounds", ""),
            "Max Consecutive": t.get("max_consecutive", ""),
        }
        row.update(t.get("constraints", {}))
        rows.append(row)
    return rows

all_rows = _teams_to_rows(_teams)

if division:
    safe = re.sub(r'[^\w]+', '_', division).strip('_')
    result_file = f"data/{year}/results/results_{safe}.xlsx"
    print(f"Solving single division: {division}")
    print(f"Output: {result_file}")
else:
    result_file = f"data/{year}/results/results.xlsx"

partial_full = f"data/{year}/results/partial_full.xlsx"
partial = f"data/{year}/results/partial.xlsx"
partial_results = []
if os.path.exists(partial_full):
    from excel import read_excel as _rx
    partial_results = _rx(partial_full, "Fixtures")
elif os.path.exists(partial):
    from excel import read_excel as _rx
    partial_results = _rx(partial, "Fixtures")

os.makedirs(f"data/{year}/results", exist_ok=True)
logging.basicConfig(stream=sys.stdout, level=logging.INFO)

if skip_constraints:
    print(f"Skipping constraints: {', '.join(sorted(skip_constraints))}")

from fixture import main_rows
main_rows(all_rows, result_file, partial_results=partial_results,
          divisions=[division] if division else None,
          skip_constraints=skip_constraints or None,
          first_cut=first_cut, second_cut=second_cut)
