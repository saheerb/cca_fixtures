"""
Pre-run validator for data.xlsx.
Run before the solver to catch problems early.

Usage:
    python3 validate.py data/2026/workspace/data.xlsx
    python3 validate.py data/2027/workspace/data.xlsx 2027/06/19 2027/07/10
"""
import sys
import re
from utils import get_all_dates, get_all_divisions, get_all_teams, get_row_for_team, get_grounds, team_name
from excel import read_excel

VALID_VALUES = {"", "No Play", "No Home", "Home", "Off Request"}
REQUIRED_COLUMNS = ["Division", "Div URL", "Club", "Team", "Team URL", "Ground URL", "Ground", "Alternative Grounds", "Max Consecutive"]

errors = []
warnings = []


def error(msg):
    errors.append(f"  ERROR: {msg}")


def warn(msg):
    warnings.append(f"  WARN:  {msg}")


def check_required_columns(rows):
    if not rows:
        error("No rows found in Grounds sheet")
        return
    for col in REQUIRED_COLUMNS:
        if col not in rows[0]:
            error(f"Missing required column: '{col}'")


def check_date_columns(rows):
    all_dates = get_all_dates(rows)
    if not all_dates:
        error("No date columns found (expected format YYYY/MM/DD)")
        return

    if all_dates != sorted(all_dates):
        warn("Date columns are not in chronological order")

    for row in rows[:1]:
        for col in row:
            if re.match(r"\d{4}[/-]\d{2}[/-]\d{2}", col) and col not in all_dates:
                warn(f"Column '{col}' looks like a date but doesn't match YYYY/MM/DD format")


def check_cell_values(rows):
    all_dates = get_all_dates(rows)
    for row in rows:
        t = team_name(row)
        for d in all_dates:
            val = row.get(d, "")
            if val not in VALID_VALUES:
                error(f"{t}: unexpected value '{val}' on {d} (valid: {VALID_VALUES})")


def check_divisions(rows):
    for division in get_all_divisions(rows):
        teams = get_all_teams(rows, division)
        if len(teams) < 2:
            error(f"Division '{division}' has only {len(teams)} team(s) — need at least 2")

        seen = set()
        for t in teams:
            if t in seen:
                error(f"Duplicate team '{t}' in division '{division}'")
            seen.add(t)


def check_home_availability(rows):
    all_dates = get_all_dates(rows)
    for division in get_all_divisions(rows):
        teams = get_all_teams(rows, division)
        matches_needed = len(teams) - 1

        for team in teams:
            row = get_row_for_team(rows, team)
            home_dates = [d for d in all_dates if row[d] not in ("No Play", "Off Request", "No Home")]
            away_dates = [d for d in all_dates if row[d] not in ("No Play", "Off Request")]

            if len(home_dates) < matches_needed:
                error(
                    f"{team} ({division}): only {len(home_dates)} home-eligible date(s), "
                    f"needs {matches_needed}"
                )
            if len(away_dates) < matches_needed:
                error(
                    f"{team} ({division}): only {len(away_dates)} away-eligible date(s), "
                    f"needs {matches_needed}"
                )


def check_ground_conflicts(rows):
    all_dates = get_all_dates(rows)
    seen_conflicts = set()
    for division in get_all_divisions(rows):
        for team in get_all_teams(rows, division):
            row = get_row_for_team(rows, team)
            ground = row["Ground"]
            for other_division in get_all_divisions(rows):
                for other_team in get_all_teams(rows, other_division):
                    if other_team == team:
                        continue
                    other_row = get_row_for_team(rows, other_team)
                    if other_row["Ground"] != ground:
                        continue
                    for d in all_dates:
                        if row[d] == "Home" and other_row[d] == "Home":
                            key = tuple(sorted([team, other_team]) + [d])
                            if key not in seen_conflicts:
                                seen_conflicts.add(key)
                                error(
                                    f"Ground conflict: '{ground}' on {d} — "
                                    f"both {team} and {other_team} marked 'Home'"
                                )


def check_alternative_grounds(rows):
    import json
    for row in rows:
        t = team_name(row)
        alt = str(row.get("Alternative Grounds", "") or "").strip()
        if not alt:
            continue
        if alt.startswith("["):
            try:
                items = json.loads(alt)
                grounds = [item["ground"] for item in items]
            except (json.JSONDecodeError, ValueError, KeyError):
                warn(f"{t}: alternative grounds JSON is invalid: '{alt}'")
                continue
        else:
            grounds = alt.split(",")
        for g in grounds:
            if g != g.strip():
                warn(f"{t}: alternative ground '{g}' has leading/trailing spaces")


def check_max_consecutive(rows):
    for row in rows:
        t = team_name(row)
        val = row.get("Max Consecutive", "")
        if val == "":
            continue
        try:
            int(val)
        except ValueError:
            error(f"{t}: 'Max Consecutive' value '{val}' is not an integer")


def _all_grounds_for_row(row):
    """Return the set of all grounds a team can use (primary + alternatives)."""
    grounds = set()
    primary = row.get("Ground", "").strip()
    if primary:
        grounds.add(primary)
    alt = row.get("Alternative Grounds", "").strip()
    if alt:
        for a in alt.split(","):
            a = a.strip()
            if a:
                grounds.add(a)
    return grounds


def check_partial_locked_home_slots(rows, partial_results):
    """Check that each team has enough home slots after accounting for partial-locked ground dates.

    Partial fixtures lock a (ground, date) pair — no other team can play home there that day.
    This can reduce available home slots for CCA/Junior teams sharing a ground with Onyx teams.

    Teams whose home games are already fully in partial are skipped (nothing left to schedule).
    For partly-scheduled teams, we check that enough free slots remain for the unscheduled games.
    """
    if not partial_results:
        return

    # Build mapping: (ground, date) -> home team for each partial fixture
    locked_ground_dates = {}  # (ground, date) -> home_team
    for r in partial_results:
        g = r.get("Ground", "").strip()
        d = r.get("Date", "").strip()
        h = r.get("Home", "").strip()
        if g and d and h:
            locked_ground_dates[(g, d)] = h

    # Count how many home games each team already has locked in partial
    partial_home_count = {}
    for r in partial_results:
        h = r.get("Home", "").strip()
        if h:
            partial_home_count[h] = partial_home_count.get(h, 0) + 1

    all_dates = get_all_dates(rows)
    for division in get_all_divisions(rows):
        teams = get_all_teams(rows, division)
        matches_needed = len(teams) - 1

        for team in teams:
            already_locked = partial_home_count.get(team, 0)
            still_needed = matches_needed - already_locked
            if still_needed <= 0:
                continue  # all home games already scheduled in partial

            row = get_row_for_team(rows, team)
            all_grounds = _all_grounds_for_row(row)

            # Free home slots: team is available AND at least one of their grounds is not locked
            free_dates = [
                d for d in all_dates
                if row.get(d, "") not in ("No Play", "Off Request", "No Home")
                and any(
                    (g, d) not in locked_ground_dates or locked_ground_dates[(g, d)] == team
                    for g in all_grounds
                )
            ]

            if len(free_dates) < still_needed:
                raw_home = [d for d in all_dates if row.get(d, "") not in ("No Play", "Off Request", "No Home")]
                lost = len(raw_home) - len(free_dates)
                error(
                    f"{team} ({division}): only {len(free_dates)} home slot(s) after partial fixture locks "
                    f"({lost} date(s) blocked by locked fixtures), needs {still_needed} more "
                    f"({already_locked} already in partial)"
                )


def check_alternative_ground_capacity(rows, partial_results):
    """Check that alternative grounds have enough spare capacity to absorb overflow games.

    When a team's primary ground is blocked by partial locks, they must use an alternative.
    If primary-only teams already fill the alternative ground, there's no room for the overflow.
    """
    if not partial_results:
        return

    locked_ground_dates = {}
    for r in partial_results:
        g = r.get("Ground", "").strip()
        d = r.get("Date", "").strip()
        h = r.get("Home", "").strip()
        if g and d and h:
            locked_ground_dates[(g, d)] = h

    partial_home_count = {}
    for r in partial_results:
        h = r.get("Home", "").strip()
        if h:
            partial_home_count[h] = partial_home_count.get(h, 0) + 1

    all_dates = get_all_dates(rows)

    # For each team: how many games overflow to alternative grounds?
    # overflow[g] = total games that MUST be played at ground g due to primary being blocked
    ground_overflow = {}  # g -> list of (team, overflow_count)

    for division in get_all_divisions(rows):
        teams = get_all_teams(rows, division)
        matches_needed = len(teams) - 1

        for team in teams:
            already_locked = partial_home_count.get(team, 0)
            still_needed = matches_needed - already_locked
            if still_needed <= 0:
                continue

            row = get_row_for_team(rows, team)
            primary = row.get("Ground", "").strip()
            all_grounds = _all_grounds_for_row(row)
            alt_grounds = all_grounds - {primary}
            if not alt_grounds:
                continue  # no alternatives, skip

            # Slots at primary after partial locks
            primary_slots = sum(
                1 for d in all_dates
                if row.get(d, "") not in ("No Play", "Off Request", "No Home")
                and ((primary, d) not in locked_ground_dates or locked_ground_dates[(primary, d)] == team)
            )
            overflow = max(0, still_needed - primary_slots)
            if overflow == 0:
                continue

            for g in alt_grounds:
                ground_overflow.setdefault(g, []).append((team, overflow))

    # For each alternative ground with overflow demand, check capacity
    for g, overflows in ground_overflow.items():
        total_overflow = sum(n for _, n in overflows)

        # Count available slots at g: dates not locked by partial (for other teams)
        # and at least one team that uses g as primary can play there
        # Capacity = dates where g is free from external partial locks
        g_free_dates = [
            d for d in all_dates
            if (g, d) not in locked_ground_dates
        ]
        # Also subtract dates locked by primary users of g that are locked in partial
        # (they're already counted in partial but don't add new demand)

        # Primary-only demand at g (teams with g as primary and no alternatives)
        primary_demand = 0
        primary_teams = []
        for division in get_all_divisions(rows):
            for team in get_all_teams(rows, division):
                row = get_row_for_team(rows, team)
                if row.get("Ground", "").strip() != g:
                    continue
                if _all_grounds_for_row(row) != {g}:
                    continue  # has alternatives, not primary-only
                already_locked = partial_home_count.get(team, 0)
                still_needed = len(get_all_teams(rows, division)) - 1 - already_locked
                if still_needed <= 0:
                    continue
                primary_demand += still_needed
                primary_teams.append((team, row))

        # Effective capacity: slots where at least one primary-only team can play
        # (conservative: if no primary teams, use all free dates)
        if primary_teams:
            capacity = sum(
                1 for d in g_free_dates
                if any(row.get(d, "") not in ("No Play", "Off Request", "No Home")
                       for _, row in primary_teams)
            )
        else:
            capacity = len(g_free_dates)

        spare = capacity - primary_demand
        if total_overflow > spare:
            overflow_teams = ", ".join(f"{t} ({n} game(s))" for t, n in overflows)
            error(
                f"Ground '{g}': primary teams need {primary_demand} of {capacity} available slots "
                f"(spare: {spare}), but alternative users need {total_overflow} more slot(s) "
                f"[overflow from: {overflow_teams}]"
            )


def check_cross_division_grounds(rows):
    """Flag grounds shared across divisions where total home matches needed > available slots.

    Accounts for alternative grounds: on each date, capacity = number of distinct
    grounds the group can collectively use (teams that can host contribute all their grounds).
    """
    all_dates = get_all_dates(rows)
    ground_to_rows = {}
    for row in rows:
        g = row.get("Ground", "").strip()
        if not g:
            continue
        ground_to_rows.setdefault(g, []).append(row)

    for g, ground_rows in ground_to_rows.items():
        divs = set(r.get("Division", "") for r in ground_rows)
        if len(divs) < 2:
            continue
        home_needed = sum(
            len(get_all_teams(rows, r.get("Division", ""))) - 1
            for r in ground_rows
        )
        # Per date: count distinct grounds the group can collectively use
        home_slots = 0
        for d in all_dates:
            available_grounds = set()
            for r in ground_rows:
                if r.get(d, "") not in ("No Play", "Off Request", "No Home"):
                    available_grounds.update(_all_grounds_for_row(r))
            home_slots += len(available_grounds)

        if home_needed > home_slots:
            div_list = ", ".join(sorted(divs))
            teams_list = ", ".join(
                f"{r.get('Club','')} {r.get('Team','')}" for r in ground_rows
            )
            error(
                f"Ground '{g}' shared across {len(divs)} divisions ({div_list}): "
                f"{home_needed} home matches needed but only {home_slots} available slots "
                f"[teams: {teams_list}]"
            )


def check_halves_dates(rows, first_cut, second_cut):
    all_dates = get_all_dates(rows)
    if first_cut not in all_dates:
        error(f"get_halves() first cutoff '{first_cut}' not found in date columns")
    if second_cut not in all_dates:
        error(f"get_halves() second cutoff '{second_cut}' not found in date columns")


def run_rows(rows, first_cut, second_cut, partial_results=None):
    """Run all checks against an already-loaded list of row dicts."""
    check_required_columns(rows)
    check_date_columns(rows)
    check_cell_values(rows)
    check_divisions(rows)
    check_home_availability(rows)
    check_ground_conflicts(rows)
    check_alternative_grounds(rows)
    check_max_consecutive(rows)
    check_cross_division_grounds(rows)
    check_halves_dates(rows, first_cut, second_cut)
    check_partial_locked_home_slots(rows, partial_results)
    check_alternative_ground_capacity(rows, partial_results)


def run(data_file, first_cut, second_cut):
    print(f"Validating: {data_file}\n")
    try:
        rows = read_excel(data_file, "Grounds")
    except Exception as e:
        print(f"  ERROR: Could not read file: {e}")
        sys.exit(1)

    run_rows(rows, first_cut, second_cut)

    if errors:
        print("ERRORS (will likely cause infeasibility or crash):")
        for e in errors:
            print(e)
        print()
    if warnings:
        print("WARNINGS (worth checking):")
        for w in warnings:
            print(w)
        print()

    if not errors and not warnings:
        print("All checks passed.")
    elif not errors:
        print(f"No errors. {len(warnings)} warning(s).")
    else:
        print(f"{len(errors)} error(s), {len(warnings)} warning(s).")
        sys.exit(1)


if __name__ == "__main__":
    if len(sys.argv) < 4:
        print("Usage: python3 validate.py <data.xlsx> <first_half_cutoff> <second_half_cutoff>")
        print("Example: python3 validate.py data/2026/workspace/data.xlsx 2026/06/20 2026/07/11")
        sys.exit(1)

    run(sys.argv[1], sys.argv[2], sys.argv[3])
