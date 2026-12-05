"""把推荐候选匹配为只含网易云曲目的 GD 音乐台歌单。"""
from __future__ import annotations

import argparse
from collections import Counter
from functools import partial
import hashlib
import json
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = Path(__file__).resolve().parent
# The documented CLI uses -I; import the two checked-in helpers by their own directory.
sys.path.insert(0, str(BASE))
import match_gdstudio as matching
from build_gd_recommendations import identity_text as recommendation_identity

API = 'https://music-api.gdstudio.xyz/api.php'
SOURCE = 'netease'
SEARCH_PAGE_SIZE = 20
INTERVAL_SECONDS = 7.5
FORMATS = {matching.GD_MATCH_FORMAT, 'gd-embeat-playlist-v1', 'gd-local-playlists-v1'}
ISRC_PATTERN = re.compile(r'[A-Z]{2}[A-Z0-9]{3}[0-9]{7}')


def _strings(value):
    values = value if isinstance(value, (list, tuple)) else [value]
    return [part.strip() for part in values if isinstance(part, str) and part.strip()]


def _primary_artist(row):
    values = _strings(row.get('artist'))
    if not values:
        return ''
    return values[0].split(',', 1)[0].strip() if isinstance(row.get('artist'), str) else values[0]


def query_tracks(rows):
    tracks = []
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict) or not _strings(row.get('name')) or not _primary_artist(row):
            raise ValueError(f'Track {index}: missing title or artist')
        tracks.append({'index': index, 'title': _strings(row['name'])[0], 'artist': _primary_artist(row)})
    return tracks


def lookup_key(track):
    return '\t'.join(matching.identity_text(track[field]) for field in ('title', 'artist'))


def _identity(value):
    text = str(value or '')
    if text.isascii():
        return matching.identity_text(text)
    return recommendation_identity(text) or matching.identity_text(text)


def _extra(song):
    return song['extra_data'] if isinstance(song.get('extra_data'), dict) else {}


def _isrc(song):
    for value in (song.get('isrc'), _extra(song).get('isrc')):
        code = value.strip().upper() if isinstance(value, str) else ''
        if ISRC_PATTERN.fullmatch(code):
            return code
    return ''


def choose_candidate(original, candidates):
    """Unique exact match, with recording ID and album as disambiguators."""
    reference = {'title': _identity(original['name']), 'artist': _identity(_primary_artist(original))}
    original_isrc = _isrc(original)
    exact = {}
    for candidate in candidates:
        if not isinstance(candidate, dict) or candidate.get('source') != SOURCE:
            continue
        song_id = str(candidate.get('id') or '')
        extra = _extra(candidate)
        if not re.fullmatch(r'[1-9][0-9]{0,19}', song_id) or extra.get('is_available') is False:
            continue
        candidate_isrc = _isrc(candidate)
        if original_isrc and candidate_isrc and candidate_isrc != original_isrc:
            continue
        # Compare canonical titles, not aliases that may omit a version label.
        # The export keeps the names and identifiers as supplied by NetEase.
        title = _identity(candidate.get('name'))
        if title != reference['title']:
            continue
        view = {
            'id': song_id, 'source': SOURCE, 'name': title,
            'artist': [_identity(artist) for artist in _strings(candidate.get('artist'))],
            'extra_data': {'artist_alias': [_identity(alias) for alias in _strings(extra.get('artist_alias'))]},
        }
        if matching.match_track(reference, [view])['status'] == 'matched':
            exact.setdefault(song_id, candidate)
    if not exact:
        return None, 'unmatched'
    pool = list(exact.values())
    isrc_matches = [row for row in pool if original_isrc and _isrc(row) == original_isrc]
    if len(isrc_matches) == 1:
        return isrc_matches[0], 'isrc'
    if isrc_matches:
        pool = isrc_matches
    album = _identity(original.get('album'))
    if not isrc_matches:
        credited = {_identity(artist) for artist in _strings(original.get('artist'))}
        eligible = []
        for row in pool:
            other_album = _identity(row.get('album'))
            named_album_match = bool(album and album == other_album)
            if (album and other_album and not named_album_match) or (
                    len(candidates) >= SEARCH_PAGE_SIZE and not named_album_match):
                continue
            if len(credited) > 1:
                names = _strings(row.get('artist')) + _strings(_extra(row).get('artist_alias'))
                if not credited <= {_identity(artist) for artist in names}:
                    continue
            eligible.append(row)
        pool = eligible
    same_album = [row for row in pool if album and _identity(row.get('album')) == album]
    if len(exact) > 1 and len(same_album) == 1:
        return same_album[0], 'album'
    return (pool[0], 'unique') if len(pool) == 1 else (None, 'ambiguous')


def assemble(originals, queries, cache):
    if len(originals) != len(queries):
        raise ValueError('Search queries do not represent the full input playlist')
    keys = [(SOURCE, lookup_key(track)) for track in queries]
    missing = len({key for key in keys if key not in cache or not isinstance(cache[key].get('items'), list)})
    if missing:
        raise ValueError(f'Search results are incomplete ({missing} missing queries)')
    items = []
    counts = Counter()
    seen = set()
    for original, key in zip(originals, keys):
        candidate, reason = choose_candidate(original, cache[key]['items'])
        if not candidate:
            counts[reason] += 1
            continue
        item = matching.playlist_item(candidate)
        if item['id'] in seen:
            counts['duplicate'] += 1
            continue
        if _isrc(candidate):
            item['isrc'] = _isrc(candidate)
        seen.add(item['id'])
        items.append(item)
        counts[reason] += 1
    return items, counts


class NoApiRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Send song metadata only to the documented search endpoint.
        return None


def search_netease(query, source, *, opener):
    if source != SOURCE:
        raise ValueError('Only NetEase lookups are allowed')
    params = urllib.parse.urlencode({'types': 'search', 'source': SOURCE, 'name': query,
                                     'count': SEARCH_PAGE_SIZE, 'pages': 1})
    req = urllib.request.Request(API + '?' + params,
                                 headers={'User-Agent': 'Playlist-Lookup/1.0', 'Accept': 'application/json'})
    try:
        with opener.open(req, timeout=20) as response:
            items = json.load(response)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f'GD Studio HTTP {e.code}; cached successful searches are intact') from None
    except (OSError, ValueError) as e:
        raise RuntimeError(f'GD Studio response failed ({type(e).__name__}); cached successful searches are intact') from None
    if not isinstance(items, list):
        raise RuntimeError('GD Studio returned a non-list search response')
    return [item for item in items if isinstance(item, dict) and item.get('source') == SOURCE]


def convert_playlist(input_path, output_path, cache_path=None, proxy=None, cache_only=False):
    if cache_path is not None and not cache_only:
        raise ValueError('Use --cache with --cache-only; live searches use the default input-specific cache')
    input_path, output_path = input_path.resolve(), output_path.resolve()
    if output_path.exists():
        raise FileExistsError(f'Output already exists: {output_path}')
    if not output_path.parent.is_dir():
        raise ValueError(f'Output directory does not exist: {output_path.parent}')
    raw = input_path.read_bytes()
    source = json.loads(raw)
    if not isinstance(source, dict) or source.get('format') not in FORMATS or not isinstance(source.get('items'), list):
        raise ValueError('Input is not a GD Studio or Embeat playlist JSON')
    originals = source['items']
    if not 1 <= len(originals) <= 200:
        raise ValueError('Input playlist must contain 1 to 200 tracks')
    if cache_path is None:
        digest = hashlib.sha256(raw).hexdigest()[:16]
        cache_path = BASE / '_临时' / 'netease-search' / f'{digest}.jsonl'
    cache_path = cache_path.resolve()
    if cache_path in (input_path, output_path):
        raise ValueError('Input, output and cache must be separate files')
    queries = query_tracks(originals)
    cache = matching.load_search_cache(cache_path)
    pending = [q for q in matching.build_search_queries(queries) if (SOURCE, q['key']) not in cache]
    if pending and not cache_only:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({'https': proxy} if proxy else None),
                                             NoApiRedirect())

        def progress(done, total, _record):
            if done == 1 or done % 10 == 0 or done == total:
                print(f'NetEase searches: {done}/{total}', file=sys.stderr, flush=True)

        time.sleep(INTERVAL_SECONDS)  # Also leave space when restarting a partial run.
        matching.run_search_queries(queries, SOURCE, cache_path, partial(search_netease, opener=opener),
                                    interval_seconds=INTERVAL_SECONDS, progress_callback=progress, max_retries=0)
        cache = matching.load_search_cache(cache_path)
    items, counts = assemble(originals, queries, cache)
    if items:
        label = re.sub(r'[<>\x00-\x1f]', ' ', str(source.get('name') or '')).strip() or '推荐歌单'
        name = label[:53].rstrip() + ' · 网易云'
        with output_path.open('x', encoding='utf-8', newline='\n') as stream:
            json.dump({'format': matching.GD_MATCH_FORMAT, 'name': name, 'items': items}, stream,
                      ensure_ascii=False, indent=2)
            stream.write('\n')
    result = {'input': len(originals), 'exported': len(items), 'results': dict(counts)}
    print(json.dumps(result, ensure_ascii=False), flush=True)
    if not items:
        raise ValueError('No confident NetEase matches; no playlist was written')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--cache', type=Path, help='Use an existing search-response JSONL cache with --cache-only')
    parser.add_argument('--cache-only', action='store_true', help='Regenerate without calling GD Studio')
    parser.add_argument('--proxy', help='Optional HTTPS proxy URL')
    args = parser.parse_args()
    try:
        convert_playlist(args.input, args.output, args.cache, args.proxy, args.cache_only)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, str(exc) + '\n')


if __name__ == '__main__':
    main()
