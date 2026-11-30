import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import match_gdstudio as matcher


class GDStudioMatchingTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(
            matcher,
            "match_gdstudio.py must implement the tested GD Studio matching behavior",
        )

    def test_exact_title_and_artist_is_high_confidence(self):
        track = {
            "index": 1,
            "title": "A Sky Full of Stars",
            "artist": "The Piano Guys",
            "issues": [],
        }
        candidate = {
            "id": "123456789",
            "name": "A Sky Full of Stars",
            "artist": ["The Piano Guys"],
            "source": "netease",
            "url_id": "123456789",
            "pic_id": "cover123",
            "lyric_id": "123456789",
            "extra_data": {"is_available": True},
        }

        result = matcher.match_track(track, [candidate])

        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["confidence"], "high")
        self.assertEqual(result["candidate"]["id"], "123456789")

    def test_same_title_with_different_artist_requires_review(self):
        track = {"title": "Song", "artist": "Original Artist", "issues": []}
        candidate = {
            "id": "321",
            "name": "Song",
            "artist": ["Cover Artist"],
            "source": "netease",
        }

        result = matcher.match_track(track, [candidate])

        self.assertEqual(result["status"], "review")
        self.assertEqual(result["confidence"], "low")

    def test_missing_title_or_artist_is_not_auto_matched(self):
        result = matcher.match_track({"title": "", "artist": "", "issues": ["missing"]}, [])

        self.assertEqual(result["status"], "needs_metadata")
        self.assertIsNone(result["candidate"])

    def test_duplicate_title_artist_queries_are_deduplicated(self):
        tracks = [
            {"index": 1, "title": "晴天", "artist": "周杰伦"},
            {"index": 2, "title": " 晴天 ", "artist": "周杰伦"},
            {"index": 3, "title": "稻香", "artist": "周杰伦"},
        ]

        queries = matcher.build_search_queries(tracks)

        self.assertEqual(len(queries), 2)
        self.assertEqual(queries[0]["query"], "晴天 周杰伦")
        self.assertEqual(queries[0]["track_indices"], [1, 2])

    def test_punctuation_only_artist_remains_searchable(self):
        track = {"index": 1, "title": "All U Writers", "artist": "!!!", "issues": []}
        queries = matcher.build_search_queries([track])
        self.assertEqual(len(queries), 1)
        self.assertEqual(queries[0]["query"], "All U Writers !!!")
        candidate = {"id": "999", "name": "All U Writers", "artist": ["!!!"], "source": "netease"}
        result = matcher.match_track(track, [candidate])
        self.assertEqual(result["status"], "matched")
        rows = matcher.build_match_rows([track], [{"key": queries[0]["key"], "items": [candidate]}])
        self.assertEqual(rows[0]["status"], "matched")

    def test_search_javascript_uses_site_helpers_and_escapes_query(self):
        builder = getattr(matcher, "build_search_js", None)
        self.assertTrue(callable(builder), "build_search_js must use the live site signing helpers")
        query = '晴天\'); window.localStorage.clear();//'
        script = builder(query, "netease")
        self.assertIn("urlEncode", script)
        self.assertIn("crc32", script)
        self.assertIn("fetch(", script)
        self.assertNotIn("$.ajax", script)
        self.assertIn("window.__gdmSearch", script)
        self.assertIn("const requestId = ", script)
        self.assertIn("window.__gdmSearch[requestId]", script)
        self.assertNotIn("return await new Promise", script)
        self.assertIn("const query = " + json.dumps(query, ensure_ascii=True), script)

    def test_poll_search_request_waits_for_callback_and_cleans_page_state(self):
        poller = getattr(matcher, "poll_search_request", None)
        self.assertTrue(callable(poller), "poll_search_request must retrieve asynchronous page results")
        states = [
            {"state": "pending"},
            {"state": "done", "items": [{"id": "1", "name": "Song", "artist": ["Artist"], "source": "netease"}]},
        ]
        calls = []

        def eval_fn(target, script, timeout=30):
            calls.append(script)
            if "delete window.__gdmSearch" in script:
                return True
            return states.pop(0)

        items = poller("target-1", "req-1", timeout_seconds=5, eval_fn=eval_fn, sleep_fn=lambda _: None)
        self.assertEqual(items[0]["id"], "1")
        self.assertIn("delete window.__gdmSearch", calls[-1])

    def test_search_result_requires_success_and_an_item_list(self):
        parser = getattr(matcher, "parse_search_result", None)
        self.assertTrue(callable(parser), "parse_search_result must validate page responses")
        self.assertEqual(parser({"ok": True, "items": [{"id": "1"}]}), [{"id": "1"}])
        with self.assertRaisesRegex(RuntimeError, "search failed"):
            parser({"ok": False, "status": 429, "error": "timeout"})
        with self.assertRaisesRegex(RuntimeError, "item list"):
            parser({"ok": True, "items": {"id": "1"}})

    def test_run_search_queries_caches_and_deduplicates_requests(self):
        runner = getattr(matcher, "run_search_queries", None)
        self.assertTrue(callable(runner), "run_search_queries must cache and rate-limit queries")
        tracks = [
            {"index": 1, "title": "晴天", "artist": "周杰伦"},
            {"index": 2, "title": " 晴天 ", "artist": "周杰伦"},
            {"index": 3, "title": "稻香", "artist": "周杰伦"},
        ]
        calls = []
        progress = []

        def search_fn(query, source):
            calls.append((query, source))
            return [{"id": str(len(calls)), "name": query, "artist": ["周杰伦"], "source": source}]

        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp) / "responses.jsonl"
            first = matcher.run_search_queries(tracks, "netease", cache, search_fn, interval_seconds=0,
                                               progress_callback=lambda done, total, record: progress.append((done, total)))
            second = matcher.run_search_queries(tracks, "netease", cache, search_fn, interval_seconds=0)

        self.assertEqual(len(first), 2)
        self.assertEqual(len(second), 2)
        self.assertEqual(len(calls), 2)
        self.assertEqual(progress, [(1, 2), (2, 2)])

    def test_run_search_queries_retries_one_transient_error(self):
        import inspect
        runner = getattr(matcher, "run_search_queries", None)
        self.assertTrue(callable(runner))
        self.assertIn("max_retries", inspect.signature(runner).parameters)
        calls = []

        def search_fn(query, source):
            calls.append(query)
            if len(calls) == 1:
                raise TimeoutError("temporary timeout")
            return [{"id": "1", "name": query, "artist": ["Artist"], "source": source}]

        with tempfile.TemporaryDirectory() as temp:
            records = runner(
                [{"index": 1, "title": "Song", "artist": "Artist"}], "netease",
                Path(temp) / "responses.jsonl", search_fn, interval_seconds=0,
                max_retries=1, retry_delay_seconds=0,
            )
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(records), 1)

    def test_search_runner_exposes_progress_callback(self):
        import inspect
        runner = getattr(matcher, "run_search_queries", None)
        self.assertTrue(callable(runner), "run_search_queries must exist")
        self.assertIn("progress_callback", inspect.signature(runner).parameters)

    def test_load_inventory_validates_format_and_preserves_rows(self):
        loader = getattr(matcher, "load_inventory", None)
        self.assertTrue(callable(loader), "load_inventory must validate the existing scan file")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "inventory.json"
            path.write_text(json.dumps({"format": "gd-music-inventory-v1", "tracks": [{"index": 1, "title": "Song", "artist": "Artist"}]}), encoding="utf-8")
            self.assertEqual(loader(path)[0]["title"], "Song")
            path.write_text(json.dumps({"format": "wrong", "tracks": []}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "inventory format"):
                loader(path)

    def test_build_match_rows_preserves_duplicates_and_marks_missing_metadata(self):
        builder = getattr(matcher, "build_match_rows", None)
        self.assertTrue(callable(builder), "build_match_rows must report every inventory row")
        tracks = [
            {"index": 1, "file": "one.flac", "title": "晴天", "artist": "周杰伦", "issues": []},
            {"index": 2, "file": "copy.flac", "title": " 晴天 ", "artist": "周杰伦", "issues": []},
            {"index": 3, "file": "unknown.flac", "title": "", "artist": "", "issues": ["missing"]},
        ]
        query = matcher.build_search_queries(tracks)[0]
        candidate = {"id": "123", "name": "晴天", "artist": ["周杰伦"], "source": "netease", "extra_data": {"is_available": True}}
        rows = builder(tracks, [{"source": "netease", "key": query["key"], "items": [candidate]}])
        self.assertEqual(len(rows), 3)
        self.assertEqual([row["status"] for row in rows], ["matched", "matched", "needs_metadata"])
        self.assertEqual(rows[0]["candidate"]["id"], rows[1]["candidate"]["id"])

    def test_build_playlists_splits_matched_tracks_and_omits_review_rows(self):
        builder = getattr(matcher, "build_playlists", None)
        self.assertTrue(callable(builder), "build_playlists must produce importer JSON chunks")
        rows = [
            {"status": "matched", "candidate": {"id": str(i), "name": "Song", "artist": ["Artist"], "source": "netease"}}
            for i in range(442)
        ]
        rows.append({"status": "review", "candidate": {"id": "review", "name": "Review", "artist": ["Artist"], "source": "netease"}})
        playlists = builder(rows, base_name="Test", max_items=200)
        self.assertEqual([len(item["items"]) for item in playlists], [200, 200, 42])
        self.assertTrue(all(item["format"] == "gd-studio-match-v1" for item in playlists))

    def test_cdp_request_uses_the_proxy_form_body_contract(self):
        builder = getattr(matcher, "build_cdp_request", None)
        self.assertTrue(callable(builder), "build_cdp_request must follow the CDP proxy POST contract")
        request = builder("target-1", "document.title")
        self.assertEqual(request["url"], "http://127.0.0.1:3456/eval?target=target-1")
        self.assertEqual(request["body"], b"document.title")
        self.assertIn("application/x-www-form-urlencoded", request["headers"]["Content-Type"])

    def test_write_outputs_creates_review_table_and_import_chunks_without_overwrite(self):
        writer = getattr(matcher, "write_match_outputs", None)
        self.assertTrue(callable(writer), "write_match_outputs must create the review CSV and import JSON")
        rows = [
            {
                "index": i,
                "file": f"{i}.flac",
                "title": "Song",
                "artist": "Artist",
                "album": "Album",
                "issues": "",
                "status": "matched",
                "confidence": "high",
                "matched_name": "Song",
                "matched_artist": "Artist",
                "source": "netease",
                "id": str(i),
                "available": True,
                "candidate_count": 1,
                "reason": "exact",
                "candidate": {"id": str(i), "name": "Song", "artist": ["Artist"], "album": "Album", "source": "netease"},
            }
            for i in range(1, 443)
        ]
        with tempfile.TemporaryDirectory() as temp:
            paths = writer(rows, Path(temp))
            self.assertEqual(len(paths["playlists"]), 3)
            self.assertEqual([len(json.loads(p.read_text(encoding="utf-8"))["items"]) for p in paths["playlists"]], [200, 200, 42])
            with paths["csv"].open(encoding="utf-8-sig") as csv_file:
                self.assertEqual(sum(1 for _ in csv_file) - 1, 442)
            with self.assertRaises(FileExistsError):
                writer(rows, Path(temp))

    def test_full_match_falls_back_only_for_unmatched_tracks(self):
        runner = getattr(matcher, "run_full_match", None)
        self.assertTrue(callable(runner), "run_full_match must use source fallback conservatively")
        tracks = [
            {"index": 1, "title": "First", "artist": "Artist", "issues": []},
            {"index": 2, "title": "Second", "artist": "Artist", "issues": []},
            {"index": 3, "title": "", "artist": "", "issues": ["missing"]},
            {"index": 4, "title": "All U Writers", "artist": "!!!", "issues": []},
        ]
        calls = []
        progress = []

        def search_fn(query, source):
            calls.append((query, source))
            if query.startswith("First") and source == "netease":
                return [{"id": "1", "name": "First", "artist": ["Artist"], "source": source}]
            if query.startswith("Second") and source == "bilibili":
                return [{"id": "2", "name": "Second", "artist": ["Artist"], "source": source}]
            if query.startswith("All U Writers") and source == "netease":
                return [{"id": "4", "name": "All U Writers", "artist": ["!!!"], "source": source}]
            return []

        with tempfile.TemporaryDirectory() as temp:
            rows = runner(tracks, Path(temp) / "responses.jsonl", search_fn,
                          sources=("netease", "bilibili"), interval_seconds=0)

        self.assertEqual([row["status"] for row in rows], ["matched", "matched", "needs_metadata", "matched"])
        self.assertEqual(rows[1]["source"], "bilibili")
        self.assertEqual([source for _, source in calls], ["netease", "netease", "netease", "bilibili"])

    def test_run_match_builds_output_from_inventory_and_searcher(self):
        runner = getattr(matcher, "run_match", None)
        self.assertTrue(callable(runner), "run_match must connect inventory, search, and output stages")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            inventory = root / "inventory.json"
            inventory.write_text(json.dumps({"format": "gd-music-inventory-v1", "tracks": [
                {"index": 1, "file": "one.flac", "title": "Known", "artist": "Artist", "album": "", "issues": []}
            ]}), encoding="utf-8")
            output_dir = root / "output"
            output_dir.mkdir()
            result = runner(
                inventory, root / "cache" / "responses.jsonl", output_dir,
                lambda query, source: [{"id": "1", "name": "Known", "artist": ["Artist"], "source": source}],
                sources=("netease",), interval_seconds=0,
            )
            self.assertEqual(result["counts"]["matched"], 1)
            self.assertEqual(len(result["outputs"]["playlists"]), 1)

    def test_cli_parser_requires_target_and_defaults_to_safe_sources(self):
        parser_factory = getattr(matcher, "build_parser", None)
        self.assertTrue(callable(parser_factory), "build_parser must expose the matcher CLI")
        parser = parser_factory()
        args = parser.parse_args(["--target-id", "tab-1"])
        self.assertEqual(args.sources, "netease,migu,bilibili")
        self.assertEqual(args.interval, 7.0)

    def test_import_playlist_chunks_respect_200_item_limit(self):
        items = [{"id": str(i), "source": "netease"} for i in range(442)]

        chunks = matcher.chunk_items(items, max_items=200)

        self.assertEqual([len(chunk) for chunk in chunks], [200, 200, 42])
        self.assertEqual(sum(map(len, chunks)), 442)

    def test_playlist_items_keep_provider_ids_and_source(self):
        candidate = {
            "id": "10001",
            "name": "Song",
            "artist": ["Artist"],
            "album": "Album",
            "source": "netease",
            "url_id": "url-10001",
            "pic_id": "pic-10001",
            "lyric_id": "lyric-10001",
        }

        item = matcher.playlist_item(candidate)

        self.assertEqual(item["source"], "netease")
        self.assertEqual(item["id"], "10001")
        self.assertEqual(item["url_id"], "url-10001")
        self.assertEqual(item["pic_id"], "pic-10001")
        self.assertEqual(item["lyric_id"], "lyric-10001")


if __name__ == "__main__":
    unittest.main()
