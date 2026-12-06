"""Test scraping a single division + club enrichment with full logging."""
import re
import sys
sys.path.insert(0, "api")
from main import _fetch_club_teams, match_club

DIV_URL = "https://cambhuntpremierleague.play-cricket.com/website/division/143930"
DIV_NAME = "CCA Junior League 3 West"
BASE_URL = "https://cambhuntpremierleague.play-cricket.com/"

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

print(f"=== Fetching division: {DIV_NAME} ===")

from playwright.sync_api import sync_playwright
import requests as _requests

teams = []

with sync_playwright() as p:
    browser = p.chromium.launch(
        headless=True,
        args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
    )
    context = browser.new_context(user_agent=UA)
    page = context.new_page()
    page.add_init_script(
        "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
    )

    # Visit main page first to get cookies + club map
    print(f"Visiting main page for cookies + club map...")
    page.goto(BASE_URL, wait_until="load", timeout=30000)
    page.wait_for_timeout(4000)
    page.wait_for_load_state("networkidle", timeout=15000)

    consent = page.query_selector("#onetrust-accept-btn-handler")
    if consent:
        consent.click()
        page.wait_for_timeout(500)

    club_items = page.eval_on_selector_all(
        "[id^='league_clubs_'] li",
        "els => els.map(e => ({onclick: e.getAttribute('onclick'), text: e.innerText.trim().split('\\n')[0].trim()}))"
    )
    club_map = {}
    for item in club_items:
        m = re.search(r"window\.location\.href='([^']+)'", item["onclick"] or "")
        if m:
            club_map[item["text"]] = m.group(1).rstrip("/")
    print(f"Found {len(club_map)} clubs in club map")

    # Fetch the division
    print(f"\nFetching division page: {DIV_URL}")
    page.goto(DIV_URL, wait_until="load", timeout=30000)
    page.wait_for_timeout(4000)
    page.wait_for_load_state("networkidle", timeout=15000)

    rows = page.eval_on_selector_all(
        "table tbody tr",
        """els => els.map(e => {
            let cells = Array.from(e.querySelectorAll('td')).map(c => c.innerText.trim());
            let link = e.querySelector('td a[href]');
            return {cells: cells, href: link ? link.getAttribute('href') : null};
        })"""
    )
    print(f"Found {len(rows)} rows in standings table")
    for row in rows:
        if row['cells'] and row['cells'][0].isdigit():
            print(f"  Team row: {row['cells'][:2]} | href: {row['href']}")
            teams.append({
                "div_name": DIV_NAME,
                "club_name": row['cells'][1].strip(),
                "team_name": "",
                "team_url": row['href'] or "",
                "ground_url": "",
            })

    pw_cookies = context.cookies()
    browser.close()

# Phase 2: visit each team page to get XI name + ground
print(f"\n=== Phase 2: reading XI name + ground from {len(teams)} team pages ===")
from bs4 import BeautifulSoup as _BS
session = _requests.Session()
session.headers["User-Agent"] = UA
for c in pw_cookies:
    session.cookies.set(c["name"], c["value"], domain=c.get("domain", ""))

for team in teams:
    print(f"\n  {team['club_name']} -> {team['team_url']}")
    if not team["team_url"]:
        team["team_name"] = "1st XI"
        print(f"    no URL, defaulting to 1st XI")
        continue
    try:
        r = session.get(team["team_url"], timeout=10)
        soup = _BS(r.text, "html.parser")
        h3 = soup.find("h3", string=re.compile(r"\d+(?:st|nd|rd|th)\s+X[I1]", re.I))
        if h3:
            xi = re.sub(r"X1$", "XI", h3.get_text(strip=True), flags=re.IGNORECASE)
            team["team_name"] = xi
            print(f"    XI: {xi}")
        else:
            team["team_name"] = "1st XI"
            print(f"    no h3 found, defaulting to 1st XI")
        g = soup.find("a", href=re.compile(r"/grounds/"))
        if g:
            gh = g["href"]
            base = re.match(r"https?://[^/]+", team["team_url"])
            team["ground_url"] = (base.group(0) + gh) if (base and gh.startswith("/")) else gh
            print(f"    ground_url: {team['ground_url']}")
    except Exception as e:
        team["team_name"] = "1st XI"
        print(f"    ERROR: {e}")

print(f"\n=== Results ===")
for t in teams:
    print(f"  {t['club_name']} - {t['team_name']}")
    print(f"    team_url:   {t['team_url'] or '(none)'}")
    print(f"    ground_url: {t['ground_url'] or '(none)'}")
