"""NetEase-only conversion fixtures; all track names and identifiers are synthetic."""
import io
import json
from pathlib import Path
import sys
import unittest
from urllib.parse import parse_qs, urlsplit
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parent))
import convert_netease_playlist as converter


def original(**changes):
    return {'source': 'embeat', 'id': 'A' * 22, 'name': 'Test Song', 'artist': ['Test Artist'],
            'album': 'Original Album', 'isrc': 'USAAA2700001', **changes}


def result(id='1234', **changes):
    return {'source': 'netease', 'id': id, 'name': 'Test Song', 'artist': ['Test Artist'],
            'album': 'Original Album', 'url_id': id, 'pic_id': id, 'lyric_id': id, **changes}


class NetEasePlaylistTests(unittest.TestCase):
    def test_selects_unique_album_from_multiple_exact_recordings(self):
        matches = [result('1', album='Other Album'), result('2')]
        self.assertEqual(converter.choose_candidate(original(), matches), (matches[1], 'album'))

    def test_unclear_versions_are_skipped(self):
        self.assertEqual(converter.choose_candidate(original(), [result('1'), result('2')]), (None, 'ambiguous'))

    def test_sole_same_name_on_another_known_album_is_not_guessed(self):
        self.assertEqual(converter.choose_candidate(original(), [result(album='Other Album')]), (None, 'ambiguous'))

    def test_conflicting_featured_credit_is_not_guessed(self):
        song = original(artist=['Test Artist', 'Guest Artist'])
        self.assertEqual(converter.choose_candidate(song, [result(artist=['Test Artist', 'Different Guest'])]),
                         (None, 'ambiguous'))

    def test_full_first_page_needs_album_or_isrc_confirmation(self):
        pool = [result()] + [result(str(i), name='Unrelated Song') for i in range(1, 20)]
        self.assertEqual(converter.choose_candidate(original(album=''), pool), (None, 'ambiguous'))

    def test_exact_isrc_prefers_the_same_recording(self):
        matches = [result('1'), result('2', album='Another Release', extra_data={'isrc': 'USAAA2700001'})]
        self.assertEqual(converter.choose_candidate(original(), matches), (matches[1], 'isrc'))

    def test_known_conflicting_isrc_excludes_other_recording(self):
        self.assertIsNone(converter.choose_candidate(original(), [result(isrc='USAAA2700002')])[0])

    def test_other_sources_invalid_ids_and_wrong_tracks_are_excluded(self):
        wrong = [result(source='bilibili'), result(source='embeat'), result('not-a-netease-id'),
                 result(extra_data={'is_available': False}), result(artist=['Different Artist']),
                 result(name='Test Song (Live)', extra_data={'name_alias': ['Test Song']})]
        self.assertIsNone(converter.choose_candidate(original(), wrong)[0])

    def test_artist_first_lookup_retains_the_full_reference_metadata(self):
        data = {'format': 'gd-studio-match-v1', 'items': [original(artist=['Test Artist', 'Guest Artist'])]}
        queries = converter.query_tracks(data['items'])
        self.assertEqual(queries, [{'index': 1, 'title': 'Test Song', 'artist': 'Test Artist'}])
        self.assertEqual(data['items'][0]['artist'], ['Test Artist', 'Guest Artist'])

    def test_export_preserves_order_and_deduplicates_netease_ids(self):
        originals = [original(), original(name='Second Song'), original(name='Test Song')]
        queries = converter.query_tracks(originals)
        cache = {('netease', converter.lookup_key(queries[0])): {'items': [result('1234')]},
                 ('netease', converter.lookup_key(queries[1])): {'items': [result('2345', name='Second Song')]}}
        items, summary = converter.assemble(originals, queries, cache)
        self.assertEqual([row['id'] for row in items], ['1234', '2345'])
        self.assertEqual({row['source'] for row in items}, {'netease'})
        self.assertEqual(summary['duplicate'], 1)
        self.assertNotIn('url', items[0])
        self.assertTrue(all(row['source'] == 'embeat' for row in originals))
        with self.assertRaisesRegex(ValueError, 'Search results are incomplete'):
            converter.assemble(originals, queries, {})

    def test_uses_only_documented_netease_search_and_filters_its_reply(self):
        class FakeOpener:
            def open(self, request, timeout):
                u = urlsplit(request.full_url)
                self.endpoint = (u.scheme, u.netloc, u.path, parse_qs(u.query))
                return io.BytesIO(json.dumps([result(), result(source='bilibili')]).encode())

        http = FakeOpener()
        items = converter.search_netease('Test Song Test Artist', 'netease', opener=http)
        scheme, host, path, params = http.endpoint
        self.assertEqual((scheme, host, path), ('https', 'music-api.gdstudio.xyz', '/api.php'))
        self.assertEqual(params['types'], ['search'])
        self.assertEqual(params['source'], ['netease'])
        self.assertEqual(params['name'], ['Test Song Test Artist'])
        self.assertEqual(items, [result()])
        with self.assertRaisesRegex(ValueError, 'Only NetEase'):
            converter.search_netease('Test Song', 'bilibili', opener=http)

    def test_http_redirect_is_not_followed(self):
        redirect = converter.NoApiRedirect()
        original_request = converter.urllib.request.Request(converter.API + '?types=search&name=example')
        self.assertIsNone(redirect.redirect_request(original_request, None, 302, 'Moved', {},
                                                   'https://other.invalid/?name=example'))

    def test_custom_cache_is_never_opened_for_live_writes(self):
        with self.assertRaisesRegex(ValueError, 'Use --cache with --cache-only'):
            converter.convert_playlist(Path('input.json'), Path('output.json'), Path('existing.jsonl'))

    def test_rate_limit_is_an_error_not_an_empty_successful_search(self):
        class RateLimited:
            def open(self, request, timeout):
                raise HTTPError(request.full_url, 429, 'Too Many Requests', None, None)

        with self.assertRaisesRegex(RuntimeError, 'HTTP 429'):
            converter.search_netease('Test Song', 'netease', opener=RateLimited())


if __name__ == '__main__':
    unittest.main()
