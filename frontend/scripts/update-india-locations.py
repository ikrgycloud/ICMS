"""Refresh offline postal locality dropdowns. Run from any directory with Python 3.

Source: Department of Posts directory mirrored by https://indiapost.org.
Postal office names are locality suggestions, not an exhaustive village census.
"""
import concurrent.futures
import json
import re
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / 'public' / 'india-locations'


def fetch(prefix):
    url = f'https://indiapost.org/data/pincodes/by-prefix/{prefix}.json'
    try:
        request = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(request, timeout=60) as response:
            rows = json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return []
        raise
    if not isinstance(rows, list) or any(len(row) != 6 or not re.fullmatch(r'[1-9]\d{5}', str(row[1])) for row in rows):
        raise ValueError(f'Unexpected postal data: {url}')
    return rows


def main():
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        rows = [row for shard in pool.map(fetch, range(10, 100)) for row in shard]
    states = defaultdict(lambda: defaultdict(set))
    for office, pin, _, _, district, state in rows:
        # The postal source retains legacy UT boundaries. Present current UTs.
        if state in {'Dadra & Nagar Haveli', 'Daman & Diu'}:
            state = 'Dadra and Nagar Haveli and Daman and Diu'
        if state == 'Jammu & Kashmir' and district in {'Leh', 'Kargil'}:
            state = 'Ladakh'
        locality = re.sub(r'\s+(?:B\.O|S\.O|H\.O)$', '', office).strip()
        states[state.strip()][district.strip()].add((locality, pin))
    if len(states) != 36 or len(rows) < 140000:
        raise ValueError(f'Incomplete directory: {len(states)} states, {len(rows)} offices')
    ROOT.mkdir(parents=True, exist_ok=True)
    index = []
    for number, (state, districts) in enumerate(sorted(states.items())):
        filename = f'state-{number:02}.json'
        data = {district: sorted(places) for district, places in sorted(districts.items())}
        (ROOT / filename).write_text(json.dumps(data, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
        index.append({'name': state, 'file': filename, 'districts': sorted(districts)})
    metadata = {'source': 'https://indiapost.org', 'retrieved': date.today().isoformat(), 'offices': len(rows), 'states': index}
    (ROOT / 'index.json').write_text(json.dumps(metadata, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    print(f'Generated {len(rows)} postal offices across {len(states)} states/UTs')


if __name__ == '__main__':
    main()
