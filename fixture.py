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

global_solution_cnt = 0


class SolutionPrinter(cp_model.CpSolverSolutionCallback):
    """Print intermediate solutions."""

    def __init__(self, rows, result_file, matches, grounds, teams, dates, limit):
        cp_model.CpSolverSolutionCallback.__init__(self)
        self._result_file = result_file
        self._rows = rows
        # self._valid_states = valid_states
        self._matches = matches
        self._teams = teams
        self._dates = dates
        self._grounds = grounds
        self._solution_count = 0
        self._solution_limit = limit

    def on_solution_callback(self):
        global global_solution_cnt
        global_solution_cnt += 1
        self._solution_count += 1   # per-instance counter (safe for parallel runs)
        match_count = 0
        results = []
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


def make_variables(model, rows):
    matches = {}
    for division in get_all_divisions(rows):
        for h in get_all_teams(rows, division):
            for o in get_all_teams(rows, division):
                for g in get_grounds(rows, h):
                    for d in get_all_dates(rows):
                        matches[g, h, o, d] = model.NewBoolVar(
                            f"match_g{g}_h{h}_o{o}d_{d}"
                        )
    print (len(matches))
    return matches

def home_oppostion_match_date_distribution(model, rows, matches, partial_results, first_cut=None, second_cut=None):
    first_half = {}
    second_half = {}
    all_dates = get_all_dates(rows)
    teams_in_result = get_all_teams_in_result(partial_results)
    for division in get_all_divisions(rows):
        for h in get_all_teams(rows, division):
            # find the midpoint
            # if there is partial result 
            if h in teams_in_result:
                continue
                # continue
            # first available x/2 dates
            # mid_date = get_mid_point(h, rows)
            fc, sc = get_halves(h, rows, first_cut=first_cut, second_cut=second_cut)

            for o in get_all_teams(rows, division):
                # if there is partial result 
                if o in teams_in_result:
                    continue
                if h == o:
                    continue
                for g in get_grounds(rows, h):
                    for d in all_dates:
                        try:
                            first_half[f"{h}_{o}"].append(matches[g, h, o, d])
                        except KeyError:
                            first_half[f"{h}_{o}"] = []
                            first_half[f"{h}_{o}"].append(matches[g, h, o, d])

                        if fc == d:
                            break

                    for d in all_dates[::-1]:
                        try:
                            second_half[f"{h}_{o}"].append(matches[g, h, o, d])
                        except KeyError:
                            second_half[f"{h}_{o}"] = []
                            second_half[f"{h}_{o}"].append(matches[g, h, o, d])

                        if sc == d:
                            break

    # print (team_states)
    # for team_state in team_states.values():
    #     # print (team_state)
    #     model.AddAtMostOne(team_state)
    

    for k in first_half.keys():
        h,o=k.split("_")
        merged = first_half[f"{h}_{o}"] + first_half[f"{o}_{h}"]
        model.AddAtMostOne(merged)
    for k in second_half.keys():
        h,o=k.split("_")
        merged = second_half[f"{h}_{o}"] + second_half[f"{o}_{h}"]
        model.AddAtMostOne(merged)
        # time.sleep(1)


def home_opposition_match_date_gap(model, rows, matches, partial_results):
    # setting this too high wont really work 
    consecutives = 3
    team_states = {}
    all_dates = get_all_dates(rows)
    teams_in_result = get_all_teams_in_result(partial_results)
    for division in get_all_divisions(rows):
        for h in get_all_teams(rows, division):
            for o in get_all_teams(rows, division):
                for g in get_grounds(rows, h):
                    for d in all_dates:
                        try:
                            team_states[f"{h}_{o}_{d}"].append(matches[g, h, o, d])
                        except KeyError:
                            team_states[f"{h}_{o}_{d}"] = []
                            team_states[f"{h}_{o}_{d}"].append(matches[g, h, o, d])

        for home_team in get_all_teams(rows, division):
            # if there is partial result 
            if home_team in teams_in_result:
              continue
            for away_team in get_all_teams(rows, division):
              # if there is partial result 
              if away_team in teams_in_result:
                continue
              if home_team == away_team:
                  continue
              for date_index in range(len(all_dates) - consecutives):
                  matches_in_consecutive_window = []
                  for i in range(consecutives + 1):
                    matches_in_consecutive_window += team_states[
                        f"{home_team}_{away_team}_{all_dates[date_index + i]}"
                    ]
                    matches_in_consecutive_window += team_states[
                        f"{away_team}_{home_team}_{all_dates[date_index + i]}"
                    ]
                  home_oppostions = []
                  for a_home_oppostion_match in matches_in_consecutive_window:
                      home_oppostions.append(a_home_oppostion_match)
                  # model.AddExactlyOne(home_oppostions)
                  model.AddAtMostOne(home_oppostions)
                  # model.Minimize(sum(home_oppostions))


def consecutive_home_or_aways(model, rows, matches, partial_results):
    home_states = {}
    away_states = {}
    default_consecutives = 3
    teams_in_result = get_all_teams_in_result(partial_results)
    for division in get_all_divisions(rows):
        for h in get_all_teams(rows, division):
            for o in get_all_teams(rows, division):
                for g in get_grounds(rows, h):
                    for d in get_all_dates(rows):
                        try:
                            home_states[f"{h}_{d}"].append(matches[g, h, o, d])
                        except KeyError:
                            home_states[f"{h}_{d}"] = []
                            home_states[f"{h}_{d}"].append(matches[g, h, o, d])

                        try:
                            away_states[f"{o}_{d}"].append(matches[g, h, o, d])
                        except KeyError:
                            away_states[f"{o}_{d}"] = []
                            away_states[f"{o}_{d}"].append(matches[g, h, o, d])

    all_dates = get_all_dates(rows)
    for the_matches in [home_states, away_states]:
        for division in get_all_divisions(rows):
            for team in get_all_teams(rows, division):
                # something already in result won't cut it
                if team in teams_in_result:
                    continue
                try:
                    consecutives = int(get_row_for_team(rows, team)["Max Consecutive"])
                except:
                    consecutives = default_consecutives

                for date_index in range(len(all_dates) - consecutives):
                    matches_in_consecutive_window = []
                    for i in range(consecutives + 1):
                        try:
                            for a_match in the_matches[
                                f"{team}_{all_dates[date_index + i]}"
                            ]:
                                matches_in_consecutive_window.append(a_match)
                        except KeyError:
                            pass

                    # model.Minimize(sum(matches_in_consecutive_window))
                    model.AddBoolOr(matches_in_consecutive_window)

                    negated_match = []
                    for a_negated_match in matches_in_consecutive_window:
                        negated_match.append(a_negated_match.Not())
                    model.AddBoolOr(negated_match)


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
    constraints = {}
    for division in get_all_divisions(rows):
        for h in get_all_teams(rows, division):
            for o in get_all_teams(rows, division):
                for g in get_grounds(rows, h):
                    for d in get_all_dates(rows):
                        try:
                            constraints[f"{h}_{d}"].append(matches[g, h, o, d])
                        except KeyError:
                            constraints[f"{h}_{d}"] = []
                            constraints[f"{h}_{d}"].append(matches[g, h, o, d])

                        try:
                            constraints[f"{o}_{d}"].append(matches[g, h, o, d])
                        except KeyError:
                            constraints[f"{o}_{d}"] = []
                            constraints[f"{o}_{d}"].append(matches[g, h, o, d])

    for constraint in constraints.values():
        model.AddAtMostOne(constraint)


def ground_constraint(model, rows, matches):
    logging.debug("setting ground constraint")
    constraints = {}
    for division in get_all_divisions(rows):
        for h in get_all_teams(rows, division):
            for o in get_all_teams(rows, division):
                for g in get_grounds(rows, h):
                    for d in get_all_dates(rows):
                        try:
                            constraints[f"{g}_{d}"].append(matches[g, h, o, d])
                        except KeyError:
                            constraints[f"{g}_{d}"] = []
                            constraints[f"{g}_{d}"].append(matches[g, h, o, d])

    for constraint in constraints.values():
        model.AddAtMostOne(constraint)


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
    logging.debug ("Invalid constraints")

    for division in get_all_divisions(rows):
        for h in get_all_teams(rows, division):
            home_row = get_row_for_team(rows, h)
            for o in get_all_teams(rows, division):
                away_row = get_row_for_team(rows, o)
                for g in get_grounds(rows, h):
                    for d in get_all_dates(rows):
                        if h == o:
                            models.AddBoolOr(matches[g, h, o, d].Not())
                        elif home_row[d] in ["No Play", "Off Request", "No Home"]:
                            # if  home_row[d] in ["No Home"] and g == "Saffron Walden County High School" and h=="Saffron Walden CC - 4th XI":
                            #   print (matches[g,h,o,d])
                            models.AddBoolOr(matches[g, h, o, d].Not())
                        elif away_row[d] in ["No Play", "Off Request"]:
                            models.AddBoolOr(matches[g, h, o, d].Not())


def home_opposition_constraint(model, rows, matches):
    logging.debug("setting constraints home-opposition constraint")
    constraints = {}
    # all teams play exactly one match against all oppositions
    # regardless of ground or days
    for division in get_all_divisions(rows):
        # print (division)
        for h in get_all_teams(rows, division):
            # print (h)
            for o in get_all_teams(rows, division):
                # print (o)
                for g in get_grounds(rows, h):
                    # print (g)
                    if h == o:
                        continue
                    for d in get_all_dates(rows):
                        # print (d)
                        try:
                            constraints[f"{h}_{o}"].append(matches[g, h, o, d])
                        except KeyError:
                            constraints[f"{h}_{o}"] = []
                            constraints[f"{h}_{o}"].append(matches[g, h, o, d])

    for constraint in constraints.values():
        # print (constraint)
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

        # Per-division: total match slots across all dates must cover all matches needed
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


def process(rows, result_file, partial_results=[], skip_constraints=None, first_cut=None, second_cut=None, capture_log=False):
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
            applied = [c for c in ["home_opposition","ground","teams_on_a_day","must","must_home","invalid","distribution","gap","consecutive"] if c not in skip]
            if skip:
                print(f"Skipped:  {', '.join(sorted(skip))}")
            print(f"Applied:  {', '.join(applied)}")
            feasibility_analysis(rows, first_cut=first_cut, second_cut=second_cut)

        model = cp_model.CpModel()
        matches = make_variables(model, rows)

        if "home_opposition" not in skip:
            home_opposition_constraint(model, rows, matches)
        if "ground" not in skip:
            ground_constraint(model, rows, matches)
        if "teams_on_a_day" not in skip:
            teams_on_a_day_constraint(model, rows, matches)
        if "must" not in skip:
            must_constraint(model, matches, partial_results)
        if "must_home" not in skip:
            must_home_match_constraint(model, rows, matches)
        if "invalid" not in skip:
            invlalid_constraints(model, rows, matches)
        if "distribution" not in skip:
            home_oppostion_match_date_distribution(model, rows, matches, partial_results, first_cut=first_cut, second_cut=second_cut)
        if "gap" not in skip:
            home_opposition_match_date_gap(model, rows, matches, partial_results)
        if "consecutive" not in skip:
            consecutive_home_or_aways(model, rows, matches, partial_results)

        solver = cp_model.CpSolver()
        solver.parameters.stop_after_first_solution = True
        solver.parameters.log_search_progress = not capture_log
        solver.parameters.num_search_workers = 8
        solution_limit = 1
        # In capture_log (diagnostic) mode, skip writing results — we only need the count
        solution_printer = SolutionPrinter(
            rows, None if capture_log else result_file,
            matches, all_grounds, all_teams, all_days, solution_limit
        )
        status = solver.Solve(model, solution_printer)

        STATUS_NAMES = {cp_model.FEASIBLE: "FEASIBLE", cp_model.OPTIMAL: "OPTIMAL",
                        cp_model.INFEASIBLE: "INFEASIBLE", cp_model.UNKNOWN: "UNKNOWN"}
        if capture_log:
            print(f"Status:    {STATUS_NAMES.get(status, str(status))}")
            print(f"Wall time: {solver.WallTime():.3f}s")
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


def main_rows(all_rows, result_file, partial_results=None, divisions=None, skip_constraints=None, first_cut=None, second_cut=None):
    """Like main() but accepts pre-loaded rows instead of a file path."""
    if divisions is not None:
        all_rows = [row for row in all_rows if row["Division"] in divisions]
    if process(all_rows, result_file, partial_results or [], skip_constraints=skip_constraints, first_cut=first_cut, second_cut=second_cut) == 0:
        print("No solution..")
    else:
        results = read_excel(result_file)
        add_result_meta(all_rows, results, result_file)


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
    logging.basicConfig(stream=sys.stdout, level=logging.DEBUG)
    data_file = "data/2026/workspace/data.xlsx"
    result_file = "data/2026/results/results.xlsx"
    partial_file = "data/2026/results/partial_full.xlsx"
    # partial_file = None

    # main(data_file, result_file, partial_file=None, run_one_after_another=False)
    # main(data_file, "2024/result-using-keith-partial.xlsx", partial_file, False)
    # main(data_file, "2024/result-no-partial.xlsx", None, False)
    # main(data_file, "2024/result-partial.xlsx", partial_file, False)
    main(data_file, result_file, partial_file=partial_file, run_one_after_another=False)
    # main(data_file, result_file, partial_file=None, run_one_after_another=False)
    # main("2024/data-adjusted-with-keith.xlsx", "2024/result-partial.xlsx")
    # , partial_file, run_one_after_another=True)
