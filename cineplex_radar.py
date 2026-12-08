"""Personal, alert-only Star Cineplex monitor. Python 3.10+.
Install: python -m pip install beautifulsoup4 requests
Run: python cineplex_radar.py
"""
import getpass
import json
import re
import secrets
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

BASE = 'https://starcineplex.com'
MOVIE = 'Avengers: Doomsday'
INTERVAL = 300  # seconds between full scans; avoid excessive requests
STATE = Path(__file__).resolve().with_name('cineplex_alerts.json')
SESSION = requests.Session()
SESSION.headers['User-Agent'] = 'Personal-Cineplex-Availability-Monitor/1.0'


def telegram(token, method, **data):
    try:
        response = requests.post(f'https://api.telegram.org/bot{token}/{method}', json=data, timeout=35)
        result = response.json()
        if not result.get('ok'):
            raise RuntimeError('Telegram rejected the request: ' + str(result.get('description', 'unknown error')))
        return result['result']
    except requests.RequestException:
        raise RuntimeError('Could not connect to Telegram. Check your internet connection.') from None


def send(token, chat, message):
    telegram(token, 'sendMessage', chat_id=chat, text=message, disable_web_page_preview=True)


def pair(token):
    me = telegram(token, 'getMe')
    code = 'pair-' + secrets.token_hex(4)
    print(f"Open @{me['username']} in Telegram and send this exact message: {code}", flush=True)
    offset = None
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        args = {'timeout': 10, 'allowed_updates': ['message']}
        if offset is not None:
            args['offset'] = offset
        for update in telegram(token, 'getUpdates', **args):
            offset = update['update_id'] + 1
            msg = update.get('message', {})
            if msg.get('text') == code and msg.get('chat', {}).get('type') == 'private':
                return msg['chat']['id']
    raise RuntimeError('Pairing expired. Restart the script and try again.')


def soup_for(url):
    r = SESSION.get(url, timeout=25)
    r.raise_for_status()
    if urlsplit(r.url).hostname != 'starcineplex.com':
        raise RuntimeError('Unexpected website redirect')
    return BeautifulSoup(r.text, 'html.parser')


def normalized(s):
    return ' '.join(re.findall(r'\w+', s.casefold()))


def links(node, pattern):
    found = set()
    for a in node.find_all('a', href=True):
        url = urljoin(BASE, a['href'])
        parts = urlsplit(url)
        if parts.hostname == 'starcineplex.com' and re.fullmatch(pattern, parts.path):
            found.add(BASE + parts.path)
    return found


def extract_shows(soup):
    """Associate show links with a single movie heading, not a whole page."""
    results = []
    for heading in soup.find_all('h3'):
        title = heading.get_text(' ', strip=True)
        movie_anchor = next((a for a in heading.find_all('a', href=True) if '/movies/' in a['href']), None)
        if movie_anchor:
            title = movie_anchor.get_text(' ', strip=True)
        for parent in heading.parents:
            if len(parent.find_all('h3')) != 1:
                break
            showlinks = links(parent, r'/shows/[^/]+/seats/?')
            if showlinks:
                results.append((title, showlinks))
                break
    return results


def scan(movie):
    branches = links(soup_for(BASE + '/branches'), r'/branches/[^/]+/?')
    if not branches:
        raise RuntimeError('No branch links found. Website may require a browser or have changed.')
    matches = []
    total = 0
    errors = 0
    for url in sorted(branches):
        try:
            soup = soup_for(url)
            shows = extract_shows(soup)
            if not shows:
                print(f'  Could not verify listings at {url}', flush=True)
                errors += 1
            total += len(shows)
            branch = soup.find('h1')
            name = branch.get_text(' ', strip=True) if branch else url.rsplit('/', 1)[-1]
            for title, urls in shows:
                if normalized(movie) in normalized(title):
                    matches.extend((name, link) for link in sorted(urls))
            print(f'  {name}: {len(shows)} movie groups with seat links', flush=True)
        except (requests.RequestException, RuntimeError) as e:
            errors += 1
            print(f'  Branch unavailable ({type(e).__name__})', flush=True)
            if isinstance(e, requests.HTTPError) and e.response is not None and e.response.status_code in (403, 429):
                raise RuntimeError('Website blocked or rate-limited requests; stop and check access policy.') from None
        time.sleep(2)
    return matches, total, len(branches), errors


def main():
    token = getpass.getpass('Paste BotFather token (hidden) and press Enter: ').strip()
    chat = pair(token)
    send(token, chat, 'Cineplex Radar: Telegram connection successful! This is a test, not a ticket alert.')
    print('Test notification sent. Check Telegram.', flush=True)
    if input('Start website monitoring now? (y/n): ').strip().lower() != 'y':
        return
    movie = input(f'Movie to monitor [Enter for {MOVIE}]: ').strip() or MOVIE
    try:
        seen = set(json.loads(STATE.read_text(encoding='utf-8')))
    except (OSError, ValueError):
        seen = set()
    unhealthy = False
    while True:
        try:
            print(f'\n{time.strftime("%Y-%m-%d %H:%M:%S")} Checking {movie}...', flush=True)
            matches, total, branches, errors = scan(movie)
            if not total or errors:
                print(f'WARNING: {errors}/{branches} branches unverified; absence is not confirmed.', flush=True)
                if not unhealthy:
                    send(token, chat, 'Cineplex Radar warning: some or all website listings could not be verified. Monitoring may be incomplete.')
                unhealthy = True
            else:
                if unhealthy:
                    send(token, chat, 'Cineplex Radar: website checks recovered.')
                unhealthy = False
            fresh = [(name, url) for name, url in matches if url not in seen]
            if fresh:
                for name, url in fresh:
                    send(token, chat, f'SHOWTIME FOUND: {movie}\nBranch: {name}\nA seat-selection link is published. Check live seat availability and book manually:\n{url}')
                    seen.add(url)
                    STATE.write_text(json.dumps(sorted(seen)), encoding='utf-8')
            elif total and not errors:
                print('No new matching showtimes.', flush=True)
            time.sleep(INTERVAL)
        except (requests.RequestException, RuntimeError) as e:
            print(f'Check failed: {type(e).__name__}. Retrying in 15 minutes.', flush=True)
            if not unhealthy:
                try:
                    send(token, chat, 'Cineplex Radar: website check failed. No ticket status confirmed. Retrying later.')
                except RuntimeError:
                    pass
            unhealthy = True
            time.sleep(900)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('\nMonitoring stopped.')
    except RuntimeError as e:
        print(str(e))
