"""Match local track metadata against GD Studio API search results."""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
import uuid
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any


GD_STUDIO_SOURCES = {
    "netease", "migu", "kuwo", "tencent", "tidal", "qobuz", "joox",
    "bilibili", "apple", "ytmusic", "spotify", "embeat",
}
GD_MATCH_FORMAT = "gd-studio-match-v1"
INVENTORY_FORMAT = "gd-music-inventory-v1"


def load_inventory(path: Path) -> list[dict]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("format") != INVENTORY_FORMAT or not isinstance(data.get("tracks"), list):
        raise ValueError("inventory format is invalid")
    if any(not isinstance(track, dict) for track in data["tracks"]):
        raise ValueError("inventory tracks must be objects")
    return data["tracks"]


def normalize_match_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return "".join(char for char in text if char.isalnum())


def identity_text(value: Any) -> str:
    text = _collapse(unicodedata.normalize("NFKC", str(value or "")).casefold())
    normalized = normalize_match_text(text)
    return normalized or text


def _collapse(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _artist_parts(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        raw_parts = [str(part) for part in value if str(part).strip()]
    else:
        raw_parts = re.split(r"\s*(?:/|／|&|、|;|\||,|\bfeat\.?\b|\bft\.?\b)\s*", str(value or ""), flags=re.I)
    return [identity_text(part) for part in raw_parts if identity_text(part)]


def build_search_queries(tracks: list[dict]) -> list[dict]:
    """Deduplicate title+artist searches while retaining all inventory row indices."""
    queries: dict[tuple[str, str], dict] = {}
    for row in tracks:
        title = _collapse(row.get("title"))
        artist = _collapse(row.get("artist"))
        title_key = identity_text(title)
        artist_key = identity_text(artist)
        if not title_key or not artist_key:
            continue
        key = (title_key, artist_key)
        if key not in queries:
            queries[key] = {
                "key": "\t".join(key),
                "query": f"{title} {artist}",
                "track_indices": [],
            }
        if row.get("index") not in queries[key]["track_indices"]:
            queries[key]["track_indices"].append(row.get("index"))
    return list(queries.values())


def build_search_js(query: str, source: str, count: int = 20, request_id: str | None = None) -> str:
    """Start a page-context API request and save its result under a temporary page key."""
    source = str(source or "").strip().lower()
    if source not in GD_STUDIO_SOURCES:
        raise ValueError(f"不支持的音乐源：{source}")
    if not 1 <= int(count) <= 20:
        raise ValueError("每次搜索 count 须在 1～20 之间")
    request_id = request_id or uuid.uuid4().hex
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", request_id):
        raise ValueError("invalid page request ID")
    query_js = json.dumps(str(query), ensure_ascii=True)
    source_js = json.dumps(source, ensure_ascii=True)
    request_js = json.dumps(request_id, ensure_ascii=True)
    return (
        "(()=>{"
        "const requestId = " + request_js + ";"
        "window.__gdmSearch=window.__gdmSearch||{};"
        "window.__gdmSearch[requestId]={state:\"pending\"};"
        "if(typeof urlEncode!==\"function\"||typeof crc32!==\"function\"||!$||!mkPlayer){"
        "window.__gdmSearch[requestId]={state:\"error\",error:\"GD Studio 页面尚未就绪\"};return requestId;}"
        f"const query = {query_js};const source = {source_js};"
        "if(typeof sourceNode===\"function\")sourceNode(source);"
        "const encoded=urlEncode(query);"
        f"const data=\"types=search&count={int(count)}&source=\"+source+"
        "\"&pages=1&name=\"+encoded+\"&s=\"+crc32(String(encoded));"
        "const controller=new AbortController();const timer=setTimeout(()=>controller.abort(),15000);"
        "fetch(mkPlayer.api+\"?\"+data,{credentials:\"same-origin\",headers:{Accept:\"application/json\"},signal:controller.signal})"
        ".then(response=>{if(!response.ok)throw new Error(\"HTTP \"+response.status);return response.json();})"
        ".then(items=>{clearTimeout(timer);const results=Array.isArray(items)?items.map(item=>{const extra=item.extra_data||{};return {"
        "id:item.id,name:item.name,artist:item.artist,album:item.album,source:item.source||source,"
        "url_id:item.url_id,pic_id:item.pic_id,lyric_id:item.lyric_id,isrc:item.isrc,"
        "extra_data:{name_alias:extra.name_alias||[],artist_alias:extra.artist_alias||[],"
        "duration:extra.duration,is_available:extra.is_available,release_date:extra.release_date}};}):[];"
        "window.__gdmSearch[requestId]={state:\"done\",items:results};})"
        ".catch(error=>{clearTimeout(timer);window.__gdmSearch[requestId]={state:\"error\","
        "error:String(error&&error.message||error).slice(0,200)};});return requestId;})()"
    )


def parse_search_result(value: Any) -> list[dict]:
    if not isinstance(value, dict) or value.get("ok") is not True:
        detail = value if isinstance(value, dict) else {"value": value}
        raise RuntimeError(f"GD Studio search failed: {detail}")
    items = value.get("items")
    if not isinstance(items, list):
        raise RuntimeError("GD Studio response item list is invalid")
    return items


def build_cdp_request(target_id: str, javascript: str) -> dict:
    target_id = str(target_id)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", target_id):
        raise ValueError("invalid CDP target ID")
    return {
        "url": "http://127.0.0.1:3456/eval?target=" + urllib.parse.quote(target_id, safe=""),
        "body": str(javascript).encode("utf-8"),
        "headers": {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
    }


def cdp_eval(target_id: str, javascript: str, timeout: int = 30) -> Any:
    built = build_cdp_request(target_id, javascript)
    request = urllib.request.Request(
        built["url"],
        data=built["body"],
        headers=built["headers"],
        method="POST",
    )
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise RuntimeError(f"CDP eval request failed: {type(exc).__name__}: {exc}") from exc
    if not isinstance(payload, dict) or "value" not in payload:
        raise RuntimeError(f"CDP eval returned an invalid envelope: {payload}")
    if payload.get("error"):
        raise RuntimeError(f"CDP eval failed: {payload['error']}")
    return payload["value"]


def poll_search_request(
    target_id: str,
    request_id: str,
    timeout_seconds: float = 25.0,
    eval_fn=cdp_eval,
    sleep_fn=time.sleep,
) -> list[dict]:
    request_js = json.dumps(str(request_id), ensure_ascii=True)
    poll_js = "(()=>window.__gdmSearch&&window.__gdmSearch[" + request_js + "]||null)()"
    cleanup_js = "(()=>{if(window.__gdmSearch)delete window.__gdmSearch[" + request_js + "];return true})()"
    deadline = time.monotonic() + timeout_seconds
    try:
        while True:
            state = eval_fn(target_id, poll_js, timeout=10)
            if isinstance(state, dict) and state.get("state") == "done":
                return parse_search_result({"ok": True, "items": state.get("items")})
            if isinstance(state, dict) and state.get("state") == "error":
                raise RuntimeError(f"GD Studio API error ({state.get('status')}): {state.get('message') or state.get('error')}")
            if time.monotonic() >= deadline:
                raise TimeoutError(f"GD Studio search timed out for request {request_id}")
            sleep_fn(0.35)
    finally:
        try:
            eval_fn(target_id, cleanup_js, timeout=5)
        except Exception:
            pass


def search_page(target_id: str, query: str, source: str = "netease", count: int = 20, timeout: float = 25.0) -> list[dict]:
    request_id = uuid.uuid4().hex
    started = cdp_eval(target_id, build_search_js(query, source, count, request_id), timeout=10)
    if started != request_id:
        raise RuntimeError(f"GD Studio search did not start: {started}")
    return poll_search_request(target_id, request_id, timeout_seconds=timeout)


def load_search_cache(cache_path: Path) -> dict[tuple[str, str], dict]:
    cache: dict[tuple[str, str], dict] = {}
    if not cache_path.exists():
        return cache
    with cache_path.open("r", encoding="utf-8") as source_file:
        for line_no, line in enumerate(source_file, 1):
            if not line.strip():
                continue
            record = json.loads(line)
            if not isinstance(record, dict) or not record.get("source") or not record.get("key"):
                raise ValueError(f"搜索缓存第 {line_no} 行格式错误")
            cache[(str(record["source"]), str(record["key"]))] = record
    return cache


def run_search_queries(
    tracks: list[dict],
    source: str,
    cache_path: Path,
    search_fn,
    interval_seconds: float = 7.0,
    progress_callback=None,
    max_retries: int = 1,
    retry_delay_seconds: float = 12.0,
) -> list[dict]:
    source = str(source or "").strip().lower()
    if source not in GD_STUDIO_SOURCES:
        raise ValueError(f"不支持的音乐源：{source}")
    cache_path = Path(cache_path)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache = load_search_cache(cache_path)
    queries = build_search_queries(tracks)
    pending = [q for q in queries if (source, q["key"]) not in cache]
    with cache_path.open("a", encoding="utf-8") as output:
        for index, query in enumerate(pending):
            started = time.monotonic()
            items = None
            for attempt in range(max_retries + 1):
                try:
                    items = search_fn(query["query"], source)
                    break
                except Exception as exc:
                    message = str(exc).lower()
                    permanent = "429" in message or "invalid request" in message
                    if permanent or attempt >= max_retries:
                        raise
                    time.sleep(retry_delay_seconds * (attempt + 1))
            if not isinstance(items, list):
                raise RuntimeError("search_fn must return a list of API candidates")
            record = {
                "source": source,
                "key": query["key"],
                "query": query["query"],
                "track_indices": query["track_indices"],
                "items": items,
            }
            output.write(json.dumps(record, ensure_ascii=False) + "\n")
            output.flush()
            cache[(source, query["key"])] = record
            if progress_callback is not None:
                progress_callback(index + 1, len(pending), record)
            if index + 1 < len(pending):
                time.sleep(max(0.0, interval_seconds - (time.monotonic() - started)))
    return [record for (cached_source, _), record in cache.items() if cached_source == source]


def run_full_match(
    tracks: list[dict],
    cache_path: Path,
    search_fn,
    sources: tuple[str, ...] = ("netease", "migu", "bilibili"),
    interval_seconds: float = 7.0,
    progress_callback=None,
) -> list[dict]:
    """Search the primary source first, then fall back only for unmatched/unavailable rows."""
    cache_path = Path(cache_path)
    rows = build_match_rows(tracks, list(load_search_cache(cache_path).values()))
    for source in sources:
        pending = [
            track for track, row in zip(tracks, rows)
            if row["status"] in {"unmatched", "unavailable"}
            and identity_text(track.get("title"))
            and identity_text(track.get("artist"))
        ]
        if not pending:
            break
        def on_progress(done, total, record):
            if progress_callback is not None:
                progress_callback(source, done, total, record)
        run_search_queries(pending, source, cache_path, search_fn, interval_seconds=interval_seconds,
                           progress_callback=on_progress if progress_callback is not None else None)
        rows = build_match_rows(tracks, list(load_search_cache(cache_path).values()))
    return rows


def _candidate_artists(candidate: dict) -> tuple[set[str], set[str]]:
    extra = candidate.get("extra_data") or {}
    values = candidate.get("artist") or []
    if not isinstance(values, (list, tuple)):
        values = [values]
    aliases = extra.get("artist_alias") or []
    if not isinstance(aliases, (list, tuple)):
        aliases = [aliases]
    full = {identity_text(v) for v in [*values, *aliases] if identity_text(v)}
    parts: set[str] = set()
    for value in [*values, *aliases]:
        parts.update(_artist_parts(value))
    return full, parts


def _candidate_titles(candidate: dict) -> set[str]:
    extra = candidate.get("extra_data") or {}
    aliases = extra.get("name_alias") or []
    if not isinstance(aliases, (list, tuple)):
        aliases = [aliases]
    return {identity_text(v) for v in [candidate.get("name", ""), *aliases] if identity_text(v)}


def match_track(track: dict, candidates: list[dict]) -> dict:
    """Classify a row conservatively; ambiguous versions are never auto-selected."""
    title = _collapse(track.get("title"))
    artist = _collapse(track.get("artist"))
    if not identity_text(title) or not identity_text(artist):
        return {"status": "needs_metadata", "confidence": "none", "candidate": None,
                "candidate_count": 0, "reason": "本地缺少歌名或歌手"}
    if not candidates:
        return {"status": "unmatched", "confidence": "none", "candidate": None,
                "candidate_count": 0, "reason": "GD Studio 未返回候选"}

    local_title = identity_text(title)
    local_artists = set(_artist_parts(artist))
    if not local_artists:
        local_artists = {identity_text(artist)}
    unique: dict[tuple[str, str], dict] = {}
    for candidate in candidates:
        if not isinstance(candidate, dict) or not candidate.get("id") or not candidate.get("name"):
            continue
        source = str(candidate.get("source") or "").strip().lower()
        if source not in GD_STUDIO_SOURCES:
            continue
        key = (source, str(candidate.get("id")))
        unique.setdefault(key, candidate)
    candidates = list(unique.values())
    if not candidates:
        return {"status": "unmatched", "confidence": "none", "candidate": None,
                "candidate_count": 0, "reason": "候选记录缺少有效来源或曲目 ID"}

    ranked = []
    exact_available = []
    for candidate in candidates:
        title_values = _candidate_titles(candidate)
        title_score = max((SequenceMatcher(None, local_title, name).ratio() for name in title_values), default=0.0)
        title_exact = local_title in title_values
        artist_full, artist_parts = _candidate_artists(candidate)
        artist_exact = any(part in artist_full for part in local_artists)
        artist_partial = bool(local_artists & artist_parts)
        artist_score = 1.0 if artist_exact else (0.72 if artist_partial else 0.0)
        score = 0.68 * title_score + 0.32 * artist_score
        extra = candidate.get("extra_data") or {}
        available = extra.get("is_available") is not False
        ranked.append((score, title_score, artist_exact, artist_partial, available, candidate))
        if title_exact and artist_exact and available:
            exact_available.append(candidate)

    ranked.sort(key=lambda item: (item[0], item[1], item[2], item[4]), reverse=True)
    best = ranked[0]
    best_candidate = best[5]
    has_local_issues = bool(track.get("issues"))
    if len(exact_available) == 1 and not has_local_issues:
        return {"status": "matched", "confidence": "high", "candidate": exact_available[0],
                "candidate_count": len(candidates), "reason": "歌名和歌手精确匹配"}
    if len(exact_available) > 1:
        return {"status": "review", "confidence": "medium", "candidate": best_candidate,
                "candidate_count": len(candidates), "reason": "存在多个同名同歌手版本"}
    if has_local_issues and best[1] >= 0.9 and (best[2] or best[3]):
        return {"status": "review", "confidence": "medium", "candidate": best_candidate,
                "candidate_count": len(candidates), "reason": "本地标签标记需核对"}
    if best[1] >= 0.85 and (best[2] or best[3]):
        return {"status": "review", "confidence": "medium", "candidate": best_candidate,
                "candidate_count": len(candidates), "reason": "近似匹配，需核对版本或歌手"}
    if best[1] == 1.0 and not best[4]:
        return {"status": "unavailable", "confidence": "low", "candidate": best_candidate,
                "candidate_count": len(candidates), "reason": "候选曲目当前标记为不可用"}
    if best[0] >= 0.55:
        return {"status": "review", "confidence": "low", "candidate": best_candidate,
                "candidate_count": len(candidates), "reason": "候选相似度不足以自动确认"}
    return {"status": "unmatched", "confidence": "none", "candidate": best_candidate,
            "candidate_count": len(candidates), "reason": "没有足够相似的曲目"}


def build_match_rows(tracks: list[dict], response_records: list[dict]) -> list[dict]:
    responses: dict[str, list[dict]] = {}
    for record in response_records:
        key = str(record.get("key") or "")
        items = record.get("items")
        if key and isinstance(items, list):
            responses.setdefault(key, []).extend(items)
    rows = []
    for track in tracks:
        title = _collapse(track.get("title"))
        artist = _collapse(track.get("artist"))
        key = "\t".join((identity_text(title), identity_text(artist)))
        result = match_track(track, responses.get(key, []))
        candidate = result.get("candidate") or {}
        matched_artist = candidate.get("artist") or ""
        if isinstance(matched_artist, (list, tuple)):
            matched_artist = ", ".join(str(value) for value in matched_artist)
        rows.append({
            "index": track.get("index"),
            "file": track.get("file", ""),
            "title": track.get("title", ""),
            "artist": track.get("artist", ""),
            "album": track.get("album", ""),
            "issues": "; ".join(str(value) for value in track.get("issues", [])),
            "status": result["status"],
            "confidence": result["confidence"],
            "matched_name": candidate.get("name", ""),
            "matched_artist": matched_artist,
            "source": candidate.get("source", ""),
            "id": candidate.get("id", ""),
            "available": (candidate.get("extra_data") or {}).get("is_available", ""),
            "candidate_count": result["candidate_count"],
            "reason": result["reason"],
            "candidate": candidate or None,
        })
    return rows


def build_playlists(match_rows: list[dict], base_name: str = "本地音乐匹配", max_items: int = 200) -> list[dict]:
    items = []
    seen = set()
    for row in match_rows:
        candidate = row.get("candidate")
        if row.get("status") != "matched" or not isinstance(candidate, dict):
            continue
        item = playlist_item(candidate)
        key = item["source"] + ":" + item["id"]
        if key in seen:
            continue
        seen.add(key)
        items.append(item)
    chunks = chunk_items(items, max_items=max_items)
    total = len(chunks)
    return [
        {"format": GD_MATCH_FORMAT,
         "name": f"{base_name} {index + 1:02d}" if total > 1 else base_name,
         "items": chunk}
        for index, chunk in enumerate(chunks)
    ]


def playlist_item(candidate: dict) -> dict:
    """Keep GD Studio provider identifiers; resolve the stream URL at playback time."""
    source = str(candidate.get("source") or "").strip().lower()
    if source not in GD_STUDIO_SOURCES:
        raise ValueError(f"不支持的音乐源：{source}")
    item_id = str(candidate.get("id") or "").strip()
    if not item_id:
        raise ValueError("GD Studio 候选缺少曲目 ID")
    item = {
        "id": item_id,
        "name": str(candidate.get("name") or "").strip(),
        "artist": candidate.get("artist") or "",
        "album": str(candidate.get("album") or "").strip(),
        "source": source,
        "url_id": str(candidate.get("url_id") or item_id),
        "pic_id": str(candidate.get("pic_id") or item_id),
        "lyric_id": str(candidate.get("lyric_id") or item_id),
        "isrc": str(candidate.get("isrc") or ""),
    }
    extra = candidate.get("extra_data")
    if isinstance(extra, dict):
        safe_extra = {}
        duration = extra.get("duration")
        if isinstance(duration, (int, float)) and 0 < duration <= 86400:
            safe_extra["duration"] = duration
        if isinstance(extra.get("is_available"), bool):
            safe_extra["is_available"] = extra["is_available"]
        if isinstance(extra.get("release_date"), str):
            safe_extra["release_date"] = extra["release_date"][:32]
        if safe_extra:
            item["extra_data"] = safe_extra
    return item


def chunk_items(items: list[dict], max_items: int = 200) -> list[list[dict]]:
    if max_items < 1:
        raise ValueError("max_items must be positive")
    return [items[i:i + max_items] for i in range(0, len(items), max_items)]


def write_match_outputs(match_rows: list[dict], output_dir: Path) -> dict:
    output_dir = Path(output_dir)
    if not output_dir.is_dir():
        raise ValueError(f"output directory does not exist: {output_dir}")
    csv_path = output_dir / "GDStudio匹配明细.csv"
    playlists = build_playlists(match_rows, base_name="本地音乐匹配", max_items=200)
    json_paths = [output_dir / f"GDStudio歌单_{index:02d}.json" for index in range(1, len(playlists) + 1)]
    targets = [csv_path, *json_paths]
    existing = [path for path in targets if path.exists()]
    if existing:
        raise FileExistsError(f"输出已存在，未覆盖：{existing[0]}")

    columns = [
        "index", "file", "title", "artist", "album", "issues", "status", "confidence",
        "matched_name", "matched_artist", "source", "id", "available", "candidate_count", "reason",
    ]
    created = []
    try:
        with csv_path.open("x", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(match_rows)
        created.append(csv_path)
        for path, playlist in zip(json_paths, playlists):
            with path.open("x", encoding="utf-8", newline="\n") as stream:
                json.dump(playlist, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
            created.append(path)
    except Exception:
        for path in created:
            path.unlink(missing_ok=True)
        raise
    return {"csv": csv_path, "playlists": json_paths, "matched_items": sum(len(x["items"]) for x in playlists)}


def run_match(
    inventory_path: Path,
    cache_path: Path,
    output_dir: Path,
    search_fn,
    sources: tuple[str, ...] = ("netease", "migu", "bilibili"),
    interval_seconds: float = 7.0,
    progress_callback=None,
) -> dict:
    tracks = load_inventory(inventory_path)
    output_dir = Path(output_dir)
    if not output_dir.is_dir():
        raise ValueError(f"output directory does not exist: {output_dir}")
    if (output_dir / "GDStudio匹配明细.csv").exists() or any(output_dir.glob("GDStudio歌单_*.json")):
        raise FileExistsError("GD Studio 匹配输出已存在；为防覆盖，未开始查询")
    rows = run_full_match(
        tracks, cache_path, search_fn, sources=sources,
        interval_seconds=interval_seconds, progress_callback=progress_callback,
    )
    outputs = write_match_outputs(rows, output_dir)
    counts = {status: sum(row["status"] == status for row in rows)
              for status in sorted({row["status"] for row in rows})}
    return {
        "requested_tracks": len(tracks),
        "unique_searches": len(build_search_queries(tracks)),
        "counts": counts,
        "outputs": outputs,
        "rows": rows,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Match local track metadata using the live GD Studio page API.")
    parser.add_argument("--target-id", required=True, help="Existing authorized GD Studio CDP tab target ID")
    parser.add_argument("--inventory", type=Path, default=Path(__file__).resolve().parent / "曲库扫描.json")
    parser.add_argument("--cache", type=Path, default=Path(__file__).resolve().parent / "_临时" / "gdstudio-match" / "responses.jsonl")
    parser.add_argument("--output-dir", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--sources", default="netease,migu,bilibili", help="Ordered provider fallback list")
    parser.add_argument("--interval", type=float, default=7.0, help="Seconds between requests; keep >= 6.0 for the reported API limit")
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.interval < 6.0:
        parser.error("interval must be at least 6 seconds")
    sources = tuple(value.strip().lower() for value in args.sources.split(",") if value.strip())
    if not sources:
        parser.error("at least one source is required")
    def progress(source, done, total, _record):
        if done == 1 or done % 10 == 0 or done == total:
            print(f"{source}: {done}/{total} queries", file=sys.stderr, flush=True)
    result = run_match(
        args.inventory, args.cache, args.output_dir,
        search_fn=lambda query, source: search_page(args.target_id, query, source),
        sources=sources, interval_seconds=args.interval, progress_callback=progress,
    )
    print(json.dumps({
        "requested_tracks": result["requested_tracks"],
        "unique_searches": result["unique_searches"],
        "counts": result["counts"],
        "matched_items": result["outputs"]["matched_items"],
        "csv": str(result["outputs"]["csv"]),
        "playlists": [str(path) for path in result["outputs"]["playlists"]],
    }, ensure_ascii=True))


if __name__ == "__main__":
    main()
