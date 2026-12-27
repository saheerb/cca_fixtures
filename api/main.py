import asyncio
import json
import os
import sys
import shutil
import re
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import yaml
from fastapi import FastAPI, HTTPException, UploadFile, File, Form
from fastapi.staticfiles import StaticFiles
from fastapi.responses import StreamingResponse, FileResponse
from pydantic import BaseModel

# Add project root to path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# Load .env from project root (must be before importing db)
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(ROOT, ".env"))
except ImportError:
    pass

from excel import write_excel, read_excel
import db as _db

app = FastAPI(title="CCA Scheduler")
app.mount("/static", StaticFiles(directory=os.path.join(ROOT, "web")), name="static")

@app.on_event("startup")
async def _startup():
    db_url = os.environ.get("DATABASE_URL")
    if db_url:
        conn = _db._get_conn()
        print(f"[startup] DATABASE_URL set — DB {'connected' if conn else 'FAILED to connect'}")
    else:
        print(f"[startup] DATABASE_URL not set — using local files only")

DATA_DIR = os.path.join(ROOT, "data")

# In-memory solver state per year
solver_state: dict = {}

# In-memory fetch state per year
fetch_state: dict = {}

# In-memory diagnostic state per year
diag_state: dict = {}

CONSTRAINT_NAMES = [
    "distribution",
    "invalid", "must_home", "ground",
    "teams_on_a_day", "must", "home_opposition",
    "round_robin_split", "min_gap", "consecutive",
]

# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class SeasonCreate(BaseModel):
    year: int
    start_date: str   # YYYY/MM/DD
    end_date: str     # YYYY/MM/DD
    first_cut: str    # YYYY/MM/DD
    second_cut: str   # YYYY/MM/DD
    play_cricket_url: str = "https://cambhuntpremierleague.play-cricket.com/"


class TeamConstraintUpdate(BaseModel):
    teams: list


class SolveRequest(BaseModel):
    division: str = ""
    skip_constraints: list = []
    run_until_optimal: bool = True
    time_limit: int = 1800
    consec_buffer: int = 6
    min_gap: int = 3
    weight_consecutive: int = 10


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def season_dir(year):   return os.path.join(DATA_DIR, str(year))
def workspace_dir(year): return os.path.join(season_dir(year), "workspace")
def results_dir(year):  return os.path.join(season_dir(year), "results")
def season_file(year):  return os.path.join(season_dir(year), "season.yaml")
def teams_file(year):   return os.path.join(workspace_dir(year), "teams.yaml")
def grounds_file(year):   return os.path.join(workspace_dir(year), "grounds.json")
def snapshots_dir(year):  return os.path.join(workspace_dir(year), "snapshots")
def diag_file(year, mode="skip"): return os.path.join(workspace_dir(year), f"diagnostic_{mode}.json")
def data_xlsx(year):      return os.path.join(workspace_dir(year), "data.xlsx")
def results_xlsx(year):   return os.path.join(results_dir(year), "results.xlsx")
def results_csv(year):    return os.path.join(results_dir(year), "results.csv")


def _read_yaml(path):
    with open(path) as f:
        return yaml.safe_load(f)

def _write_yaml(data, path):
    with open(path, "w") as f:
        yaml.dump(data, f, allow_unicode=True, sort_keys=False)


def load_teams(year: int) -> list:
    """Load teams — DB first, file fallback."""
    db_teams = _db.get_teams(year)
    if db_teams is not None:
        return db_teams
    tf = teams_file(year)
    if not os.path.exists(tf):
        old = tf.replace(".yaml", ".json")
        if os.path.exists(old):
            data = json.load(open(old))
            _write_yaml(data, tf)
            _db.upsert_teams(year, data)
            return data
        raise HTTPException(400, "No teams data — fetch Play Cricket or load from xlsx first")
    data = _read_yaml(tf)
    _db.upsert_teams(year, data)  # seed DB from file on first access
    return data


def save_teams(year: int, teams: list):
    os.makedirs(workspace_dir(year), exist_ok=True)
    _write_yaml(teams, teams_file(year))
    _db.upsert_teams(year, teams)


def teams_to_rows(teams: list) -> list:
    """Convert teams.json format to the flat row dicts fixture.py expects."""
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


def read_season(year: int) -> dict:
    """Read season — DB first, file fallback."""
    db_season = _db.get_season(year)
    if db_season is not None:
        return db_season
    p = season_file(year)
    if not os.path.exists(p):
        old = p.replace(".yaml", ".json")
        if os.path.exists(old):
            data = json.load(open(old))
            _write_yaml(data, p)
            _db.upsert_season(year, data)
            return data
        raise HTTPException(404, f"Season {year} not found")
    data = _read_yaml(p)
    _db.upsert_season(year, data)  # seed DB from file on first access
    return data


def write_season(year: int, data: dict):
    os.makedirs(season_dir(year), exist_ok=True)
    _write_yaml(data, season_file(year))
    _db.upsert_season(year, data)


def get_season_dates(start_date: str, end_date: str) -> list[str]:
    """Generate weekly Saturday dates between start_date and end_date (YYYY/MM/DD)."""
    dates = []
    start = datetime.strptime(start_date, "%Y/%m/%d")
    end = datetime.strptime(end_date, "%Y/%m/%d")
    d = start
    while d.weekday() != 5:  # 5 = Saturday
        d += timedelta(days=1)
    while d <= end:
        dates.append(d.strftime("%Y/%m/%d"))
        d += timedelta(weeks=1)
    return dates


def find_nearest_saturday(year: int, month: int, day: int, available_dates: list[str]) -> Optional[str]:
    try:
        target = datetime(year, month, day)
    except ValueError:
        return None
    best, best_diff = None, float("inf")
    for d in available_dates:
        diff = abs((datetime.strptime(d, "%Y/%m/%d") - target).days)
        if diff < best_diff:
            best_diff, best = diff, d
    return best if best_diff <= 7 else None


MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
    "january": 1, "february": 2, "march": 3, "april": 4,
    "june": 6, "july": 7, "august": 8, "september": 9,
    "october": 10, "november": 11, "december": 12,
}


def parse_date_constraints(text: str, year: int, available_dates: list[str]) -> dict:
    """Best-effort parse of natural language date constraints from Keith's doc."""
    if not text or not text.strip():
        return {}
    constraints = {}
    text_l = text.lower()

    # "no game DDth? Month" / "no match DDth? Month"
    for m in re.finditer(r"no\s+(?:game|match|play)\s+(\d{1,2})(?:st|nd|rd|th)?\s+(\w+)", text_l):
        day, mon_str = int(m.group(1)), m.group(2)
        if mon_str in MONTHS:
            d = find_nearest_saturday(year, MONTHS[mon_str], day, available_dates)
            if d:
                constraints[d] = "No Play"

    # "not home DD/M/YY" or "not home DD/MM/YYYY"
    for m in re.finditer(r"not\s+home\s+(\d{1,2})[/\-](\d{1,2})[/\-](\d{2,4})", text_l):
        day, mon, yr = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if yr < 100:
            yr += 2000
        d = find_nearest_saturday(yr, mon, day, available_dates)
        if d:
            constraints[d] = "No Home"

    # "not home DDth? Month"
    for m in re.finditer(r"not\s+home\s+(\d{1,2})(?:st|nd|rd|th)?\s+(\w+)", text_l):
        day, mon_str = int(m.group(1)), m.group(2)
        if mon_str in MONTHS:
            d = find_nearest_saturday(year, MONTHS[mon_str], day, available_dates)
            if d:
                constraints[d] = "No Home"

    # "home.*unavailable before Month" / "unavailable before Month"
    for m in re.finditer(r"unavailable\s+before\s+(\w+)", text_l):
        mon_str = m.group(1)
        if mon_str in MONTHS:
            cutoff = MONTHS[mon_str]
            for d in available_dates:
                if int(d.split("/")[1]) < cutoff:
                    constraints.setdefault(d, "No Home")

    # "unavailable after Month"
    for m in re.finditer(r"unavailable\s+after\s+(\w+)", text_l):
        mon_str = m.group(1)
        if mon_str in MONTHS:
            cutoff = MONTHS[mon_str]
            for d in available_dates:
                if int(d.split("/")[1]) > cutoff:
                    constraints.setdefault(d, "No Home")

    # "home ground unavailable DDth? Month YYYY"
    for m in re.finditer(r"home.*?unavailable\s+(\d{1,2})(?:st|nd|rd|th)?\s+(\w+)", text_l):
        day, mon_str = int(m.group(1)), m.group(2)
        if mon_str in MONTHS:
            d = find_nearest_saturday(year, MONTHS[mon_str], day, available_dates)
            if d:
                constraints[d] = "No Home"

    # "away DDth? Month" (team is away → record as Off Request for home)
    for m in re.finditer(r"\baway\s+(\d{1,2})(?:st|nd|rd|th)?\s+(\w+)", text_l):
        day, mon_str = int(m.group(1)), m.group(2)
        if mon_str in MONTHS:
            d = find_nearest_saturday(year, MONTHS[mon_str], day, available_dates)
            if d:
                constraints.setdefault(d, "No Home")

    return constraints



def match_club(doc_name: str, pc_clubs: list[str]) -> Optional[str]:
    """Fuzzy match doc club name to a Play Cricket club name."""
    doc_lower = doc_name.lower().strip()
    # exact substring match
    for club in pc_clubs:
        if doc_lower in club.lower():
            return club
    # word overlap
    doc_words = set(re.split(r"\W+", doc_lower)) - {"cc", "the", "and", "&", ""}
    best, best_score = None, 0
    for club in pc_clubs:
        club_words = set(re.split(r"\W+", club.lower())) - {"cc", "the", "and", "&", ""}
        score = len(doc_words & club_words)
        if score > best_score:
            best_score, best = score, club
    return best if best_score >= 1 else None


# ---------------------------------------------------------------------------
# Season endpoints
# ---------------------------------------------------------------------------

@app.get("/")
async def index():
    client_id, _ = _get_auth_config()
    html_path = os.path.join(ROOT, "web", "index.html")
    with open(html_path) as f:
        html = f.read()
    html = html.replace("__GOOGLE_CLIENT_ID__", client_id)
    from fastapi.responses import HTMLResponse
    return HTMLResponse(html)


# ---------------------------------------------------------------------------
# Auth — Google Sign-In token verification
# ---------------------------------------------------------------------------

def _get_auth_config():
    """Scan all seasons and return (google_client_id, email→role dict).
    Reads from DB first (so UI role changes take effect immediately), falls back to file."""
    client_id = None
    email_role: dict = {}

    # Collect year dirs to know which seasons exist
    try:
        year_dirs = sorted(
            [e for e in os.scandir(DATA_DIR) if e.is_dir()],
            key=lambda e: e.name, reverse=True
        )
    except OSError:
        year_dirs = []

    # Try DB first for each year, fall back to file
    for entry in year_dirs:
        try:
            year = int(entry.name)
        except ValueError:
            continue
        s = _db.get_season(year)
        if s is None:
            # DB unavailable or no DB row — read from file
            sf = os.path.join(entry.path, "season.yaml")
            if not os.path.exists(sf):
                continue
            with open(sf) as f:
                s = yaml.safe_load(f) or {}
        if not client_id and s.get("google_client_id"):
            client_id = s["google_client_id"]
        for role, emails in (s.get("roles") or {}).items():
            for e in (emails or []):
                email_role.setdefault(e.lower(), role)
        # legacy fallback
        for e in (s.get("admin_access") or []):
            email_role.setdefault(e.lower(), "admin")
        for e in (s.get("team_access") or []):
            email_role.setdefault(e.lower(), "constraint_editor")

    # If DB gave nothing, fall back to full file scan (covers non-integer-named dirs)
    if not email_role:
        for entry in sorted(os.scandir(DATA_DIR), key=lambda e: e.name, reverse=True):
            if not entry.is_dir(): continue
            sf = os.path.join(entry.path, "season.yaml")
            if not os.path.exists(sf): continue
            with open(sf) as f:
                s = yaml.safe_load(f) or {}
            if not client_id and s.get("google_client_id"):
                client_id = s["google_client_id"]
            for role, emails in (s.get("roles") or {}).items():
                for e in (emails or []):
                    email_role.setdefault(e.lower(), role)

    return client_id, email_role


@app.post("/api/auth/google")
async def auth_google(body: dict):
    """Verify a Google ID token and return role."""
    import httpx
    token = body.get("credential", "")
    async with httpx.AsyncClient() as client:
        r = await client.get(f"https://oauth2.googleapis.com/tokeninfo?id_token={token}")
    if r.status_code != 200:
        raise HTTPException(401, "Invalid Google token")
    info = r.json()
    email = info.get("email", "").lower()
    _, email_role = _get_auth_config()
    if email not in email_role:
        raise HTTPException(403, "Access denied")
    return {"email": email, "name": info.get("name", email), "picture": info.get("picture", ""), "role": email_role[email]}


@app.get("/api/seasons")
async def list_seasons():
    db_seasons = _db.list_seasons()
    if db_seasons is not None:
        return db_seasons
    seasons = []
    if not os.path.exists(DATA_DIR):
        return []
    for entry in sorted(os.listdir(DATA_DIR), reverse=True):
        sf = os.path.join(DATA_DIR, entry, "season.yaml")
        if not os.path.exists(sf):
            sf = os.path.join(DATA_DIR, entry, "season.json")
        if os.path.exists(sf):
            seasons.append(_read_yaml(sf) if sf.endswith(".yaml") else json.load(open(sf)))
    return seasons


@app.post("/api/seasons", status_code=201)
async def create_season(body: SeasonCreate):
    year = body.year
    if os.path.exists(season_file(year)):
        raise HTTPException(400, f"Season {year} already exists")
    os.makedirs(workspace_dir(year), exist_ok=True)
    os.makedirs(results_dir(year), exist_ok=True)
    data = body.dict()
    data["status"] = "setup"
    write_season(year, data)
    return data


@app.get("/api/seasons/{year}")
async def get_season(year: int):
    return read_season(year)


@app.get("/api/seasons/{year}/roles")
async def get_roles(year: int):
    season = read_season(year)
    return season.get("roles", {"admin": [], "constraint_editor": [], "reader": []})


@app.put("/api/seasons/{year}/roles")
async def put_roles(year: int, body: dict):
    season = read_season(year)
    roles = body.get("roles", {})
    # Normalise — lowercase emails, remove blanks
    for role in roles:
        roles[role] = [e.strip().lower() for e in (roles[role] or []) if e.strip()]
    season["roles"] = roles
    write_season(year, season)
    return roles


@app.get("/api/seasons/{year}/locked_divisions")
async def get_locked_divisions(year: int):
    season = read_season(year)
    return season.get("locked_divisions") or []


@app.put("/api/seasons/{year}/locked_divisions")
async def put_locked_divisions(year: int, body: dict):
    season = read_season(year)
    season["locked_divisions"] = [d for d in (body.get("locked_divisions") or []) if d]
    write_season(year, season)
    return season["locked_divisions"]


@app.delete("/api/seasons/{year}", status_code=204)
async def delete_season(year: int):
    d = season_dir(year)
    if not os.path.exists(d):
        raise HTTPException(404, f"Season {year} not found")
    shutil.rmtree(d)


# ---------------------------------------------------------------------------
# Play Cricket fetch
# ---------------------------------------------------------------------------

def _fetch_club_teams(session, club_base_url: str) -> list[dict]:
    """
    Use requests (with Playwright cookies) to scrape a club subdomain's /Teams page.
    Returns list of {team_name, team_url, ground_name, ground_url}.
    Only returns Saturday men's/mixed XI teams (skips midweek, women, juniors, Sunday).
    """
    try:
        import requests as _requests
        from bs4 import BeautifulSoup as _BS
    except ImportError:
        return []

    SKIP = re.compile(
        r"\b(MIDWEEK|WOMEN|WOMENS|SUNDAY|UNDER\s*\d|GIRLS|JUNIOR|YOUTH)\b", re.I
    )
    XI_NORM = {"1": "st", "2": "nd", "3": "rd"}

    try:
        r = session.get(club_base_url + "/Teams", timeout=10)
        soup = _BS(r.text, "html.parser")
    except Exception:
        return []

    entries = []
    seen = set()
    for card in soup.find_all("div", class_="col-md-4"):
        link = card.find("a", href=re.compile(r"/Teams/\d+"))
        if not link:
            continue
        href = link["href"]
        if href in seen:
            continue
        seen.add(href)
        card_text = card.get_text(" ", strip=True)
        if SKIP.search(card_text):
            continue
        xi_m = re.search(r"(\d+)(?:ST|ND|RD|TH)\s+X[I1]", card_text, re.I)
        if not xi_m:
            continue
        n = xi_m.group(1)
        team_name = f"{n}{XI_NORM.get(n, 'th')} XI"
        entries.append({
            "team_name": team_name,
            "team_url": club_base_url + href,
            "ground_name": "",
            "ground_url": "",
        })

    # Get ground URL from each team's own page
    for entry in entries:
        try:
            r2 = session.get(entry["team_url"], timeout=10)
            soup2 = _BS(r2.text, "html.parser")
            g = soup2.find("a", href=re.compile(r"/grounds/"))
            if g:
                gh = g["href"]
                entry["ground_url"] = (club_base_url + gh) if gh.startswith("/") else gh
                entry["ground_name"] = g.get_text(strip=True)
        except Exception:
            pass

    return entries


async def _scrape_play_cricket(base_url: str, log_cb=None) -> tuple[list[dict], dict]:
    """
    Phase 1a (async Playwright): main page → club_map + div_map.
    Phase 1b (async Playwright, parallel): all divisions via asyncio.gather + semaphore(5).
    Phase 2 (requests + asyncio.to_thread, parallel): team pages via asyncio.gather + semaphore(20).
    """
    from playwright.async_api import async_playwright
    import requests as _requests
    from bs4 import BeautifulSoup as _BS

    def _log(msg):
        if log_cb:
            log_cb(msg)

    if not base_url.endswith("/"):
        base_url += "/"

    UA = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        )
        context = await browser.new_context(user_agent=UA)

        async def _new_page():
            pg = await context.new_page()
            await pg.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
            )
            return pg

        async def _goto(pg, url):
            await pg.goto(url, wait_until="load", timeout=30000)
            await pg.wait_for_timeout(4000)
            await pg.wait_for_load_state("networkidle", timeout=15000)

        # --- Phase 1a: main page ---
        page = await _new_page()
        await _goto(page, base_url)
        consent = await page.query_selector("#onetrust-accept-btn-handler")
        if consent:
            await consent.click()
            await page.wait_for_timeout(500)

        club_items = await page.eval_on_selector_all(
            "[id^='league_clubs_'] li",
            "els => els.map(e => ({onclick: e.getAttribute('onclick'), text: e.innerText.trim().split('\\n')[0].trim()}))"
        )
        club_map: dict[str, str] = {}
        for item in club_items:
            m = re.search(r"window\.location\.href='([^']+)'", item["onclick"] or "")
            if m:
                club_map[item["text"]] = m.group(1).rstrip("/")

        div_links_raw = await page.eval_on_selector_all(
            "a[href*='website/division']",
            "els => els.map(e => ({href: e.getAttribute('href'), text: e.innerText.trim()}))"
        )
        div_map: dict[str, str] = {}
        for d in div_links_raw:
            text = d["text"].strip()
            href = d["href"] or ""
            if text and href and text not in div_map:
                if not href.startswith("http"):
                    href = base_url.rstrip("/") + href
                div_map[text] = href
        await page.close()

        _log(f"Phase 1a complete: found {len(div_map)} divisions, {len(club_map)} clubs")
        _log(f"Phase 1b: fetching {len(div_map)} division pages in parallel (max 5 at once)...")

        # --- Phase 1b: parallel division pages via asyncio.gather ---
        raw_teams: list[dict] = []
        divs_done = [0]
        sem_div = asyncio.Semaphore(5)

        async def _fetch_division(div_name, div_href):
            async with sem_div:
                pg = await _new_page()
                results = []
                try:
                    await _goto(pg, div_href)
                    rows = await pg.eval_on_selector_all(
                        "table tbody tr",
                        """els => els.map(e => {
                            let cells = Array.from(e.querySelectorAll('td')).map(c => c.innerText.trim());
                            let link = e.querySelector('td a[href]');
                            return {cells: cells, href: link ? link.getAttribute('href') : null};
                        })"""
                    )
                    for row in rows:
                        cells = row["cells"]
                        if len(cells) < 2 or not cells[0].isdigit():
                            continue
                        club_name = cells[1].strip()
                        if not club_name:
                            continue
                        results.append({
                            "div_name": div_name,
                            "div_url": div_href,
                            "club_name": club_name,
                            "team_url": row["href"] or "",
                        })
                except Exception as e:
                    _log(f"  Division '{div_name}': ERROR ({e})")
                finally:
                    await pg.close()
                divs_done[0] += 1
                _log(f"  [{divs_done[0]}/{len(div_map)}] {div_name}: {len(results)} teams")
                return results

        all_results = await asyncio.gather(*[_fetch_division(n, h) for n, h in div_map.items()])
        for r in all_results:
            raw_teams.extend(r)

        pw_cookies = await context.cookies()
        await browser.close()

    _log(f"Phase 1b complete: {len(raw_teams)} teams found across all divisions")
    _log(f"Phase 2: reading {len(raw_teams)} team pages in parallel (max 20 at once)...")

    # --- Phase 2: team pages via asyncio.to_thread (requests, non-blocking) ---
    session = _requests.Session()
    session.headers["User-Agent"] = UA
    for c in pw_cookies:
        session.cookies.set(c["name"], c["value"], domain=c.get("domain", ""))

    total = len(raw_teams)
    done_count = [0]
    sem_team = asyncio.Semaphore(20)

    def _fetch_team_sync(item):
        team_url = item["team_url"]
        if not team_url:
            return {**item, "team_name": "1st XI", "ground_url": "", "pc_ground": "", "pc_ground_id": "", "ground": ""}
        try:
            r = session.get(team_url, timeout=10)
            soup = _BS(r.text, "html.parser")
            h3 = soup.find("h3", string=re.compile(r"\d+(?:st|nd|rd|th)\s+X[I1]", re.I))
            if h3:
                xi_m = re.search(r"\d+(?:st|nd|rd|th)\s+X[I1]", h3.get_text(strip=True), re.I)
                team_name = re.sub(r"X1$", "XI", xi_m.group(0), flags=re.IGNORECASE) if xi_m else "1st XI"
            else:
                team_name = "1st XI"
            g = soup.find("a", href=re.compile(r"/grounds/\d+"))
            ground_url, pc_ground, pc_ground_id = "", "", ""
            if g:
                gh = g["href"]
                base_m = re.match(r"https?://[^/]+", team_url)
                ground_url = (base_m.group(0) + gh) if (base_m and gh.startswith("/")) else gh
                pc_ground = g.get_text(strip=True)
                gid_m = re.search(r"/grounds/(\d+)", ground_url)
                pc_ground_id = gid_m.group(1) if gid_m else ""
            return {**item, "team_name": team_name, "ground_url": ground_url, "pc_ground": pc_ground, "pc_ground_id": pc_ground_id, "ground": ""}
        except Exception:
            return {**item, "team_name": "1st XI", "ground_url": "", "pc_ground": "", "pc_ground_id": "", "ground": ""}

    async def _fetch_team_async(item):
        async with sem_team:
            result = await asyncio.to_thread(_fetch_team_sync, item)
            done_count[0] += 1
            d = done_count[0]
            if d % 20 == 0 or d == total:
                _log(f"  Team pages: {d}/{total}")
            return result

    teams = list(await asyncio.gather(*[_fetch_team_async(item) for item in raw_teams]))

    _log(f"Phase 2 complete: {len(teams)} teams processed")
    return teams, div_map


@app.post("/api/seasons/{year}/fetch-play-cricket")
async def fetch_play_cricket(year: int):
    read_season(year)  # validate exists
    # Allow force-restart if previous fetch is stuck (page reload loses the EventSource but
    # in-memory state stays "running"). Only block if it truly just started (logs are empty).
    cur = fetch_state.get(year, {})
    if cur.get("status") == "running" and len(cur.get("logs", [])) < 3:
        raise HTTPException(400, "Fetch already running")
    fetch_state[year] = {"logs": [], "status": "running"}
    asyncio.create_task(_run_fetch(year))
    return {"status": "started"}


async def _run_fetch(year: int):
    season = read_season(year)

    def log(msg: str):
        fetch_state[year]["logs"].append(msg)

    try:
        log(f"Starting Play Cricket fetch for {year}...")
        data, div_map = await _scrape_play_cricket(season["play_cricket_url"], log_cb=log)
    except Exception as e:
        fetch_state[year]["status"] = "failed"
        fetch_state[year]["error"] = str(e)
        return

    # Save raw PC data and div map
    with open(os.path.join(workspace_dir(year), "play_cricket.json"), "w") as f:
        json.dump(data, f, indent=2)
    with open(os.path.join(workspace_dir(year), "div_map.json"), "w") as f:
        json.dump(div_map, f, indent=2)

    # Build teams.json
    dates = get_season_dates(season["start_date"], season["end_date"])
    teams = []
    for item in data:
        teams.append({
            "division": item["div_name"],
            "div_url": item["div_url"],
            "club": item["club_name"],
            "team": item["team_name"],
            "team_url": item.get("team_url", ""),
            "ground_url": item.get("ground_url", ""),
            "pc_ground": item.get("pc_ground", ""),
            "pc_ground_id": item.get("pc_ground_id", ""),
            "ground": "",
            "alternative_grounds": "",
            "max_consecutive": "",
            "constraints": {d: "" for d in dates},
        })

    save_teams(year, teams)

    divs = len(set(t["division"] for t in teams))
    season["status"] = "teams_fetched"
    write_season(year, season)

    log(f"Done: {len(teams)} teams · {divs} divisions · {len(dates)} dates")
    fetch_state[year]["status"] = "done"
    fetch_state[year]["teams_count"] = len(teams)


@app.get("/api/seasons/{year}/fetch/stream")
async def fetch_stream(year: int):
    async def generator():
        sent = 0
        while True:
            state = fetch_state.get(year)
            if not state:
                yield "data: No fetch running for this season\n\n"
                return
            logs = state["logs"]
            while sent < len(logs):
                yield f"data: {logs[sent]}\n\n"
                sent += 1
            if state["status"] in ("done", "failed"):
                if state["status"] == "done":
                    yield f"data: __DONE__ status=done teams={state.get('teams_count','?')}\n\n"
                else:
                    yield f"data: __DONE__ status=failed error={state.get('error','?')}\n\n"
                return
            await asyncio.sleep(0.3)

    return StreamingResponse(generator(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/seasons/{year}/fetch/status")
async def fetch_status_endpoint(year: int):
    return fetch_state.get(year, {"status": "idle"})


# ---------------------------------------------------------------------------
# Document import
# ---------------------------------------------------------------------------

def _extract_docx_text(filepath: str) -> str:
    """Extract all text from a docx file (paragraphs + table cells)."""
    from docx import Document
    doc = Document(filepath)
    parts = []
    for para in doc.paragraphs:
        t = para.text.strip()
        if t:
            parts.append(t)
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            if any(cells):
                parts.append(" | ".join(cells))
    return "\n".join(parts)


def _parse_grounds_doc_with_claude(filepath: str, available_dates: list[str], year: int) -> dict:
    """
    Use Gemini Flash to extract club names, ground names, and date constraints from Keith's doc.
    Returns {club_name: {ground: str, constraints: [{date: YYYY/MM/DD, type: str}]}}
    where type is one of: No Play, No Home, Home, Off Request.
    """
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=os.environ["GOOGLE_API_KEY"])

    text = _extract_docx_text(filepath)
    dates_str = ", ".join(available_dates)

    prompt = f"""You are parsing a cricket league "Grounds & Free Dates" document to extract structured data.

The document contains information about clubs, their home grounds, and date constraints for the {year} season.

Valid season Saturdays (the only dates that matter): {dates_str}

Constraint types:
- "No Play": the team cannot play at all on this date
- "No Home": the team cannot play at home on this date (but can play away)
- "Home": the team must play at home on this date
- "Off Request": the team would prefer not to play on this date

Document text:
---
{text}
---

Extract each club's information and return a JSON array. Each element:
{{
  "club": "...",
  "ground": "...",
  "xi_grounds": {{"2": "Ground for 2nd XI", "3": "Ground for 3rd XI"}},
  "constraints": [{{"date": "YYYY/MM/DD", "type": "..."}}]
}}

Rules:
- "ground" is the default/1st XI home ground
- "xi_grounds" maps XI number (as string "2", "3", etc.) to their specific ground — only include if different from the default ground
- Example: "1st XI Fenners / 2nd XI Dullingham Sports Ground / 3rd XI Thurlow" → ground="Fenners", xi_grounds={{"2":"Dullingham Sports Ground","3":"Thurlow"}}
- Example: "Home ground: Parker's Piece" (no XI mentioned) → ground="Parker's Piece", xi_grounds={{}}
- Constraints apply to the whole club (all XIs) unless the document says otherwise
- Only include dates from the valid season Saturdays list above
- Map any mentioned date to the nearest Saturday in the list (within 7 days)
- If a date range or month is unavailable, add a constraint for every Saturday in that range/month
- Ignore mentions of weekday matches, cup games, or non-Saturday fixtures
- If a club appears multiple times, merge into one entry
- Return only the JSON array, no other text"""

    response = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=prompt,
    )
    raw = response.text.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-z]*\n?", "", raw)
        raw = re.sub(r"\n?```$", "", raw)

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"Model did not return valid JSON: {e}\nResponse:\n{raw[:500]}")

    result = {}
    for item in parsed:
        club = item.get("club", "").strip()
        if not club:
            continue
        result[club] = {
            "ground": item.get("ground", ""),
            "xi_grounds": item.get("xi_grounds", {}),
            "constraints": item.get("constraints", []),
        }
    return result, prompt


@app.post("/api/seasons/{year}/import-docs")
async def import_docs(
    year: int,
    grounds_doc: UploadFile = File(...),
):
    season = read_season(year)
    dates = get_season_dates(season["start_date"], season["end_date"])

    with tempfile.NamedTemporaryFile(delete=False, suffix=".docx") as gf:
        gf.write(await grounds_doc.read())
        grounds_path = gf.name

    try:
        grounds_data, ai_prompt = _parse_grounds_doc_with_claude(grounds_path, dates, season["year"])
    except Exception as e:
        raise HTTPException(400, f"Failed to parse grounds document: {e}")
    finally:
        os.unlink(grounds_path)

    with open(os.path.join(workspace_dir(year), "grounds_import.json"), "w") as f:
        json.dump(grounds_data, f, indent=2)

    teams = load_teams(year)

    # Apply ground name and date constraints from Claude-parsed doc
    matched, unmatched, log_lines = [], [], []
    for team in teams:
        club = match_club(team["club"], list(grounds_data.keys()))
        if not club:
            unmatched.append(team["club"])
            continue
        g = grounds_data[club]
        # Determine XI number from team name (e.g. "2nd XI" → "2")
        xi_m = re.search(r"(\d+)", team.get("team", ""))
        xi_key = xi_m.group(1) if xi_m else "1"
        # XI-specific ground overrides the default
        xi_grounds = g.get("xi_grounds", {})
        ground_for_team = xi_grounds.get(xi_key) or g.get("ground", "")
        ground_set = False
        if ground_for_team and not team["ground"]:
            team["ground"] = ground_for_team
            ground_set = True
        constraints_set = []
        for c in g.get("constraints", []):
            d, ctype = c.get("date", ""), c.get("type", "")
            if d and ctype and d in team["constraints"] and team["constraints"][d] == "":
                team["constraints"][d] = ctype
                constraints_set.append(f"{d} {ctype}")
        matched.append(club)
        parts = []
        if ground_set:
            xi_label = f" ({team.get('team', '')})" if xi_key != "1" else ""
            parts.append(f"ground{xi_label}: {ground_for_team}")
        if constraints_set:
            parts.append(f"{len(constraints_set)} constraints ({', '.join(constraints_set[:3])}{'…' if len(constraints_set) > 3 else ''})")
        log_lines.append(f"✓ {team['club']} → {club}" + (f" | {', '.join(parts)}" if parts else ""))

    if unmatched:
        log_lines.append("")
        log_lines.append(f"⚠ {len(unmatched)} clubs not matched: {', '.join(unmatched[:10])}{'…' if len(unmatched) > 10 else ''}")

    _create_snapshot(year, "before import")
    save_teams(year, teams)

    season["status"] = "docs_imported"
    write_season(year, season)

    return {
        "grounds_parsed": len(grounds_data),
        "matched": len(matched),
        "unmatched": len(unmatched),
        "log": log_lines,
        "prompt": ai_prompt,
    }


# ---------------------------------------------------------------------------
# Teams / constraint grid
# ---------------------------------------------------------------------------

@app.get("/api/seasons/{year}/teams")
async def get_teams(year: int):
    read_season(year)  # validate season exists
    return load_teams(year)


@app.get("/api/seasons/{year}/teams/constraints-analysis")
async def get_constraints_analysis(year: int, k: int = 4):
    """Return per-team constraint analysis using fixture.py's own _derive_min_consec.
    k: consecutive buffer — matches the solver's K setting. limit = max(min_consec, k)."""
    import re as _re
    from collections import defaultdict as _dd
    read_season(year)
    tf = teams_file(year)
    if not os.path.exists(tf):
        raise HTTPException(404, "No teams file found")
    teams = _read_yaml(tf)

    # Use fixture.py's own function — single source of truth
    from fixture import _derive_min_consec

    blocked_home = {"No Play", "No Home", "Off Request"}
    blocked_away = {"No Play", "Off Request"}
    date_re = _re.compile(r"\d{4}/\d{2}/\d{2}")

    all_dates = []
    for t in teams:
        dates = sorted(k for k in t.get("constraints", {}) if date_re.match(k))
        if dates:
            all_dates = dates
            break

    divisions = _dd(list)
    for t in teams:
        divisions[t["division"]].append(t)

    result = []
    for t in teams:
        constraints = t.get("constraints", {})
        div = t["division"]
        H = len(divisions[div]) - 1

        hb = {d for d, v in constraints.items() if v in blocked_home}
        home_available = {d for d in all_dates if d not in hb}
        H_avail = len(home_available)

        min_h = _derive_min_consec(all_dates, constraints, H, blocked_home)

        # Away: if fully saturated, home-available dates are also blocked for away
        if H_avail <= H:
            away_constraints = dict(constraints)
            for d in home_available:
                away_constraints[d] = "No Play"
            min_a = _derive_min_consec(all_dates, away_constraints, H, blocked_away | {"No Play"})
        else:
            min_a = _derive_min_consec(all_dates, constraints, H, blocked_away)

        # Away avail for display
        ab_effective = ({d for d, v in constraints.items() if v in blocked_away} | home_available) if H_avail <= H \
                       else {d for d, v in constraints.items() if v in blocked_away}
        A_avail = sum(1 for d in all_dates if d not in ab_effective)

        date_values = {d: constraints.get(d, "") for d in all_dates}

        result.append({
            "team": f"{t['club']} - {t['team']}",
            "division": div,
            "H_games": H,
            "H_avail": H_avail,
            "A_avail": A_avail,
            "min_H_consec": min_h,
            "min_A_consec": min_a,
            "limit_H_consec": min_h + k,
            "limit_A_consec": min_a + k,
            "dates": date_values,
        })

    return {"dates": all_dates, "teams": result}


def _create_snapshot(year: int, label: str) -> Optional[dict]:
    """Write a snapshot of current teams.yaml. Returns snapshot metadata or None if no teams file."""
    tf = teams_file(year)
    if not os.path.exists(tf):
        return None
    teams = _read_yaml(tf)
    sd = snapshots_dir(year)
    os.makedirs(sd, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:20]
    snap = {"timestamp": datetime.now().isoformat(), "label": label, "teams": teams}
    snap_path = os.path.join(sd, f"{ts}.json")
    with open(snap_path, "w") as f:
        json.dump(snap, f, indent=2)
    return {"id": Path(snap_path).stem, "timestamp": snap["timestamp"], "label": label}


@app.put("/api/seasons/{year}/teams")
async def put_teams(year: int, body: TeamConstraintUpdate):
    read_season(year)
    save_teams(year, body.teams)
    return {"saved": len(body.teams)}


@app.get("/api/seasons/{year}/snapshots")
async def list_snapshots(year: int):
    read_season(year)
    sd = snapshots_dir(year)
    if not os.path.exists(sd):
        return []
    result = []
    for p in sorted(Path(sd).glob("*.json"), reverse=True):
        try:
            with open(p) as f:
                snap = json.load(f)
            result.append({
                "id": p.stem,
                "timestamp": snap.get("timestamp"),
                "label": snap.get("label", ""),
                "team_count": len(snap.get("teams", [])),
            })
        except Exception:
            pass
    return result


@app.post("/api/seasons/{year}/snapshots")
async def create_snapshot_endpoint(year: int, body: dict):
    read_season(year)
    label = (body.get("label") or "manual").strip()[:80]
    snap = _create_snapshot(year, label)
    if not snap:
        raise HTTPException(404, "No teams data to snapshot")
    return snap


@app.get("/api/seasons/{year}/snapshots/{snap_id}")
async def get_snapshot(year: int, snap_id: str):
    read_season(year)
    if not re.match(r'^[\w_-]+$', snap_id):
        raise HTTPException(400, "Invalid snapshot id")
    snap_path = os.path.join(snapshots_dir(year), f"{snap_id}.json")
    if not os.path.exists(snap_path):
        raise HTTPException(404, "Snapshot not found")
    with open(snap_path) as f:
        return json.load(f)


@app.post("/api/seasons/{year}/snapshots/{snap_id}/restore")
async def restore_snapshot(year: int, snap_id: str):
    read_season(year)
    if not re.match(r'^[\w_-]+$', snap_id):
        raise HTTPException(400, "Invalid snapshot id")
    snap_path = os.path.join(snapshots_dir(year), f"{snap_id}.json")
    if not os.path.exists(snap_path):
        raise HTTPException(404, "Snapshot not found")
    # Snapshot current state before restoring
    _create_snapshot(year, "before restore")
    with open(snap_path) as f:
        snap = json.load(f)
    save_teams(year, snap["teams"])
    return {"restored": snap_id, "teams": len(snap["teams"])}


@app.get("/api/seasons/{year}/grounds")
async def list_grounds(year: int):
    read_season(year)
    gf = grounds_file(year)
    if os.path.exists(gf):
        with open(gf) as f:
            return json.load(f)
    # Bootstrap from pc_ground values already fetched
    try:
        teams = load_teams(year)
    except HTTPException:
        return []
    return sorted(set(t.get("pc_ground", "") for t in teams if t.get("pc_ground")))


@app.put("/api/seasons/{year}/grounds")
async def save_grounds_list(year: int, body: dict):
    read_season(year)
    grounds = sorted(set(g.strip() for g in body.get("grounds", []) if g.strip()))
    with open(grounds_file(year), "w") as f:
        json.dump(grounds, f, indent=2)
    # Apply renames to teams.json
    renames = body.get("renames", {})
    if renames:
        try:
            teams = load_teams(year)
            for team in teams:
                if team.get("ground") in renames:
                    team["ground"] = renames[team["ground"]]
            save_teams(year, teams)
        except HTTPException:
            pass
    return {"saved": len(grounds)}


@app.post("/api/seasons/{year}/import-xlsx")
async def import_xlsx(year: int):
    """Load teams.json from an existing data.xlsx (reverse of export)."""
    season = read_season(year)
    xlsx = data_xlsx(year)
    if not os.path.exists(xlsx):
        raise HTTPException(400, "data.xlsx not found in workspace")

    all_rows = read_excel(xlsx, "Grounds")
    if not all_rows:
        raise HTTPException(400, "data.xlsx has no rows in Grounds sheet")

    # Determine date columns (anything that looks like YYYY/MM/DD)
    import re as _re
    date_pat = _re.compile(r"^\d{4}/\d{2}/\d{2}$")
    sample = all_rows[0]
    date_cols = [k for k in sample.keys() if date_pat.match(str(k))]

    teams = []
    for r in all_rows:
        teams.append({
            "division": r.get("Division", ""),
            "div_url": r.get("Div URL", ""),
            "club": r.get("Club", ""),
            "team": r.get("Team", ""),
            "team_url": r.get("Team URL", ""),
            "ground_url": r.get("Ground URL", ""),
            "ground": r.get("Ground", ""),
            "alternative_grounds": r.get("Alternative Grounds", ""),
            "max_consecutive": r.get("Max Consecutive", ""),
            "pc_ground": r.get("Ground", ""),
            "pc_ground_id": "",
            "constraints": {d: r.get(d, "") for d in date_cols},
        })

    os.makedirs(workspace_dir(year), exist_ok=True)
    save_teams(year, teams)

    season["status"] = "xlsx_ready"
    write_season(year, season)
    return {"imported": len(teams), "dates": len(date_cols)}


@app.get("/api/seasons/{year}/download-xlsx")
async def download_xlsx(year: int):
    """Generate data.xlsx on the fly from teams.json and stream it as a download."""
    season = read_season(year)
    teams = load_teams(year)
    rows = teams_to_rows(teams)
    tmp = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
    tmp.close()
    write_excel(rows, tmp.name, ws="Grounds")
    return FileResponse(tmp.name, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        filename=f"data_{year}.xlsx")


# ---------------------------------------------------------------------------
# Validate
# ---------------------------------------------------------------------------

@app.post("/api/seasons/{year}/validate")
async def validate(year: int):
    season = read_season(year)
    all_rows = teams_to_rows(load_teams(year))

    # Capture validate output
    import io
    from contextlib import redirect_stdout
    sys.path.insert(0, ROOT)
    import validate as v_module

    v_module.errors = []
    v_module.warnings = []

    # Load locked partial fixtures for validate (locked_divisions from season config)
    locked_divisions = set(season.get("locked_divisions") or [])
    partial_results = []
    for _pf in [f"data/{year}/results/partial_full.xlsx", f"data/{year}/results/partial.xlsx"]:
        if os.path.exists(_pf):
            _rows = read_excel(_pf, "Fixtures")
            partial_results = [r for r in _rows if r.get("Division","") in locked_divisions] if locked_divisions else _rows
            break

    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            v_module.run_rows(all_rows, season["first_cut"], season["second_cut"],
                              partial_results=partial_results)
    except (SystemExit, AttributeError):
        pass

    # Feasibility analysis
    from fixture import feasibility_analysis
    fa_buf = io.StringIO()
    try:
        with redirect_stdout(fa_buf):
            feasibility_analysis(all_rows,
                                 first_cut=season.get("first_cut"),
                                 second_cut=season.get("second_cut"))
    except Exception as e:
        fa_buf.write(f"\n(feasibility analysis error: {e})")

    return {
        "errors": v_module.errors,
        "warnings": v_module.warnings,
        "output": buf.getvalue(),
        "feasibility": fa_buf.getvalue(),
    }


# ---------------------------------------------------------------------------
# Solve
# ---------------------------------------------------------------------------

@app.post("/api/seasons/{year}/solve")
async def start_solve(year: int, body: SolveRequest):
    read_season(year)
    load_teams(year)  # validate teams.json exists
    division = body.division.strip() or None
    skip = [s.strip() for s in body.skip_constraints if s.strip()]
    scope = division or "all"
    cur = solver_state.get((year, scope), {})
    if cur.get("status") == "running":
        # Allow restart if the process is no longer alive (e.g. server restarted)
        proc = cur.get("process")
        if proc is None or proc.returncode is not None:
            pass  # process is dead — allow restart
        else:
            raise HTTPException(400, "Solver already running for this scope")

    solver_state[(year, scope)] = {"logs": [], "status": "running", "division": division, "skip": skip}
    asyncio.create_task(_run_solver(year, division, skip, body.run_until_optimal, body.time_limit, body.consec_buffer, body.min_gap, body.weight_consecutive))
    return {"status": "started", "scope": scope}


async def _run_solver(year: int, division: Optional[str] = None, skip_constraints: list = [], run_until_optimal: bool = True, time_limit: int = 1800, consec_buffer: int = 6, min_gap: int = 3, weight_consecutive: int = 10):
    scope = division or "all"
    cmd = [sys.executable, "-u", os.path.join(ROOT, "run_solver.py"), str(year)]
    if division:
        cmd.append(division)
    if skip_constraints:
        cmd += ["--skip", ",".join(skip_constraints)]
    if run_until_optimal:
        cmd += ["--run-until-optimal"]
    else:
        cmd += ["--time-limit", str(time_limit)]
    cmd += ["--consec-buffer", str(consec_buffer)]
    cmd += ["--min-gap", str(min_gap)]
    cmd += ["--weight-consecutive", str(weight_consecutive)]
    process = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        cwd=ROOT,
    )
    solver_state[(year, scope)]["process"] = process
    async for line in process.stdout:
        solver_state[(year, scope)]["logs"].append(line.decode().rstrip())
    await process.wait()
    st = solver_state[(year, scope)]
    if st.get("status") == "stopping":
        st["status"] = "stopped"
    else:
        st["status"] = "done" if process.returncode == 0 else "failed"
    st["exit_code"] = process.returncode
    st.pop("process", None)


@app.get("/api/seasons/{year}/solve/stream")
async def solve_stream(year: int, division: str = ""):
    scope = division.strip() or "all"

    async def generator():
        sent = 0
        while True:
            st = solver_state.get((year, scope))
            if not st:
                yield "data: No solver running for this scope\n\n"
                return
            logs = st["logs"]
            while sent < len(logs):
                yield f"data: {logs[sent]}\n\n"
                sent += 1
            if st["status"] in ("done", "failed"):
                yield f"data: __DONE__ exit={st.get('exit_code', '?')}\n\n"
                return
            await asyncio.sleep(0.2)

    return StreamingResponse(generator(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/seasons/{year}/solve/status")
async def solve_status(year: int, division: str = ""):
    scope = division.strip() or "all"
    st = solver_state.get((year, scope))
    # If this instance is actively running, trust in-memory state
    if st and st.get("status") == "running":
        return {"status": "running", "logs": st.get("logs", []), "exit_code": None}
    # Otherwise check DB flag — covers solves started on a different API instance (e.g. local)
    season = _db.get_season(year)
    if season and season.get("solving"):
        return {"status": "running", "logs": [], "exit_code": None}
    # Fall back to in-memory terminal state if present
    if st:
        return {"status": st.get("status", "idle"), "logs": st.get("logs", []), "exit_code": st.get("exit_code")}
    return {"status": "idle", "logs": [], "exit_code": None}


@app.post("/api/seasons/{year}/solve/stop")
async def stop_solve(year: int, division: str = ""):
    scope = division.strip() or "all"
    st = solver_state.get((year, scope), {})
    if st.get("status") != "running":
        raise HTTPException(400, "Solver is not running")
    process = st.get("process")
    if process:
        st["status"] = "stopping"
        process.terminate()
        asyncio.create_task(_force_kill_after(process, delay=4))
    return {"status": "stopping"}


async def _force_kill_after(process, delay: int = 4):
    """Escalate to SIGKILL if the process hasn't exited after `delay` seconds.
    OR-Tools C++ threads don't respond to SIGTERM, so a graceful shutdown rarely
    works — SIGKILL is the reliable fallback."""
    await asyncio.sleep(delay)
    if process.returncode is None:
        process.kill()


# ---------------------------------------------------------------------------
# Diagnose
# ---------------------------------------------------------------------------

# Groups used consistently across both skip and incremental modes
# Each entry: (label, set_of_constraints_in_group)
CONSTRAINT_GROUPS = [
    ("Core",            {"home_opposition", "ground", "teams_on_a_day"}),
    ("Availability",    {"invalid", "must_home"}),
    ("Partial_Result",  {"must"}),
    ("Round_Robin_Split", {"round_robin_split"}),
    ("Min_Gap",         {"min_gap"}),
    ("Consecutive",     {"consecutive"}),
]

# Incremental: each step adds one group's constraints cumulatively
INCREMENTAL_STEPS = [(label, constraints) for label, constraints in CONSTRAINT_GROUPS]


@app.get("/api/seasons/{year}/diagnose")
async def get_diagnostic(year: int, mode: str = "skip"):
    read_season(year)
    key = (year, mode)
    mem = diag_state.get(key)
    if mem:
        return {"status": mem["status"], "results": mem["results"], "mode": mode}
    df = diag_file(year, mode)
    if os.path.exists(df):
        with open(df) as f:
            return json.load(f)
    return {"status": "idle", "results": [], "mode": mode}


@app.post("/api/seasons/{year}/diagnose")
async def start_diagnose(year: int, body: dict = {}):
    read_season(year)
    load_teams(year)  # validate teams.json exists
    mode = body.get("mode", "skip")
    if mode not in ("skip", "incremental"):
        raise HTTPException(400, "mode must be 'skip' or 'incremental'")
    key = (year, mode)
    if diag_state.get(key, {}).get("status") == "running":
        raise HTTPException(400, f"Diagnostic ({mode}) already running")
    all_only = bool(body.get("all_only", False))
    consec_buffer = int(body.get("consec_buffer", 6))
    min_gap = int(body.get("min_gap", 3))
    diag_state[key] = {"results": [], "events": [], "status": "running", "mode": mode, "cancel": False}
    _save_diag(year, mode)
    asyncio.create_task(_run_diagnostic(year, mode, all_only=all_only, consec_buffer=consec_buffer, min_gap=min_gap))
    return {"status": "started", "mode": mode}


@app.post("/api/seasons/{year}/diagnose/stop")
async def stop_diagnose(year: int, mode: str = "skip"):
    key = (year, mode)
    st = diag_state.get(key)
    if not st or st.get("status") != "running":
        return {"status": "not_running"}
    st["cancel"] = True
    return {"status": "stopping"}


def _save_diag(year: int, mode: str = "skip"):
    key = (year, mode)
    mem = diag_state.get(key, {})
    with open(diag_file(year, mode), "w") as f:
        json.dump({"status": mem.get("status", "idle"), "results": mem.get("results", []), "mode": mode}, f)


async def _run_diagnostic(year: int, mode: str = "skip", all_only: bool = False, consec_buffer: int = 6, min_gap: int = 3):
    import time

    sys.path.insert(0, ROOT)

    all_rows = teams_to_rows(load_teams(year))
    divisions = ["__all__"] + list(dict.fromkeys(r["Division"] for r in all_rows if r.get("Division")))

    if mode == "incremental":
        all_c = set(CONSTRAINT_NAMES)
        tests = []
        applied: set = set()
        for label, constraints in INCREMENTAL_STEPS:
            applied |= constraints
            tests.append((f"add: {label}", all_c - applied))
    else:
        tests = [("all constraints", set())] + [(f"skip: {label}", constraints) for label, constraints in CONSTRAINT_GROUPS]

    # Each test runs as an isolated subprocess — no shared OR-Tools state, safe to parallelise
    sem = asyncio.Semaphore(6)

    async def _run_one(division, test_name, skip):
        t0 = time.time()
        cmd = [sys.executable, "-u", os.path.join(ROOT, "_diag_worker.py"), str(year)]
        if division != "__all__":
            cmd.append(division)
        if skip:
            cmd += ["--skip", ",".join(skip)]
        cmd += ["--consec-buffer", str(consec_buffer)]
        cmd += ["--min-gap", str(min_gap)]
        TIMEOUT = 600 if division == "__all__" else 120

        def _emit(event):
            st = diag_state.get((year, mode))
            if st:
                st["events"].append(event)

        try:
            if diag_state.get((year, mode), {}).get("cancel"):
                return
            async with sem:
                if diag_state.get((year, mode), {}).get("cancel"):
                    return
                _emit({"type": "started", "division": division, "test": test_name})
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                    cwd=ROOT,
                )
                output_lines = []
                last_log_sent = t0
                deadline = t0 + TIMEOUT
                timed_out = False

                while True:
                    if diag_state.get((year, mode), {}).get("cancel"):
                        proc.kill()
                        await proc.wait()
                        return
                    remaining = deadline - time.time()
                    if remaining <= 0:
                        proc.kill()
                        await proc.wait()
                        timed_out = True
                        break
                    try:
                        line_bytes = await asyncio.wait_for(proc.stdout.readline(), timeout=min(remaining, 2.0))
                    except asyncio.TimeoutError:
                        now = time.time()
                        if output_lines and now - last_log_sent >= 2.0:
                            last_log_sent = now
                            _emit({"type": "log", "division": division, "test": test_name,
                                   "log": "\n".join(output_lines)})
                        continue
                    if not line_bytes:
                        break
                    decoded = line_bytes.decode("utf-8", errors="replace").rstrip()
                    output_lines.append(decoded)
                    now = time.time()
                    if now - last_log_sent >= 2.0:
                        last_log_sent = now
                        _emit({"type": "log", "division": division, "test": test_name,
                               "log": "\n".join(output_lines)})

                await proc.wait()

                if timed_out:
                    elapsed = round(time.time() - t0, 2)
                    entry = {
                        "division": division, "test": test_name,
                        "feasible": False, "time": elapsed,
                        "log": f"⏱ Timed out after {TIMEOUT}s — no solution found within the time limit.",
                    }
                    diag_state[(year, mode)]["results"].append(entry)
                    _emit({"type": "result", **entry})
                    _save_diag(year, mode)
                    return

                count = 0
                log_lines = []
                for line in output_lines:
                    if line.startswith("__RESULT__:"):
                        try:
                            count = json.loads(line[len("__RESULT__:"):])["count"]
                        except Exception:
                            pass
                    else:
                        log_lines.append(line)
                log = "\n".join(log_lines).strip()
                feasible = count > 0 or "Solution found" in log

        except Exception as e:
            import traceback as _tb
            feasible = False
            log = f"Error: {e}\n\n{_tb.format_exc()}"

        entry = {
            "division": division, "test": test_name,
            "feasible": feasible, "time": round(time.time() - t0, 2), "log": log,
        }
        diag_state[(year, mode)]["results"].append(entry)
        _emit({"type": "result", **entry})
        _save_diag(year, mode)

    if not all_only:
        # Run individual divisions first (in parallel)
        individual_divs = [d for d in divisions if d != "__all__"]
        individual_tasks = [
            _run_one(div, test_name, skip)
            for div in individual_divs
            for test_name, skip in tests
        ]
        await asyncio.gather(*individual_tasks)

    # Then run __all__ (after individuals, or immediately if all_only)
    all_tasks = [
        _run_one("__all__", test_name, skip)
        for test_name, skip in tests
    ]
    await asyncio.gather(*all_tasks)

    st = diag_state.get((year, mode), {})
    st["status"] = "interrupted" if st.get("cancel") else "done"
    _save_diag(year, mode)


@app.get("/api/seasons/{year}/diagnose/stream")
async def diagnose_stream(year: int, mode: str = "skip"):
    async def generator():
        key = (year, mode)
        st = diag_state.get(key)
        # Server restarted — replay from disk
        if not st:
            df = diag_file(year, mode)
            if os.path.exists(df):
                with open(df) as f:
                    saved = json.load(f)
                for r in saved.get("results", []):
                    yield f"data: {json.dumps(r)}\n\n"
                status = saved.get("status", "idle")
                if status != "done":
                    saved["status"] = "interrupted"
                    with open(df, "w") as f:
                        json.dump(saved, f)
                yield f"data: {json.dumps({'__done__': True, 'status': saved.get('status', 'done')})}\n\n"
            else:
                yield "data: {\"error\": \"No diagnostic found\"}\n\n"
            return

        sent = 0
        while True:
            events = st.get("events", st["results"])
            while sent < len(events):
                yield f"data: {json.dumps(events[sent])}\n\n"
                sent += 1
            if st["status"] in ("done", "interrupted"):
                yield f"data: {json.dumps({'__done__': True, 'status': st['status']})}\n\n"
                return
            await asyncio.sleep(0.3)

    return StreamingResponse(generator(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------

@app.get("/api/seasons/{year}/results/download")
async def download_results(year: int):
    p = results_csv(year)
    if not os.path.exists(p):
        raise HTTPException(404, "No results found — run solver first")
    return FileResponse(p, filename=f"results_{year}.csv", media_type="text/csv")


@app.get("/api/seasons/{year}/results/summary")
async def results_summary(year: int):
    rows = _db.get_fixtures(year)
    if rows is None:
        p = results_csv(year)
        if not os.path.exists(p):
            return {"available": False}
        import csv as _csv
        with open(p, newline="") as f:
            rows = list(_csv.DictReader(f))
    divs = {}
    for r in rows:
        divs[r["Division"]] = divs.get(r["Division"], 0) + 1
    return {"available": True, "total": len(rows), "by_division": divs}


@app.get("/api/seasons/{year}/results/fixtures")
async def results_fixtures(year: int):
    db_rows = _db.get_fixtures(year)
    if db_rows is not None:
        db_rows.sort(key=lambda r: (r.get("Division", ""), r.get("Date", "")))
        generated_at = _db.get_fixtures_updated_at(year)
        return {"available": True, "fixtures": db_rows, "generated_at": generated_at}
    p = results_csv(year)
    if not os.path.exists(p):
        return {"available": False, "fixtures": []}
    import csv as _csv
    with open(p, newline="") as f:
        rows = list(_csv.DictReader(f))
    rows.sort(key=lambda r: (r.get("Division",""), r.get("Date","")))
    generated_at = datetime.utcfromtimestamp(os.path.getmtime(p)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"available": True, "fixtures": rows, "generated_at": generated_at}


@app.get("/api/seasons/{year}/results/quality")
async def results_quality(year: int):
    import csv as _csv
    import glob as _glob
    from datetime import datetime as _dt

    # Try DB first
    db_rows = _db.get_fixtures(year)
    if db_rows is not None:
        rows = db_rows
        generated_at = _db.get_fixtures_updated_at(year) or ""
    else:
        rdir = results_dir(year)
        csv_files = sorted(_glob.glob(os.path.join(rdir, "results*.csv")))
        if not csv_files:
            return {"available": False}

        # Merge by division — most recently modified file wins for each division
        div_rows: dict = {}
        div_mtime: dict = {}
        latest_mtime = 0.0
        for p in sorted(csv_files, key=os.path.getmtime):
            mtime = os.path.getmtime(p)
            latest_mtime = max(latest_mtime, mtime)
            file_rows: dict = {}
            with open(p, newline="") as f:
                for r in _csv.DictReader(f):
                    file_rows.setdefault(r["Division"], []).append(r)
            for div, drows in file_rows.items():
                if div not in div_mtime or mtime >= div_mtime[div]:
                    div_rows[div] = drows
                    div_mtime[div] = mtime

        rows = [r for divlist in div_rows.values() for r in divlist]
        generated_at = _dt.fromtimestamp(latest_mtime).strftime("%Y-%m-%dT%H:%M:%SZ")

    if not rows:
        return {"available": False}

    # Group by division
    div_matches: dict = {}
    for r in rows:
        div_matches.setdefault(r["Division"], []).append(r)

    # Build no-play dates and constraint-forced min consecutive per team
    _no_play_map: dict = {}
    _min_consec_map: dict = {}  # team -> {"h": int, "a": int}
    try:
        from fixture import _derive_min_consec as _dmc
        import re as _re2
        _date_re = _re2.compile(r"\d{4}/\d{2}/\d{2}")
        _blocked_home = {"No Play", "No Home", "Off Request"}
        _blocked_away = {"No Play", "Off Request"}
        _all_teams = load_teams(year)
        # Get season dates from first team with constraints
        _season_dates: list = []
        for _t in _all_teams:
            _dates = sorted(k for k in _t.get("constraints", {}) if _date_re.match(k))
            if _dates:
                _season_dates = _dates
                break
        # Group by division to get H count
        _div_teams: dict = {}
        for _t in _all_teams:
            _div_teams.setdefault(_t["division"], []).append(_t)
        for _t in _all_teams:
            _full = f"{_t['club']} - {_t['team']}"
            _c = _t.get("constraints", {})
            _no_play_map[_full] = {d for d, v in _c.items() if "No Play" in str(v)}
            if _season_dates:
                _H = len(_div_teams.get(_t["division"], [])) - 1
                _hb = {d for d, v in _c.items() if v in _blocked_home}
                _h_avail = len([d for d in _season_dates if d not in _hb])
                _min_h = _dmc(_season_dates, _c, _H, _blocked_home)
                if _h_avail <= _H:
                    _away_c = dict(_c)
                    for _d in [d for d in _season_dates if d not in _hb]:
                        _away_c[_d] = "No Play"
                    _min_a = _dmc(_season_dates, _away_c, _H, _blocked_away | {"No Play"})
                else:
                    _min_a = _dmc(_season_dates, _c, _H, _blocked_away)
                _min_consec_map[_full] = {"h": _min_h, "a": _min_a}
    except Exception:
        pass

    def _max_consec_eff(all_dates, team_sched, role):
        """Effective consecutive: count actual games; free weeks don't break, only opposite type does."""
        max_c = count = 0
        for d in all_dates:
            played = team_sched.get(d)
            if played == role:
                count += 1
            elif played is not None:  # opposite role ends span
                max_c = max(max_c, count)
                count = 0
        return max(max_c, count)

    def _free_gaps(all_dates, team_sched):
        """Gap (games between) consecutive free dates.
        all_dates contains only division-active dates (dates with at least one game),
        so division-wide off dates are naturally excluded."""
        free = [d for d in all_dates if team_sched.get(d) is None]
        if len(free) < 2:
            return []
        gaps = []
        for i in range(1, len(free)):
            d1 = _dt.strptime(free[i - 1], "%Y/%m/%d")
            d2 = _dt.strptime(free[i], "%Y/%m/%d")
            gaps.append((d2 - d1).days // 7 - 1)
        return gaps

    result = {}
    for div, matches in div_matches.items():
        teams = sorted(set(r["Home"] for r in matches) | set(r["Away"] for r in matches))
        all_dates = sorted(set(r["Date"] for r in matches))

        team_sched: dict = {}
        for m in matches:
            team_sched.setdefault(m["Home"], {})[m["Date"]] = "H"
            team_sched.setdefault(m["Away"], {})[m["Date"]] = "A"

        team_stats = [
            {"team": t,
             "home_cons": _max_consec_eff(all_dates, team_sched.get(t, {}), "H"),
             "away_cons": _max_consec_eff(all_dates, team_sched.get(t, {}), "A"),
             "min_h": _min_consec_map.get(t, {}).get("h", 0),
             "min_a": _min_consec_map.get(t, {}).get("a", 0),
             "pattern": team_sched.get(t, {}),
             "free_gaps": _free_gaps(all_dates, team_sched.get(t, {}))}
            for t in teams
        ]

        pairs = []
        seen: set = set()
        for h in teams:
            for a in teams:
                if h == a or (a, h) in seen:
                    continue
                seen.add((h, a))
                leg_ha = next((r for r in matches if r["Home"] == h and r["Away"] == a), None)
                leg_ah = next((r for r in matches if r["Home"] == a and r["Away"] == h), None)
                if leg_ha and leg_ah:
                    gap = abs((_dt.strptime(leg_ha["Date"], "%Y/%m/%d") - _dt.strptime(leg_ah["Date"], "%Y/%m/%d")).days) // 7
                    pairs.append({"team_a": h, "team_b": a,
                                  "leg_ab_date": leg_ha["Date"], "leg_ba_date": leg_ah["Date"],
                                  "gap_weeks": gap})

        pairs.sort(key=lambda p: p["gap_weeks"])
        result[div] = {"team_stats": team_stats, "pairs": pairs, "all_dates": all_dates}

    # --- Club idle days: 2+ teams from same club free on same date ---
    import re as _re
    def _club_name(team):
        return _re.sub(r"\s*-\s*\d.*$", "", team).strip()

    team_free: dict = {}   # team -> set of free dates (by solver choice only)
    team_div_active: dict = {}  # team -> set of division-active dates
    for div, matches in div_matches.items():
        div_active = set(r["Date"] for r in matches)
        played: dict = {}
        for m in matches:
            played.setdefault(m["Home"], set()).add(m["Date"])
            played.setdefault(m["Away"], set()).add(m["Date"])
        for t in set(r["Home"] for r in matches) | set(r["Away"] for r in matches):
            np = _no_play_map.get(t, set())
            team_free[t] = div_active - played.get(t, set()) - np
            team_div_active[t] = div_active

    club_teams: dict = {}
    for team in team_free:
        club_teams.setdefault(_club_name(team), []).append(team)

    club_idles = []
    for club, cteams in sorted(club_teams.items()):
        if len(cteams) < 2:
            continue
        all_active = set()
        for t in cteams:
            all_active.update(team_div_active[t])
        for d in sorted(all_active):
            free_teams = [t for t in cteams if d in team_free[t]]
            if len(free_teams) >= 2:
                club_idles.append({"club": club, "date": d, "teams": sorted(free_teams)})

    return {"available": True, "divisions": result, "generated_at": generated_at, "club_idles": club_idles}
