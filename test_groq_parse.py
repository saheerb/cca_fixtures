"""
Quick test for the Groq-based grounds doc parser.
Usage: python3 test_groq_parse.py <path_to_docx>
"""
import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "api"))

from main import _parse_grounds_doc_with_claude, get_season_dates

DOCX = sys.argv[1] if len(sys.argv) > 1 else "data/2027/workspace/grounds.docx"
START = "2027/04/26"
END   = "2027/08/30"

dates = get_season_dates(START, END)
print(f"Season dates ({len(dates)}): {dates[0]} … {dates[-1]}")
print(f"Parsing: {DOCX}\n")

result = _parse_grounds_doc_with_claude(DOCX, dates, 2027)

for club, data in result.items():
    print(f"  {club}")
    print(f"    ground: {data['ground']}")
    for c in data.get('constraints', []):
        print(f"    {c['date']}  {c['type']}")
    print()

print(f"Total clubs parsed: {len(result)}")
