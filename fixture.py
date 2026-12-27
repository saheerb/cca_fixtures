from ortools.sat.python import cp_model
from utils import *
from excel import *
import shutil
from test import test_results_indexes
from test import test_results
from result_meta import add_result_meta
import logging
import os
import time
import json
from collections import defaultdict

global_solution_cnt = 0


class SolutionPrinter(cp_model.CpSolverSolutionCallback):
    """Print intermediate solutions."""

    def __init__(self, rows, result_file, matches, grounds, teams, dates, limit, show_objective=False, on_write=None):
        cp_model.CpSolverSolutionCallback.__init__(self)
        self._result_file = result_file
        self._rows = rows
        self._matches = matches
        self._teams = teams
        self._dates = dates
        self._grounds = grounds
        self._solution_count = 0
        self._solution_limit = limit
        self._show_objective = show_objective
        self._on_write = on_write

    def on_solution_callback(self):
        global global_solution_cnt
        global_solution_cnt += 1
        self._solution_count += 1   # per-instance counter (safe for parallel runs)
        match_count = 0
        results = []
        if self._show_objective:
            print(f"Solution found : {global_solution_cnt} (score: {int(self.ObjectiveValue())})")
        else:
            print(f"Solution found : {global_solution_cnt}")
        rows = self._rows
        for division in get_all_divisions(rows):
            for h in get_all_teams(rows, division):
                for o in get_all_teams(rows, division):
                    for g in get_grounds(rows, h):
                        for d in get_all_dates(rows):
                            if self.Value(self._matches[(g, h, o, d)]):
                                match_count += 1
                                results.append([g, h, o, d])

        logging.info("Match Count: %i" % match_count)
        logging.info(self._result_file)
        if self._result_file:
            try:
                write_results(results, self._result_file, self._rows, global_solution_cnt)
                if self._on_write:
                    self._on_write()
            except Exception as e:
                logging.warning(f"write_results failed: {e}")
            try:
                test_results_indexes(self._rows, results)
            except AssertionError as e:
                logging.warning(f"test_results_indexes: {e}")
        if self._solution_limit and self._solution_count >= self._solution_limit:
            logging.info("Stop search after %i solutions" % self._solution_limit)
            self.StopSearch()

    def solution_count(self):
        return self._solution_count  # use instance counter, not shared global

def get_halves(team, rows, first_cut=None, second_cut=None):
    if first_cut and second_cut:
        return first_cut, second_cut
    # Legacy fallback — should not be hit when called via the API
    return "2026/06/20", "2026/07/11"

def get_mid_point(team, rows):
    total_available = 0
    mid = 0
    row = get_row_for_team(rows, team)
    for the_date in get_all_dates(rows):
        if row[the_date] not in ["No Play", "Off Request"]:
            total_available += 1
    for the_date in get_all_dates(rows):
        if row[the_date] not in ["No Play", "Off Request"]:
            mid += 1
        if mid == int(total_available/2):
            # logging.debug(f"Team: {team} Mid point: {the_date}")
            return the_date

def must_home_matches(rows):
    states = []
    # must  - Home
    for row in rows:
        ground = row["Ground"]
        home_team = team_name(row)
        division = row["Division"]
        for the_date in get_all_dates(rows):
            states_for_oppositions = []
            if row[the_date] not in ["Home"]:
                continue
            for opposition in get_all_teams(rows, division):
                if opposition == home_team:
                    continue
                states_for_oppositions.append([ground, home_team, opposition, the_date])
            if states_for_oppositions != []:
                states.append(states_for_oppositions)
    return states


def get_must_have_states(matches, partial_results):
    states = []
    for result in partial_results:
      bFound = False
      for match in matches:
        g,h,o,d = match
        if result['Ground'] == g and result['Home'] == h and result['Away'] == o and result['Date'] == d:
          bFound = True
          break

      if bFound:
        states.append(match)
    return states


def must_constraint(model, matches, partial_results):
    must_states = get_must_have_states(matches, partial_results)
    for state in must_states:
        g, h, o, d = state[0], state[1], state[2], state[3]
        model.AddExactlyOne(matches[g, h, o, d])


def partial_ground_lock_constraint(model, matches, partial_results):
    """Block ground+date slots occupied by partial fixtures whose home team is not in this model.

    When solving a single division, partial fixtures from other divisions (e.g. Onyx) are not
    represented as variables, so ground_constraint doesn't block those slots. This constraint
    finds those cross-division ground+date locks and forces all current-model variables at that
    ground+date to 0.
    """
    if not partial_results:
        return

    # Teams present in the current model
    model_home_teams = {h for (g, h, o, d) in matches}

    # (ground, date) pairs locked by partial fixtures whose home team is NOT in this model
    external_locks = set()
    for r in partial_results:
        home = r.get('Home', '')
        if home not in model_home_teams:
            g = r.get('Ground', '')
            d = r.get('Date', '')
            if g and d:
                external_locks.add((g, d))

    if not external_locks:
        return

    # Group current-model variables by (ground, date)
    from collections import defaultdict
    gd_vars = defaultdict(list)
    for (g, h, o, d), var in matches.items():
        gd_vars[(g, d)].append(var)

    for (g, d) in external_locks:
        blocked = gd_vars.get((g, d), [])
        for var in blocked:
            model.Add(var == 0)


def _build_partial_index(partial_results):
    """Return locked_pairs: frozensets {home, away} where BOTH legs are in partial_results.
    Quality constraints (min_gap, consecutive, round_robin_split) are skipped for locked pairs
    because those fixtures are externally decided and immovable."""
    legs = {(r['Home'], r['Away']) for r in partial_results}
    locked_pairs = {
        frozenset([h, a])
        for (h, a) in legs
        if (a, h) in legs
    }
    return locked_pairs


def _all_fixtures_locked(team, div_teams, division, locked_pairs):
    """True when every fixture involving `team` in this division is locked."""
    opponents = [o for o in div_teams[division] if o != team]
    return all(frozenset([team, o]) in locked_pairs for o in opponents)


def _parse_alt_grounds(val):
    """Parse alternative_grounds field. Supports JSON format [{ground, max?}] and legacy comma string.
    Returns list of dicts with keys 'ground' and optionally 'max'."""
    if not val:
        return []
    s = str(val).strip()
    if s.startswith("["):
        try:
            return json.loads(s)
        except (json.JSONDecodeError, ValueError):
            pass
    # Legacy: plain comma-separated ground names
    return [{"ground": g.strip()} for g in s.split(",") if g.strip()]


def _build_lookup_caches(rows):
    """Pre-build O(N) lookup structures once to avoid repeated linear scans inside constraint loops."""
    all_dates = get_all_dates(rows)
    all_divisions = get_all_divisions(rows)
    row_lookup = {team_name(r): r for r in rows}
    team_grounds_cache = {}
    for r in rows:
        t = team_name(r)
        alt_items = _parse_alt_grounds(r.get("Alternative Grounds", ""))
        alt_names = [item["ground"] for item in alt_items]
        team_grounds_cache[t] = [r["Ground"]] + alt_names
    div_teams = {div: get_all_teams(rows, div) for div in all_divisions}
    return all_dates, all_divisions, row_lookup, team_grounds_cache, div_teams


def make_variables(model, rows):
    all_dates, all_divisions, _, team_grounds_cache, div_teams = _build_lookup_caches(rows)
    matches = {}
    for division in all_divisions:
        for h in div_teams[division]:
            for o in div_teams[division]:
                for g in team_grounds_cache[h]:
                    for d in all_dates:
                        matches[g, h, o, d] = model.NewBoolVar(f"match_g{g}_h{h}_o{o}d_{d}")
    print(len(matches))
    return matches

def home_oppostion_match_date_distribution(model, rows, matches, partial_results, first_cut=None, second_cut=None):
    all_dates, all_divisions, _, team_grounds_cache, div_teams = _build_lookup_caches(rows)
    locked_pairs = _build_partial_index(partial_results)
    first_half = defaultdict(list)
    second_half = defaultdict(list)

    for division in all_divisions:
        for h in div_teams[division]:
            fc, sc = get_halves(h, rows, first_cut=first_cut, second_cut=second_cut)
            for o in div_teams[division]:
                if frozenset([h, o]) in locked_pairs:
                    continue
                if h == o:
                    continue
                for g in team_grounds_cache[h]:
                    for d in all_dates:
                        first_half[f"{h}_{o}"].append(matches[g, h, o, d])
                        if fc == d:
                            break
                    for d in all_dates[::-1]:
                        second_half[f"{h}_{o}"].append(matches[g, h, o, d])
                        if sc == d:
                            break

    for k in first_half.keys():
        h, o = k.split("_")
        merged = first_half[f"{h}_{o}"] + first_half[f"{o}_{h}"]
        model.AddAtMostOne(merged)
    for k in second_half.keys():
        h, o = k.split("_")
        merged = second_half[f"{h}_{o}"] + second_half[f"{o}_{h}"]
        model.AddAtMostOne(merged)


def round_robin_split_constraint(model, rows, matches, partial_results):
    """Hard constraint: complete round 1 before round 2.
    For every pair {H, A}, computes the playable dates for that specific pair
    (filtering No Play / No Home / Off Request for both teams), splits at the
    midpoint of those playable dates, then enforces exactly one leg per half."""
    all_dates, all_divisions, row_lookup, team_grounds_cache, div_teams = _build_lookup_caches(rows)
    locked_pairs = _build_partial_index(partial_results)
    blocked_home = {"No Play", "No Home", "Off Request"}
    blocked_away = {"No Play", "Off Request"}

    for division in all_divisions:
        seen = set()
        for h in div_teams[division]:
            for o in div_teams[division]:
                if h == o or (o, h) in seen:
                    continue
                seen.add((h, o))
                if frozenset([h, o]) in locked_pairs:
                    continue

                h_row = row_lookup[h]
                o_row = row_lookup[o]

                # Dates where at least one leg can be played for this pair
                playable = []
                for d in all_dates:
                    h_val = h_row.get(d, "")
                    o_val = o_row.get(d, "")
                    can_h_host = h_val not in blocked_home and o_val not in blocked_away
                    can_o_host = o_val not in blocked_home and h_val not in blocked_away
                    if can_h_host or can_o_host:
                        playable.append(d)

                if len(playable) < 2:
                    continue  # not enough dates to split — skip rather than make infeasible

                mid = len(playable) // 2
                first_half_dates = set(playable[:mid])
                second_half_dates = set(playable[mid:])

                first_vars, second_vars = [], []
                for d in all_dates:
                    for g in team_grounds_cache[h]:
                        v = matches[g, h, o, d]
                        if d in first_half_dates:
                            first_vars.append(v)
                        elif d in second_half_dates:
                            second_vars.append(v)
                    for g in team_grounds_cache[o]:
                        v = matches[g, o, h, d]
                        if d in first_half_dates:
                            first_vars.append(v)
                        elif d in second_half_dates:
                            second_vars.append(v)

                # At most one leg in each half → with exactly 2 legs total,
                # forces exactly one per half.
                model.AddAtMostOne(first_vars)
                model.AddAtMostOne(second_vars)


def home_opposition_match_date_gap(model, rows, matches, partial_results, min_gap=None):
    all_dates, all_divisions, _, team_grounds_cache, div_teams = _build_lookup_caches(rows)
    locked_pairs = _build_partial_index(partial_results)
    team_states = defaultdict(list)

    for division in all_divisions:
        for h in div_teams[division]:
            for o in div_teams[division]:
                for g in team_grounds_cache[h]:
                    for d in all_dates:
                        team_states[f"{h}_{o}_{d}"].append(matches[g, h, o, d])

        # If min_gap not specified, use N-1 capped at D//3 so dense schedules stay feasible
        div_min_gap = min_gap if min_gap is not None else min(len(div_teams[division]) - 1, len(all_dates) // 3)
        for home_team in div_teams[division]:
            for away_team in div_teams[division]:
                if home_team == away_team:
                    continue
                if frozenset([home_team, away_team]) in locked_pairs:
                    continue
                for date_index in range(len(all_dates) - div_min_gap):
                    window = []
                    for i in range(div_min_gap + 1):
                        window += team_states[f"{home_team}_{away_team}_{all_dates[date_index + i]}"]
                        window += team_states[f"{away_team}_{home_team}_{all_dates[date_index + i]}"]
                    model.AddAtMostOne(window)


def _min_window_limit(counts):
    """Find the minimum L such that in any (L+1)-date window, sum(counts) <= L.
    Used to compute the tightest sliding-window limit that a given schedule actually satisfies."""
    n = len(counts)
    for L in range(1, n + 1):
        s = L + 1
        if s > n:
            return L
        if all(sum(counts[i:i + s]) <= L for i in range(n - s + 1)):
            return L
    return n


def _derive_min_consec(all_dates, constraints, H_games, blocked_set):
    """Return the minimum consecutive limit needed given blocked dates and game count."""
    blocked = {d for d, v in constraints.items() if v in blocked_set}
    blocks, cur = [], []
    for d in all_dates:
        if d not in blocked:
            cur.append(d)
        else:
            if cur:
                blocks.append(cur)
                cur = []
    if cur:
        blocks.append(cur)
    if not blocks:
        return H_games

    def max_games_consec(k, c):
        if c == 0: return 0
        return (k // (c + 1)) * c + min(k % (c + 1), c)

    def min_consec_block(k, g):
        for c in range(1, k + 1):
            if max_games_consec(k, c) >= g:
                return c
        return g

    total = sum(len(b) for b in blocks)
    max_c, rem = 0, H_games
    for i, b in enumerate(sorted(blocks, key=len, reverse=True)):
        gi = rem if i == len(blocks) - 1 else min(round(H_games * len(b) / total), len(b), rem)
        gi = max(gi, 0)
        max_c = max(max_c, min_consec_block(len(b), gi))
        rem -= gi
    return max_c


def consecutive_home_or_aways(model, rows, matches, partial_results, buffer=1):
    """Hard constraint: limit consecutive home/away runs per team using a sliding window.
    In any window of (limit+1) consecutive matchweeks, at most limit may be home (or away).
    limit = _derive_min_consec(team) + buffer (K).

    Uses indicator BoolVars plays_home[team,date] / plays_away[team,date] channelled to the
    underlying match variables. Each window constraint then references only (limit+1) variables
    instead of (limit+1)*opponents, giving the LP relaxation a much sparser view.
    """
    all_dates, all_divisions, row_lookup, team_grounds_cache, div_teams = _build_lookup_caches(rows)
    locked_pairs = _build_partial_index(partial_results)
    blocked_home = {"No Play", "No Home", "Off Request"}
    blocked_away = {"No Play", "Off Request"}

    # Collect raw match-variable lists per (team, date) across all divisions.
    home_vars = defaultdict(list)   # (team, date) -> [match BoolVars where team is home]
    away_vars = defaultdict(list)   # (team, date) -> [match BoolVars where team is away]

    for division in all_divisions:
        for h in div_teams[division]:
            for o in div_teams[division]:
                for g in team_grounds_cache[h]:
                    for d in all_dates:
                        home_vars[(h, d)].append(matches[g, h, o, d])
                        away_vars[(o, d)].append(matches[g, h, o, d])

    # Build indicator BoolVars and channel them to raw match vars.
    # plays_home[team, date] = 1 iff team plays at home on that date.
    # Because teams_on_a_day_constraint ensures at most 1 match per team per date,
    # the sum of raw vars is already 0 or 1, so equality channelling is exact.
    plays_home = {}
    plays_away = {}
    all_teams = {t for div in all_divisions for t in div_teams[div]}
    for team in all_teams:
        for d in all_dates:
            h_vars = home_vars.get((team, d), [])
            a_vars = away_vars.get((team, d), [])

            if h_vars:
                ind = model.NewBoolVar(f"ph_{team}_{d}")
                model.Add(sum(h_vars) == ind)
                plays_home[(team, d)] = ind
            else:
                plays_home[(team, d)] = model.NewConstant(0)

            if a_vars:
                ind = model.NewBoolVar(f"pa_{team}_{d}")
                model.Add(sum(a_vars) == ind)
                plays_away[(team, d)] = ind
            else:
                plays_away[(team, d)] = model.NewConstant(0)

    n = len(all_dates)

    for division in all_divisions:
        H_games = len(div_teams[division]) - 1
        for team in div_teams[division]:
            if _all_fixtures_locked(team, div_teams, division, locked_pairs):
                continue

            constraints = row_lookup[team]
            derived_home = _derive_min_consec(all_dates, constraints, H_games, blocked_home)
            home_available = {d for d in all_dates if constraints.get(d, "") not in blocked_home}
            if len(home_available) <= H_games:
                away_constraints = {d: v for d, v in constraints.items()}
                for d in home_available:
                    away_constraints[d] = "No Play"
                derived_away = _derive_min_consec(all_dates, away_constraints, H_games, blocked_away | {"No Play"})
            else:
                derived_away = _derive_min_consec(all_dates, constraints, H_games, blocked_away)

            max_home_consec = derived_home + buffer
            max_away_consec = derived_away + buffer

            # Sliding window using indicator vars — 1 var per slot instead of ~opponents per slot.
            ph = [plays_home[(team, d)] for d in all_dates]
            pa = [plays_away[(team, d)] for d in all_dates]

            for i in range(n - max_home_consec):
                model.Add(sum(ph[i:i + max_home_consec + 1]) <= max_home_consec)

            for i in range(n - max_away_consec):
                model.Add(sum(pa[i:i + max_away_consec + 1]) <= max_away_consec)


# def number_of_matches_constraint(model, rows, valid_states, matches):
#   for division in get_all_divisions(rows):
#     num_home_matches = len(get_all_teams(rows, division)) - 1
#     num_all_matches = num_home_matches * 2
#     num_away_matches = num_home_matches
#     for team in get_all_teams(rows, division):
#       home_team_states = []
#       away_team_states = []
#       home_way_team_states = []
#       for a_state in valid_states:
#         g,h,o,d = a_state[0],a_state[1],a_state[2],a_state[3]
#         if team == h:
#           home_team_states.append(matches[g,h,o,d])
#           home_way_team_states.append(matches[g,h,o,d])
#         if team == o:
#           away_team_states.append(matches[g,h,o,d])
#           home_way_team_states.append(matches[g,h,o,d])
#       model.Add(sum(home_team_states) == num_home_matches)
#       model.Add(sum(away_team_states) == num_away_matches)
#       model.Add(sum(home_way_team_states) == num_all_matches)


def must_home_match_constraint(model, rows, matches):
    # Home condition
    for states in must_home_matches(rows):
        constraints = []
        for a_state in states:
            g, h, o, d = a_state[0], a_state[1], a_state[2], a_state[3]
            constraints.append(matches[g, h, o, d])
        model.AddExactlyOne(constraints)


def teams_on_a_day_constraint(model, rows, matches):
    # team plays atmost one match in a day
    # regardless of ground or opposition
    logging.debug("teams_on_a_day_constraint constraint")
    all_dates, all_divisions, _, team_grounds_cache, div_teams = _build_lookup_caches(rows)
    constraints = defaultdict(list)
    for division in all_divisions:
        for h in div_teams[division]:
            for o in div_teams[division]:
                for g in team_grounds_cache[h]:
                    for d in all_dates:
                        constraints[f"{h}_{d}"].append(matches[g, h, o, d])
                        constraints[f"{o}_{d}"].append(matches[g, h, o, d])

    for constraint in constraints.values():
        model.AddAtMostOne(constraint)


def ground_constraint(model, rows, matches):
    logging.debug("setting ground constraint")
    all_dates, all_divisions, _, team_grounds_cache, div_teams = _build_lookup_caches(rows)
    constraints = defaultdict(list)
    for division in all_divisions:
        for h in div_teams[division]:
            for o in div_teams[division]:
                for g in team_grounds_cache[h]:
                    for d in all_dates:
                        constraints[f"{g}_{d}"].append(matches[g, h, o, d])

    for constraint in constraints.values():
        model.AddAtMostOne(constraint)


def alt_ground_max_constraint(model, rows, matches):
    """Limit how many times a team can use each alternative ground (when a max is set)."""
    logging.debug("setting alt ground max constraint")
    all_dates, all_divisions, _, _, div_teams = _build_lookup_caches(rows)
    for r in rows:
        t = team_name(r)
        division = r.get("Division", "")
        opponents = [o for o in div_teams.get(division, []) if o != t]
        for item in _parse_alt_grounds(r.get("Alternative Grounds", "")):
            max_uses = item.get("max")
            if not max_uses:
                continue
            g = item["ground"]
            usage_vars = [matches[g, t, o, d] for o in opponents for d in all_dates if (g, t, o, d) in matches]
            if usage_vars:
                model.Add(sum(usage_vars) <= int(max_uses))


# def add_consecutive_matches(
#     rows, results, out_file="results/data_with_consecutive.xlsx"
# ):
#     dates = get_all_dates(rows)

#     for team in get_all_teams(rows):
#         # matches are ordered by date
#         matches = _get_all_matches(team, results, type="Home")
#         max_consecutive = 0
#         prev_match = None
#         consecutive = 1
#         for match in matches:
#             if prev_match == None:
#                 consecutive = 1
#             else:
#                 match_date = datetime.strptime(match["Date"], "%Y/%m/%d")
#                 prev_match_date = datetime.strptime(prev_match["Date"], "%Y/%m/%d")
#                 difference = abs((match_date - prev_match_date).days)
#                 if difference <= 7:
#                     consecutive += 1
#                 else:
#                     consecutive = 1
#             if consecutive > max_consecutive:
#                 max_consecutive = consecutive
#             prev_match = match
#         team_row = get_row_for_team(rows, team)
#         team_row["max_consecutive"] = max_consecutive
#     write_excel(rows, out_file)


# def play_cricket_download_format(in_file, out_file):
#   results = read_excel(in_file)
#   result_with_date = []
#   keys = [
#     "Date",
#     "Home Team",	"Away Team",
#     "Division / Cup",	"Ground"
#   ]

#   for result in results:
#     r = {}
#     for key in keys:
#       if key == "Home Team":
#         r[key] = result["Home"]
#       elif key == "Away Team":
#         r[key] = result["Away"]
#       elif key == "Division / Cup":
#         r[key] = result["Division"]
#       else:
#         r[key] = result[key]
#     result_with_date.append(r)
#   write_excel(result_with_date, out_file)

# def play_cricket_upload_format(in_file="results/result.xlsx", out_file="results/play-cricket.xlsx"):
#   results = read_excel(in_file)
#   result_with_date = []
#   keys = [
#             "Division ID",
#             "Match Date", "Time",
#             "Home Team ID",	"Away Team ID",
#             "Ground ID",	"Ground Name",
#             "Umpire 1 ID", "Umpire 2 ID",	"Umpire 3 ID",
#             "Match Ref ID",	"External Match ID"
#   ]

#   for result in results:
#     r = {}
#     for key in keys:
#       if key == "Match Date":
#         yyyy, mm, dd = result["Date"].split("/")
#         r[key] = "%s/%s/%s" % (dd, mm, yyyy)
#       elif key == "Ground Name":
#         if result["Ground ID"] != "":
#           r[key] = ""
#         else:
#           r[key] = result["Ground"]
#       elif key not in result.keys():
#         r[key] = ""
#       else:
#         r[key] = result[key]
#     result_with_date.append(r)
#   write_excel(result_with_date, out_file)


def invlalid_constraints(models, rows, matches):
    logging.debug("Invalid constraints")
    all_dates, all_divisions, row_lookup, team_grounds_cache, div_teams = _build_lookup_caches(rows)

    for division in all_divisions:
        for h in div_teams[division]:
            home_row = row_lookup[h]
            for o in div_teams[division]:
                if h == o:
                    for g in team_grounds_cache[h]:
                        for d in all_dates:
                            models.AddBoolOr(matches[g, h, o, d].Not())
                    continue
                away_row = row_lookup[o]
                for g in team_grounds_cache[h]:
                    for d in all_dates:
                        if home_row[d] in ("No Play", "Off Request", "No Home"):
                            models.AddBoolOr(matches[g, h, o, d].Not())
                        elif away_row[d] in ("No Play", "Off Request"):
                            models.AddBoolOr(matches[g, h, o, d].Not())


def home_opposition_constraint(model, rows, matches):
    logging.debug("setting constraints home-opposition constraint")
    all_dates, all_divisions, _, team_grounds_cache, div_teams = _build_lookup_caches(rows)
    constraints = defaultdict(list)
    for division in all_divisions:
        for h in div_teams[division]:
            for o in div_teams[division]:
                if h == o:
                    continue
                for g in team_grounds_cache[h]:
                    for d in all_dates:
                        constraints[f"{h}_{o}"].append(matches[g, h, o, d])

    for constraint in constraints.values():
        model.AddExactlyOne(constraint)


def feasibility_analysis(rows, first_cut=None, second_cut=None):
    """Print a per-division feasibility summary to stdout. Only prints divisions with errors."""
    all_days = get_all_dates(rows)
    any_error = False
    for division in get_all_divisions(rows):
        teams = get_all_teams(rows, division)
        n = len(teams)
        if n < 2:
            continue
        matches_needed = n * (n - 1)
        max_per_day = n // 2
        min_days_needed = -(-matches_needed // max_per_day)  # ceil div
        margin = len(all_days) - min_days_needed

        errors = []

        if margin < 0:
            errors.append(f"  ⛔ STRUCTURALLY INFEASIBLE — not enough dates ({len(all_days)}) even without constraints (need {min_days_needed})")

        # Per-team: total playable dates (not No Play/Off Request) must cover all matches (home + away)
        # Each team plays 2*(n-1) matches, one per date, so needs at least 2*(n-1) available dates
        total_per_team = 2 * (n - 1)
        for team in sorted(teams):
            row = get_row_for_team(rows, team)
            home_ok  = sum(1 for d in all_days if row.get(d, "") not in ("No Play", "Off Request", "No Home"))
            away_ok  = sum(1 for d in all_days if row.get(d, "") not in ("No Play", "Off Request"))
            play_ok  = away_ok  # dates team can appear in any match
            if home_ok < (n - 1):
                errors.append(f"  ⛔ {team}: needs {n-1} home dates, only {home_ok} available")
            if away_ok < (n - 1):
                errors.append(f"  ⛔ {team}: needs {n-1} away dates, only {away_ok} available")
            if play_ok < total_per_team:
                errors.append(f"  ⛔ {team}: needs {total_per_team} playable dates (home+away), only {play_ok} available ({len(all_days)-play_ok} blocked)")

        # Per-division: sum of floor(available_teams / 2) per date is the true maximum number of
        # matches that can be scheduled. Each date with `a` available teams can host at most
        # floor(a/2) matches (teams_on_a_day prevents playing twice; odd teams means 1 bye).
        # This is tighter than floor(sum(a_i)/2), which overcounts by ignoring the per-date
        # floor — e.g. 9 teams on 1 date + 7 on another gives floor(9/2)+floor(7/2)=4+3=7,
        # not floor(16/2)=8.
        total_slots = sum(
            sum(1 for r in [get_row_for_team(rows, t) for t in teams]
                if r.get(d, "") not in ("No Play", "Off Request")) // 2
            for d in all_days
        )
        if total_slots < matches_needed:
            errors.append(f"  ⛔ Not enough match slots: {total_slots} available across all dates, need {matches_needed} (deficit of {matches_needed - total_slots})")

        # Half-season availability: flag only if a team has 0 playable dates (home or away)
        # in either half — meaning they literally cannot appear in any match that half.
        if first_cut and second_cut:
            h1_dates = [d for d in all_days if d < first_cut]
            h2_dates = [d for d in all_days if d > second_cut]
            for team in sorted(teams):
                row = get_row_for_team(rows, team)
                hard_blocked = ("No Play", "Off Request")
                h1_play = sum(1 for d in h1_dates if row.get(d, "") not in hard_blocked)
                h2_play = sum(1 for d in h2_dates if row.get(d, "") not in hard_blocked)
                if h1_play == 0 and h1_dates:
                    errors.append(f"  ⛔ {team}: cannot play any match in H1 (all dates No Play/Off Request before {first_cut})")
                if h2_play == 0 and h2_dates:
                    errors.append(f"  ⛔ {team}: cannot play any match in H2 (all dates No Play/Off Request after {second_cut})")

        if errors:
            any_error = True
            print(f"\n=== {division} ===")
            for e in errors:
                print(e)

    # Cross-division ground analysis
    # Group by PRIMARY ground only, then calculate capacity counting all grounds each team can use.
    def _all_grounds_for_row(row):
        gs = set()
        p = row.get("Ground", "").strip()
        if p:
            gs.add(p)
        for a in str(row.get("Alternative Grounds", "") or "").split(","):
            a = a.strip()
            if a:
                gs.add(a)
        return gs

    ground_to_teams = {}
    for row in rows:
        g = row.get("Ground", "").strip()
        if g:
            ground_to_teams.setdefault(g, []).append(row)

    cross_errors = []
    for g, ground_rows in ground_to_teams.items():
        divs = set(r.get("Division","") for r in ground_rows)
        if len(divs) < 2:
            continue  # only flag cross-division conflicts
        home_needed = sum(
            len(get_all_teams(rows, r.get("Division",""))) - 1
            for r in ground_rows
        )
        # Per date: count distinct grounds the group can collectively use
        home_slots = 0
        for d in all_days:
            available = set()
            for r in ground_rows:
                if r.get(d, "") not in ("No Play", "Off Request", "No Home"):
                    available.update(_all_grounds_for_row(r))
            home_slots += len(available)
        teams_str = ", ".join(f"{r.get('Club','')} - {r.get('Team','')} ({r.get('Division','')})" for r in ground_rows)
        if home_needed > home_slots:
            cross_errors.append(f"  ⛔ Ground '{g}': {home_needed} home matches needed across {len(divs)} divisions, only {home_slots} available slots — teams: {teams_str}")

    if cross_errors:
        any_error = True
        print(f"\n=== Cross-division shared grounds ===")
        for e in cross_errors:
            print(e)

    if not any_error:
        print("  ✓ No structural errors found.")


def add_gap_objective(model, rows, matches, include_spread=True, weight_consecutive=10):
    """Combined quality objective:
    Maximize:  sum(home-away-pair gaps)                   [if include_spread]
             - weight_consecutive * sum(exponential run penalties)
    Run penalties: run-of-2 → 1×, run-of-3 → +2×, run-of-4 → +4× (geometric; stacks).
    """
    WEIGHT_CONSECUTIVE = weight_consecutive

    all_dates, all_divisions, _, team_grounds_cache, div_teams = _build_lookup_caches(rows)
    D = len(all_dates)

    home_states = defaultdict(list)
    away_states = defaultdict(list)
    team_states  = defaultdict(list)

    for division in all_divisions:
        for h in div_teams[division]:
            for o in div_teams[division]:
                for g in team_grounds_cache[h]:
                    for d in all_dates:
                        home_states[f"{h}_{d}"].append(matches[g, h, o, d])
                        away_states[f"{o}_{d}"].append(matches[g, h, o, d])
                        team_states[f"{h}_{o}_{d}"].append(matches[g, h, o, d])

    gaps = []
    if include_spread:
        # --- Home-away-pair: maximise gap between the two legs of every pair ---
        for division in all_divisions:
            teams = div_teams[division]
            seen: set = set()
            for h in teams:
                for o in teams:
                    if h == o or (o, h) in seen:
                        continue
                    seen.add((h, o))
                    expr_ho = sum(idx * v for idx, d in enumerate(all_dates) for v in team_states.get(f"{h}_{o}_{d}", []))
                    expr_oh = sum(idx * v for idx, d in enumerate(all_dates) for v in team_states.get(f"{o}_{h}_{d}", []))
                    md_ho = model.NewIntVar(0, D - 1, f"md_{h}_{o}")
                    md_oh = model.NewIntVar(0, D - 1, f"md_{o}_{h}")
                    model.Add(md_ho == expr_ho)
                    model.Add(md_oh == expr_oh)
                    gap = model.NewIntVar(0, D - 1, f"gap_{h}_{o}")
                    model.AddAbsEquality(gap, md_ho - md_oh)
                    gaps.append(gap)

    # --- Home-or-away-consecutives: exponential run penalties (effective consecutive) ---
    # Free weeks don't break a run; only the opposite type does.
    # Penalise runs of k=2,3,4 with geometric weights: k=2→1×, k=3→2×, k=4→4×
    weighted_penalties: list = []
    seen_teams: set = set()
    for division in all_divisions:
        for team in div_teams[division]:
            if team in seen_teams:
                continue
            seen_teams.add(team)

            # Build H and A indicators once per team
            h_inds: dict = {}  # date_idx -> BoolVar
            a_inds: dict = {}
            for i, d in enumerate(all_dates):
                hv = home_states.get(f"{team}_{d}", [])
                av = away_states.get(f"{team}_{d}", [])
                if hv:
                    ind = model.NewBoolVar(f"obj_h_{team}_{i}")
                    model.Add(sum(hv) == ind)
                    h_inds[i] = ind
                if av:
                    ind = model.NewBoolVar(f"obj_a_{team}_{i}")
                    model.Add(sum(av) == ind)
                    a_inds[i] = ind

            for role_map, opp_map, kind in [(h_inds, a_inds, "h"), (a_inds, h_inds, "a")]:
                role_slots = sorted(role_map.items())  # [(date_idx, BoolVar), ...]
                for k, w in [(2, 1), (3, 2), (4, 4)]:
                    for start in range(len(role_slots) - k + 1):
                        win = role_slots[start:start + k]
                        first_i, last_i = win[0][0], win[-1][0]
                        r_inds = [ind for _, ind in win]
                        # Opposite-type indicators between first and last role slot
                        opp_between = [opp_map[idx] for idx in range(first_i + 1, last_i)
                                       if idx in opp_map]
                        run_var = model.NewBoolVar(f"eff_run{k}_{kind}_{team}_{start}")
                        if not opp_between:
                            # No potential opposite games → effective run if all played
                            model.AddBoolAnd(r_inds).OnlyEnforceIf(run_var)
                            model.AddBoolOr([x.Not() for x in r_inds]).OnlyEnforceIf(run_var.Not())
                        else:
                            # Effective run only if no opposite game is played between endpoints
                            no_opp = model.NewBoolVar(f"no_opp{k}_{kind}_{team}_{start}")
                            model.Add(sum(opp_between) == 0).OnlyEnforceIf(no_opp)
                            model.Add(sum(opp_between) >= 1).OnlyEnforceIf(no_opp.Not())
                            model.AddBoolAnd(r_inds + [no_opp]).OnlyEnforceIf(run_var)
                            model.AddBoolOr([x.Not() for x in r_inds] + [no_opp.Not()]).OnlyEnforceIf(run_var.Not())
                        weighted_penalties.append((w, run_var))

    # --- Build free-date BoolVars for all teams ---
    # For FREE DATE SPACING: includes No Play dates — they are effectively free weeks and
    # the solver should avoid placing a solver-chosen free date adjacent to them.
    # No Play free_vars are forced to 1 (plays always sum to 0 due to invalid_constraints).
    # For CLUB IDLE: No Play dates are excluded (genuinely forced, not a solver choice).
    no_play_dates: dict = {}
    for row in rows:
        full_name = f"{row.get('Club', '')} - {row.get('Team', '')}"
        np: set = set()
        for d in all_dates:
            if "No Play" in str(row.get(d, "")):
                np.add(d)
        no_play_dates[full_name] = np

    free_vars_all: dict = {}        # (team, date_idx) -> BoolVar
    team_active_idx: dict = {}      # team -> sorted list of active date indices (incl. No Play)
    seen_teams_fv: set = set()
    for division in all_divisions:
        for team in div_teams[division]:
            if team in seen_teams_fv:
                continue
            seen_teams_fv.add(team)
            # Include all division-active dates (No Play dates will have free_var forced to 1)
            active = [
                i for i, d in enumerate(all_dates)
                if home_states.get(f"{team}_{d}") or away_states.get(f"{team}_{d}")
            ]
            team_active_idx[team] = active
            for i in active:
                d = all_dates[i]
                plays = home_states.get(f"{team}_{d}", []) + away_states.get(f"{team}_{d}", [])
                fv = model.NewBoolVar(f"fdsp_{team}_{i}")
                model.Add(sum(plays) == 0).OnlyEnforceIf(fv)
                model.Add(sum(plays) >= 1).OnlyEnforceIf(fv.Not())
                free_vars_all[(team, i)] = fv

    # --- Free date spacing penalties ---
    # Priority 2: gap=0 (adjacent weeks) → w=20 (eff 200); gap=1 (1 game between) → w=5 (eff 50)
    for team, active_indices in team_active_idx.items():
        for idx in range(len(active_indices)):
            for jdx in range(idx + 1, len(active_indices)):
                i, j = active_indices[idx], active_indices[jdx]
                week_diff = j - i
                if week_diff > 2:
                    break
                w_free = 20 if week_diff == 1 else 5  # week_diff=1→gap=0, week_diff=2→gap=1
                both_free = model.NewBoolVar(f"fdsp_pair_{team}_{i}_{j}")
                model.AddBoolAnd([free_vars_all[(team, i)], free_vars_all[(team, j)]]
                                 ).OnlyEnforceIf(both_free)
                model.AddBoolOr([free_vars_all[(team, i)].Not(), free_vars_all[(team, j)].Not()]
                                ).OnlyEnforceIf(both_free.Not())
                weighted_penalties.append((w_free, both_free))

    # --- Club idle penalties ---
    # Priority 1 (worst): 2+ teams from same club free on same date (by solver choice).
    # w=100 per pair of free teams → effective 1000.
    # 2 teams: 1 pair → 1000.  3 teams: 3 pairs → 3000.
    club_teams_map: dict = {}
    for row in rows:
        club = row.get("Club", "")
        full_name = f"{club} - {row.get('Team', '')}"
        if full_name in seen_teams_fv:
            club_teams_map.setdefault(club, [])
            if full_name not in club_teams_map[club]:
                club_teams_map[club].append(full_name)

    for club, club_team_list in club_teams_map.items():
        if len(club_team_list) < 2:
            continue
        for date_idx in range(len(all_dates)):
            d = all_dates[date_idx]
            # Club idle: exclude No Play dates (forced free — not a solver choice)
            eligible = [t for t in club_team_list
                        if (t, date_idx) in free_vars_all and d not in no_play_dates.get(t, set())]
            if len(eligible) < 2:
                continue
            for idx in range(len(eligible)):
                for jdx in range(idx + 1, len(eligible)):
                    t1, t2 = eligible[idx], eligible[jdx]
                    both_free = model.NewBoolVar(f"cidle_{t1}_{t2}_{date_idx}")
                    model.AddBoolAnd([free_vars_all[(t1, date_idx)], free_vars_all[(t2, date_idx)]]
                                     ).OnlyEnforceIf(both_free)
                    model.AddBoolOr([free_vars_all[(t1, date_idx)].Not(),
                                     free_vars_all[(t2, date_idx)].Not()]
                                    ).OnlyEnforceIf(both_free.Not())
                    weighted_penalties.append((100, both_free))

    if gaps or weighted_penalties:
        penalty_expr = sum(w * v for w, v in weighted_penalties)
        model.Maximize(sum(gaps) - WEIGHT_CONSECUTIVE * penalty_expr)


def process(rows, result_file, partial_results=[], skip_constraints=None, first_cut=None, second_cut=None, capture_log=False, optimize=True, time_limit=1800, consec_buffer=4, min_gap=3, weight_consecutive=10, quality_order=None, hint_results=[], on_phase_complete=None):
    """
    skip_constraints: set of constraint names to skip.
    capture_log: if True, suppresses OR-Tools stdout, adds structured summary lines,
                 and returns (count, log_str) instead of count.
    """
    import io, contextlib
    skip = set(skip_constraints or [])
    buf = io.StringIO() if capture_log else None

    def _run():
        all_teams = get_all_teams(rows)
        all_days = get_all_dates(rows)
        all_grounds = get_all_grounds(rows)

        if capture_log:
            print(f"Teams: {len(all_teams)}  Dates: {len(all_days)}  Grounds: {len(all_grounds)}")
            core = [c for c in ["home_opposition","ground","teams_on_a_day","must","must_home","invalid","round_robin_split","min_gap","consecutive"] if c not in skip]
            if skip:
                print(f"Skipped:  {', '.join(sorted(skip))}")
            print(f"Applied:  {', '.join(core)}")
            feasibility_analysis(rows, first_cut=first_cut, second_cut=second_cut)

        def _build_model(extra_skip=frozenset()):
            """Build model skipping user-requested constraints plus any extra_skip set."""
            m = cp_model.CpModel()
            mx = make_variables(m, rows)
            effective_skip = skip | extra_skip
            if "home_opposition" not in effective_skip:
                home_opposition_constraint(m, rows, mx)
            if "ground" not in effective_skip:
                ground_constraint(m, rows, mx)
                alt_ground_max_constraint(m, rows, mx)
            if "teams_on_a_day" not in effective_skip:
                teams_on_a_day_constraint(m, rows, mx)
            if "must" not in effective_skip:
                must_constraint(m, mx, partial_results)
                partial_ground_lock_constraint(m, mx, partial_results)
            if "must_home" not in effective_skip:
                must_home_match_constraint(m, rows, mx)
            if "invalid" not in effective_skip:
                invlalid_constraints(m, rows, mx)
            if "round_robin_split" not in effective_skip:
                round_robin_split_constraint(m, rows, mx, partial_results)
            if "min_gap" not in effective_skip:
                home_opposition_match_date_gap(m, rows, mx, partial_results, min_gap=min_gap)
            if "consecutive" not in effective_skip:
                consecutive_home_or_aways(m, rows, mx, partial_results, buffer=consec_buffer)
            else:
                # Apply the tightest active warmup step (consecutive_warmup_K, tightest first)
                _warmup_milestones = [k for k in [6, 4] if k > consec_buffer]
                for _wk in reversed(_warmup_milestones):
                    if f"consecutive_warmup_{_wk}" not in effective_skip:
                        consecutive_home_or_aways(m, rows, mx, partial_results, buffer=_wk)
                        break
            return m, mx

        STATUS_NAMES = {cp_model.FEASIBLE: "FEASIBLE", cp_model.OPTIMAL: "OPTIMAL",
                        cp_model.INFEASIBLE: "INFEASIBLE", cp_model.UNKNOWN: "UNKNOWN"}

        # Diagnostic mode: single model, stop after first solution
        if not optimize:
            model, matches = _build_model()
            solver = cp_model.CpSolver()
            solver.parameters.log_search_progress = not capture_log
            solver.parameters.num_search_workers = 8
            solver.parameters.stop_after_first_solution = True
            solution_printer = SolutionPrinter(
                rows, None if capture_log else result_file,
                matches, all_grounds, all_teams, all_days, 1
            )
            status = solver.Solve(model, solution_printer)
            if capture_log:
                t = solver.WallTime()
                if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
                    verdict = "FEASIBLE"
                else:
                    verdict = STATUS_NAMES.get(status, str(status))
                print(f"\nResult:    {verdict}")
                print(f"Wall time: {t:.1f}s")
                print(f"Conflicts: {solver.NumConflicts()}")
                print(f"Branches:  {solver.NumBranches()}")
            return solution_printer.solution_count()

        # Optimize mode — incremental phases:
        # Phase 1:   core constraints only → first feasible solution fast (no quality rules)
        # Phase 2.x: add quality constraints one by one, hinting from previous phase
        #            2.1: + round_robin_split
        #            2.2: + min_gap
        #            2.3: + consecutive
        # Phase 3:   same constraints + objective → optimise from Phase 2 hint
        def _run_phase(extra_skip, prev_solver, prev_matches, label, write_result=False, extra_hints=None):
            m, mx = _build_model(extra_skip)
            if prev_solver is not None:
                for key, var in mx.items():
                    m.AddHint(var, prev_solver.Value(prev_matches[key]))
            elif extra_hints:
                # Warm-start Phase 1 from hint_results (not hard-locked, solver can deviate)
                hint_set = set()
                for r in extra_hints:
                    key = (r.get("Ground",""), r.get("Home",""), r.get("Away",""), r.get("Date",""))
                    if key in mx:
                        m.AddHint(mx[key], 1)
                        hint_set.add(key)
                for key, var in mx.items():
                    if key not in hint_set:
                        m.AddHint(var, 0)
            s = cp_model.CpSolver()
            s.parameters.stop_after_first_solution = True
            s.parameters.num_search_workers = 8
            s.parameters.log_search_progress = not capture_log
            out_file = (None if capture_log else result_file) if write_result else None
            printer = SolutionPrinter(rows, out_file, mx, all_grounds, all_teams, all_days, 1)
            print(f"\n--- {label} ---")
            status = s.Solve(m, printer)
            if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
                print(f"    FAILED: {STATUS_NAMES.get(status, str(status))} in {s.WallTime():.1f}s")
                return None, None, None
            print(f"    Done in {s.WallTime():.1f}s")
            return m, mx, s

        # Warmup milestones: proven K values that act as stepping stones toward tight target
        # Computed early so Phase 1's extra_skip includes all consecutive-related names.
        _warmup_milestones = [k for k in [6, 4] if k > consec_buffer]

        # Phase 1: core only — skip ALL quality constraints including warmup names
        all_quality = {"round_robin_split", "min_gap", "consecutive"}
        for _wk in _warmup_milestones:
            all_quality.add(f"consecutive_warmup_{_wk}")
        _, cur_matches, cur_solver = _run_phase(
            frozenset(all_quality),
            None, None,
            "Phase 1: core constraints — first feasible solution",
            extra_hints=hint_results or None)
        if cur_solver is None:
            return 0

        # Phases 2.1 → 2.x: add quality constraints one by one, hinting from previous

        _default_order = ["consecutive", "round_robin_split", "min_gap"]
        _order = quality_order if quality_order else _default_order

        # Expand "consecutive" in the order into warmup steps + final target
        _expanded_order = []
        for c in _order:
            if c == "consecutive":
                for wk in _warmup_milestones:
                    _expanded_order.append(f"consecutive_warmup_{wk}")
            _expanded_order.append(c)

        all_quality = {"round_robin_split", "min_gap", "consecutive"}
        for wk in _warmup_milestones:
            all_quality.add(f"consecutive_warmup_{wk}")

        _labels = {
            "round_robin_split": "round_robin_split",
            "min_gap":           "min_gap",
            "consecutive":       f"consecutive (K={consec_buffer})",
        }
        for wk in _warmup_milestones:
            _labels[f"consecutive_warmup_{wk}"] = f"consecutive (K={wk} warmup)"

        quality_steps = [
            (c, f"Phase 2.{i+1}: + {_labels[c]}" + (" — all hard constraints" if i == len(_expanded_order) - 1 else ""))
            for i, c in enumerate(_expanded_order)
        ]
        # Skipping "consecutive" also skips all warmup steps
        active_steps = [(c, l) for c, l in quality_steps
                        if c not in skip and not (c.startswith("consecutive_warmup_") and "consecutive" in skip)]
        remaining_skip = set(all_quality)
        for i, (constraint, label) in enumerate(active_steps):
            remaining_skip.discard(constraint)
            _, cur_matches, cur_solver = _run_phase(
                frozenset(remaining_skip),
                cur_solver, cur_matches,
                label,
                write_result=True)
            if cur_solver is None:
                return 0
            if on_phase_complete:
                on_phase_complete()

        model, matches = _build_model(frozenset(remaining_skip))
        for key, var in matches.items():
            model.AddHint(var, cur_solver.Value(cur_matches[key]))

        print("\n--- Phase 3: + objective — optimising ---")
        if "distribution" not in skip:
            add_gap_objective(model, rows, matches, include_spread=True, weight_consecutive=weight_consecutive)

        solver = cp_model.CpSolver()
        solver.parameters.log_search_progress = not capture_log
        solver.parameters.num_search_workers = 8
        if time_limit:
            solver.parameters.max_time_in_seconds = time_limit
        show_obj = "distribution" not in skip
        solution_printer = SolutionPrinter(
            rows, None if capture_log else result_file,
            matches, all_grounds, all_teams, all_days, 0,
            show_objective=show_obj,
            on_write=on_phase_complete,
        )
        status = solver.Solve(model, solution_printer)

        if capture_log:
            t = solver.WallTime()
            cnt = solution_printer.solution_count()
            if status == cp_model.OPTIMAL:
                verdict = f"OPTIMAL — best possible schedule found"
            elif status == cp_model.FEASIBLE:
                if time_limit:
                    verdict = f"BEST IN TIME — {cnt} improving solution(s) found, stopped at {t:.0f}s (not proven optimal)"
                else:
                    verdict = f"FEASIBLE — {cnt} improving solution(s) found in {t:.0f}s"
            else:
                verdict = STATUS_NAMES.get(status, str(status))
            if show_obj and cnt:
                verdict += f", final score: {int(solver.ObjectiveValue())}"
            print(f"\nResult:    {verdict}")
            print(f"Wall time: {t:.1f}s")
            print(f"Conflicts: {solver.NumConflicts()}")
            print(f"Branches:  {solver.NumBranches()}")
        else:
            logging.debug("  - status    : %i %i" % (status, cp_model.FEASIBLE))
            logging.debug("  - conflicts : %i" % solver.NumConflicts())
            logging.debug("  - wall time : %f s" % solver.WallTime())

        return solution_printer.solution_count()

    if capture_log:
        with contextlib.redirect_stdout(buf):
            count = _run()
        return count, buf.getvalue()
    else:
        return _run()


def main_rows(all_rows, result_file, partial_results=None, divisions=None, skip_constraints=None, first_cut=None, second_cut=None, time_limit=1800, consec_buffer=4, min_gap=3, weight_consecutive=10, quality_order=None, hint_results=None, on_phase_complete=None):
    """Like main() but accepts pre-loaded rows instead of a file path."""
    if divisions is not None:
        all_rows = [row for row in all_rows if row["Division"] in divisions]
    if process(all_rows, result_file, partial_results or [], skip_constraints=skip_constraints, first_cut=first_cut, second_cut=second_cut, time_limit=time_limit, consec_buffer=consec_buffer, min_gap=min_gap, weight_consecutive=weight_consecutive, quality_order=quality_order, hint_results=hint_results or [], on_phase_complete=on_phase_complete) == 0:
        print("No solution..")


def main(data_file, result_file, partial_file=None, run_one_after_another=False, divisions=None, skip_constraints=None, first_cut=None, second_cut=None):
    """
    divisions: if set, only rows whose Division is in this list are solved.
               Overrides the hardcoded whitelist in the else branch.
    skip_constraints: set of constraint names to skip (see process() docstring).
    """
    solution_found = False

    partial_results = []
    if partial_file:
        partial_results = read_excel(partial_file, "Fixtures")

    all_rows = read_excel(data_file, "Grounds")
    # print ("++++")
    # print (all_rows)
    if run_one_after_another:
        partial_tmp_file = "2025/workspace/result-partial.xlsx"
        processed_divisions = []
        if partial_file == None:
            write_excel({}, partial_tmp_file)
        else:
            shutil.copy(partial_file, partial_tmp_file)

        for division in get_all_divisions(all_rows):
            solution_found = False
            # if division in ["CCA Junior League 4 South"]:
            #   continue
            print(f"Solving: {division}")
            partial_results = read_excel(partial_tmp_file)
  
            if division not in processed_divisions:
                processed_divisions.append(division)
            rows = []
            for row in all_rows:
                if row["Division"] in processed_divisions:
                    result_tmp_file = f"2024/tmp/{division}.xlsx"
                    rows.append(row)

            if process(rows, result_tmp_file, partial_results, skip_constraints=skip_constraints, first_cut=first_cut, second_cut=second_cut) == 0:
                print(f"No solution..")
                sys.exit()
            else:
                shutil.copyfile(result_tmp_file, partial_tmp_file)
            solution_found = True
    else:
        if divisions is not None:
            # Caller-supplied filter (e.g. single-division solve from the API)
            all_rows = [row for row in all_rows if row["Division"] in divisions]
        else:
            # Legacy hardcoded whitelist
            _whitelist = [
                "Premier League Division 1",
                "Premier League Division 2",
                "Premier League Division 3",
                "CCA Senior League Division 1",
                "CCA Senior League Division 2",
                "CCA Senior League Division 3",
                "CCA Junior League 1 South",
                "CCA Junior League 1 North",
                "CCA Junior League 2 South",
                "CCA Junior League 2 North",
                "CCA Junior League 3 South",
                "CCA Junior League 3 North",
                "CCA Junior League 3 West",
                "CCA Junior League 4 South",
                "CCA Junior League 4 North",
                "CCA Junior League 4 West",
                "CCA Junior League 5 South",
                "CCA Junior League 5 North",
            ]
            all_rows = [row for row in all_rows if row["Division"] in _whitelist]
        # print (all_rows)
        if process(all_rows, result_file, partial_results, skip_constraints=skip_constraints, first_cut=first_cut, second_cut=second_cut) == 0:
            print(f"No solution..")
        else:
            solution_found = True

    if solution_found:
        if run_one_after_another:
            shutil.copyfile(result_tmp_file, result_file)
            pass
        
        results = read_excel(result_file)
        add_result_meta(all_rows, results, result_file)


if __name__ == "__main__":
    import yaml as _yaml
    logging.basicConfig(stream=sys.stdout, level=logging.DEBUG)

    year = "2027"
    teams_file  = f"data/{year}/workspace/teams.yaml"
    season_file = f"data/{year}/season.yaml"
    result_file = f"data/{year}/results/results.csv"
    partial_file = f"data/{year}/results/partial_full.xlsx"

    with open(season_file) as _f:
        _season = _yaml.safe_load(_f)
    first_cut  = _season.get("first_cut")
    second_cut = _season.get("second_cut")

    from utils import load_yaml_rows
    all_rows = load_yaml_rows(teams_file)

    partial_results = []
    if os.path.exists(partial_file):
        partial_results = read_excel(partial_file, "Fixtures")

    os.makedirs(f"data/{year}/results", exist_ok=True)
    main_rows(all_rows, result_file, partial_results=partial_results,
              first_cut=first_cut, second_cut=second_cut)
