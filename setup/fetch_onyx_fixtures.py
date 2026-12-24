"""
Fetch published Onyx League 1/2/3 fixtures and save as
data/{year}/results/partial.xlsx  (sheet: Fixtures).

Modes (tried in order):
  1. Playwright scrape from Play Cricket division pages (official fixtures)
  2. --from-results: extract Onyx fixtures from existing results.xlsx

Usage:
    python3 setup/fetch_onyx_fixtures.py [year]              # Playwright (default)
    python3 setup/fetch_onyx_fixtures.py [year] --from-results  # use existing results.xlsx

Requires: pyyaml, openpyxl (always); playwright (mode 1 only)
"""
import os
import sys
import yaml
import asyncio
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from excel import write_excel, read_excel

YEAR = int(next((a for a in sys.argv[1:] if a.isdigit()), "2027"))
FROM_RESULTS = "--from-results" in sys.argv

ONYX_DIVS = {"onyx league 1", "onyx league 2", "onyx league 3"}

DIVISION_URLS = {
    "Onyx League 1": "https://cambhuntpremierleague.play-cricket.com/website/division/144480",
    "Onyx League 2": "https://cambhuntpremierleague.play-cricket.com/website/division/144482",
    "Onyx League 3": "https://cambhuntpremierleague.play-cricket.com/website/division/144483",
}


# ---------------------------------------------------------------------------
# Mode 1: Playwright scrape from Play Cricket
# ---------------------------------------------------------------------------

async def _scrape_division_fixtures(browser_ctx, div_name: str, div_url: str, team_lookup: dict) -> list[dict]:
    """Open a division page, click Fixtures tab, scrape the fixture rows."""
    from playwright.async_api import TimeoutError as PWTimeout

    page = await browser_ctx.new_page()
    rows = []
    try:
        await page.goto(div_url, wait_until="load", timeout=30000)
        await page.wait_for_timeout(3000)

        # Try to click a "Fixtures" tab/link if present
        try:
            fixture_link = page.locator("a", has_text=re.compile(r"^Fixtures?$", re.I)).first
            if await fixture_link.count():
                await fixture_link.click()
                await page.wait_for_timeout(2000)
        except Exception:
            pass

        # Look for fixture tables: rows with date, home team, away team
        # Play Cricket fixture rows typically have class "match-row" or are in a table
        fixture_rows = await page.eval_on_selector_all(
            "table tr",
            """rows => rows.map(r => {
                let cells = Array.from(r.querySelectorAll('td, th')).map(c => c.innerText.trim());
                return cells;
            }).filter(c => c.length >= 4)"""
        )

        div_id = div_url.rstrip("/").split("/")[-1]

        for cells in fixture_rows:
            # Skip header rows
            if not cells or any(h in cells[0].lower() for h in ["date", "round", "week", "#"]):
                continue

            # Try to parse: date, home, away (or home vs away in one cell)
            date_str = ""
            home_name = ""
            away_name = ""

            # Pattern: Date | Home | v | Away  or  Date | Home vs Away | Ground
            for i, cell in enumerate(cells):
                # Find date cell
                if re.match(r"\d{1,2}[/-]\d{1,2}[/-]\d{2,4}", cell):
                    date_str = cell
                    continue
                if " v " in cell or " vs " in cell:
                    parts = re.split(r"\s+v(?:s)?\s+", cell, maxsplit=1, flags=re.I)
                    if len(parts) == 2:
                        home_name, away_name = parts[0].strip(), parts[1].strip()

            if not date_str or not home_name or not away_name:
                continue

            # Normalise date to YYYY/MM/DD
            m = re.match(r"(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})", date_str)
            if m:
                d, mo, yr = m.group(1), m.group(2), m.group(3)
                if len(yr) == 2:
                    yr = "20" + yr
                date = f"{yr}/{int(mo):02d}/{int(d):02d}"
            else:
                date = date_str

            # Map team names to our lookup
            home_info = _match_team(home_name, team_lookup, div_name)
            away_info = _match_team(away_name, team_lookup, div_name)

            rows.append({
                "Division": div_name,
                "Division ID": div_id,
                "Home": home_info.get("name", home_name),
                "Home Team ID": home_info.get("team_id", ""),
                "Away": away_info.get("name", away_name),
                "Away Team ID": away_info.get("team_id", ""),
                "Ground": home_info.get("ground", ""),
                "Ground ID": home_info.get("ground_id", ""),
                "Date": date,
                "Time": "13:00",
            })

    except PWTimeout:
        print(f"  Timeout loading {div_url}")
    except Exception as e:
        print(f"  Error scraping {div_name}: {e}")
    finally:
        await page.close()
    return rows


def _match_team(pc_name: str, lookup: dict, div_name: str) -> dict:
    """Find our internal team record by matching Play Cricket name."""
    pc_lower = pc_name.lower().strip()
    # Try exact match on club name part
    for tid, info in lookup.items():
        if info["division"].lower() == div_name.lower():
            # Try matching on club name within our full "Club - XI" name
            club_part = info["name"].split(" - ")[0].lower()
            if club_part in pc_lower or pc_lower in club_part:
                return {**info, "team_id": tid}
    # Fallback: global search
    for tid, info in lookup.items():
        club_part = info["name"].split(" - ")[0].lower()
        if club_part in pc_lower or pc_lower in club_part:
            return {**info, "team_id": tid}
    return {}


async def scrape_from_play_cricket(team_lookup: dict) -> list[dict]:
    from playwright.async_api import async_playwright
    UA = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
    all_rows = []
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=["--no-sandbox"])
        ctx = await browser.new_context(user_agent=UA)

        for div_name, div_url in DIVISION_URLS.items():
            print(f"  Scraping {div_name}...")
            rows = await _scrape_division_fixtures(ctx, div_name, div_url, team_lookup)
            print(f"    {len(rows)} fixtures found")
            all_rows.extend(rows)

        await browser.close()
    return all_rows


# ---------------------------------------------------------------------------
# Mode 2: extract from existing results.xlsx
# ---------------------------------------------------------------------------

def extract_from_results(year: int) -> list[dict]:
    """Extract Onyx fixtures from the existing computed results.xlsx."""
    results_path = os.path.join(ROOT, "data", str(year), "results", "results.xlsx")
    if not os.path.exists(results_path):
        raise FileNotFoundError(f"No results.xlsx found at {results_path}. Run the solver first.")
    rows = read_excel(results_path, "Fixtures")
    onyx = [r for r in rows if r.get("Division", "").lower().startswith("onyx")]
    return onyx


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def build_team_lookup(year: int) -> dict:
    teams_path = os.path.join(ROOT, "data", str(year), "workspace", "teams.yaml")
    with open(teams_path) as f:
        rows = yaml.safe_load(f)
    lookup = {}
    for r in rows:
        team_url = r.get("team_url", "")
        if team_url:
            tid = team_url.rstrip("/").split("/")[-1]
            ground_url = r.get("ground_url", "")
            ground_id = ground_url.rstrip("/").split("/")[-1] if ground_url else ""
            full_name = f"{r['club']} - {r['team']}"
            lookup[tid] = {
                "name": full_name,
                "ground": r.get("ground", ""),
                "ground_id": ground_id,
                "division": r.get("division", ""),
                "div_url": r.get("div_url", ""),
            }
    return lookup


def save_partial(rows: list[dict], year: int):
    out_path = os.path.join(ROOT, "data", str(year), "results", "partial.xlsx")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    write_excel(rows, out_path, ws="Fixtures")
    print(f"\nSaved {len(rows)} fixtures to {out_path}")
    from collections import Counter
    counts = Counter(r["Division"] for r in rows)
    for div, n in sorted(counts.items()):
        print(f"  {div}: {n} fixtures")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    team_lookup = build_team_lookup(YEAR)
    print(f"Loaded {len(team_lookup)} teams from teams.yaml")

    if FROM_RESULTS:
        print(f"\nMode: extracting Onyx fixtures from existing results.xlsx...")
        rows = extract_from_results(YEAR)
        if not rows:
            print("No Onyx fixtures found in results.xlsx. Run the solver for Onyx leagues first.")
            sys.exit(1)
        save_partial(rows, YEAR)
        return

    print(f"\nMode: scraping Onyx fixtures from Play Cricket...")
    rows = asyncio.run(scrape_from_play_cricket(team_lookup))

    if not rows:
        print("No fixtures scraped from Play Cricket.")
        print("Tip: re-run with --from-results to use the existing computed fixtures instead.")
        sys.exit(1)

    save_partial(rows, YEAR)


if __name__ == "__main__":
    main()
