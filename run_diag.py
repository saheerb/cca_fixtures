"""
Single-division diagnostic runner — called by the API as a subprocess.
Runs with OR-Tools C++ logging enabled so all output goes to stdout.
Usage: python3 -u run_diag.py <year> <division> [--skip c1,c2,...]
"""
import sys
import os
import json

# Ensure project root is on path (this script lives in the project root)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

year = sys.argv[1]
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

if not division:
    print("ERROR: division required", file=sys.stderr)
    sys.exit(1)

data_file = f"data/{year}/workspace/data.xlsx"

season_path = f"data/{year}/season.json"
with open(season_path) as f:
    season = json.load(f)
first_cut  = season.get("first_cut")
second_cut = season.get("second_cut")

print(f"Division: {division}")
print(f"Season cuts: first={first_cut}  second={second_cut}")
if skip_constraints:
    print(f"Skipping constraints: {', '.join(sorted(skip_constraints))}")
print("-" * 60)

sys.stdout.flush()

from excel import read_excel
all_rows = read_excel(data_file, "Grounds")
div_rows = [r for r in all_rows if r.get("Division") == division]

if not div_rows:
    print(f"ERROR: division '{division}' not found in data.xlsx")
    sys.exit(1)

import tempfile, shutil
tmp_dir = tempfile.mkdtemp()
tmp_path = os.path.join(tmp_dir, "result.xlsx")

try:
    from fixture import process, feasibility_analysis
    print("=== Feasibility Analysis ===")
    feasibility_analysis(div_rows)
    print("=" * 60)
    sys.stdout.flush()
    # capture_log=False so OR-Tools C++ logs go directly to stdout
    result = process(
        div_rows, tmp_path, [],
        skip_constraints if skip_constraints else None,
        first_cut, second_cut,
        capture_log=False,
    )
    count = result if isinstance(result, int) else result[0]
    print("-" * 60)
    print(f"Solutions found: {count}")
    print("FEASIBLE" if count > 0 else "INFEASIBLE")
finally:
    shutil.rmtree(tmp_dir, ignore_errors=True)
