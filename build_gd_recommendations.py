"""用 GD 音乐台站内的 Embeat 接口，按本地曲库生成相似歌曲推荐。

只调用站点自带的 Embeat 相似歌曲接口，按种子逐首取回相似歌曲，
合并去重后排除本地已有的歌，输出可直接导入的本地歌单 JSON。
"""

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
import warnings
from pathlib import Path
from typing import Any

try:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        from zhconv import convert as _zh_convert
except ImportError:  # 只影响 build 的繁简比对，fetch 不需要
    _zh_convert = None

BASE = Path(__file__).resolve().parent
CDP = "http://127.0.0.1:3456"
INVENTORY = BASE / "曲库扫描.json"
MATCH_CSV = BASE / "GDStudio匹配明细.csv"
CACHE = BASE / "_临时" / "gd-recommend" / "responses.jsonl"
PLAYLIST_FORMAT = "gd-studio-match-v1"
SPOTIFY_ID = re.compile(r"^[A-Za-z0-9]{22}$")


def identity_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    if _zh_convert is not None:
        text = _zh_convert(text, "zh-cn")
    return "".join(char for char in text if char.isalnum())


def cdp_eval(target_id: str, javascript: str, timeout: float = 60.0) -> Any:
    url = CDP + "/eval?target=" + urllib.parse.quote(target_id, safe="")
    request = urllib.request.Request(
        url, data=javascript.encode("utf-8"), method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if "error" in payload:
        raise RuntimeError("CDP eval failed: " + str(payload["error"]))
    return payload.get("value")


def load_inventory(path: Path = INVENTORY) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data.get("tracks", [])


def load_seeds(path: Path = MATCH_CSV) -> list[dict]:
    seeds: dict[str, dict] = {}
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            if row.get("status") != "matched":
                continue
            seed_id = (row.get("id") or "").strip()
            name = (row.get("matched_name") or "").strip()
            artist = (row.get("matched_artist") or "").split(",")[0].strip()
            if not seed_id or not name or not artist:
                continue
            if seed_id in seeds:
                continue
            seeds[seed_id] = {
                "id": seed_id,
                "name": name,
                "artist": artist,
                "isrc": (row.get("isrc") or "").strip(),
                "source": (row.get("source") or "netease").strip(),
            }
    return list(seeds.values())


def build_search_js(seed: dict, count: int = 20) -> str:
    payload = json.dumps(
        {"name": seed["name"], "artist": seed["artist"], "id": seed["id"], "isrc": seed.get("isrc", "")},
        ensure_ascii=True,
    )
    source = json.dumps(seed.get("source") or "netease")
    return (
        "(async()=>{const b=urlEncode(JSON.stringify(" + payload + "));"
        "const r=await fetch(mkPlayer.api+\"?types=embeat_by_track&count=" + str(int(count)) +
        "&source=\"+" + source + "+\"&pages=1&name=\"+b+\"&s=\"+crc32(String(b)),"
        "{credentials:\"same-origin\",headers:{Accept:\"application/json\"}});"
        "if(!r.ok)return JSON.stringify({ok:false,status:r.status});"
        "const d=await r.json();return JSON.stringify({ok:true,items:Array.isArray(d)?d:[]});})()"
    )


class PermanentSeedError(RuntimeError):
    """这首种子被接口明确拒绝，重试也不会成功。"""


def fetch_one(target_id: str, seed: dict, count: int = 20) -> list[dict]:
    value = cdp_eval(target_id, build_search_js(seed, count))
    if not isinstance(value, str):
        raise RuntimeError("CDP 返回格式异常")
    data = json.loads(value)
    if not data.get("ok"):
        status = data.get("status")
        if status in (400, 404):
            raise PermanentSeedError(f"HTTP {status}")
        raise RuntimeError(f"EMBED 搜索失败: HTTP {status}")
    items = data.get("items")
    if not isinstance(items, list):
        raise RuntimeError("EMBED 返回列表格式异常")
    return items


def load_cache(path: Path = CACHE) -> dict[str, dict]:
    cache: dict[str, dict] = {}
    if not path.exists():
        return cache
    with path.open("r", encoding="utf-8") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            record = json.loads(line)
            if not isinstance(record, dict) or not record.get("seed_id"):
                raise ValueError(f"缓存第 {line_no} 行格式错误")
            cache[str(record["seed_id"])] = record
    return cache


def fetch_seeds(target_id: str, limit: int | None = None, interval: float = 7.0) -> int:
    seeds = load_seeds()
    cache = load_cache()
    pending = [seed for seed in seeds if seed["id"] not in cache]
    if limit is not None:
        pending = pending[:limit]
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    print(f"种子 {len(seeds)} 首，已缓存 {len(cache)} 首，本次待查 {len(pending)} 首", flush=True)
    with CACHE.open("a", encoding="utf-8") as stream:
        for index, seed in enumerate(pending, 1):
            started = time.monotonic()
            error = None
            try:
                items = fetch_one(target_id, seed)
            except PermanentSeedError as exc:
                items = []
                error = str(exc)
                print(f"种子被拒绝，跳过：{seed['name']} - {seed['artist']}（{error}）", flush=True)
            except Exception:
                time.sleep(12)
                items = fetch_one(target_id, seed)
            record = {
                "seed_id": seed["id"], "seed_name": seed["name"], "seed_artist": seed["artist"],
                "source": seed.get("source") or "netease", "items": items,
            }
            if error:
                record["error"] = error
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
            stream.flush()
            if index % 10 == 0 or index == 1 or index == len(pending):
                print(f"进度 {index}/{len(pending)}", flush=True)
            if index < len(pending):
                time.sleep(max(0.0, interval - (time.monotonic() - started)))
    return len(pending)


def _primary_artist(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return str(value[0]).strip() if value else ""
    parts = re.split(r"\s*(?:/|／|&|、|;|\||,|\bfeat\.?\b|\bft\.?\b)\s*", str(value or ""), flags=re.I)
    return parts[0].strip() if parts else ""


def _score(item: dict) -> float:
    extra = item.get("extra_data") or {}
    try:
        return float(extra.get("score") or 0)
    except (TypeError, ValueError):
        return 0.0


def build_outputs(output_dir: Path, max_per_playlist: int = 200, min_score: float = 0.5,
                  max_per_artist: int = 3, limit: int | None = None) -> dict:
    cache = load_cache()
    if not cache:
        raise RuntimeError("还没有缓存，先运行 fetch")
    if _zh_convert is None:
        raise RuntimeError("缺少 zhconv，无法正确比对繁体与简体歌名；先安装 zhconv 再 build")
    inventory = load_inventory()
    local = {
        (identity_text(t.get("title")), identity_text(_primary_artist(t.get("artist"))))
        for t in inventory
    }
    seeds = {
        (identity_text(record.get("seed_name")), identity_text(record.get("seed_artist")))
        for record in cache.values()
    }
    aggregated: dict[str, dict] = {}
    for record in cache.values():
        for item in record.get("items") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            artist = _primary_artist(item.get("artist"))
            score = _score(item)
            if not name or not artist or score < min_score:
                continue
            item_id = str(item.get("url_id") or item.get("id") or "").strip()
            if not SPOTIFY_ID.match(item_id):
                continue
            key = (identity_text(name), identity_text(artist))
            if key in local or key in seeds:
                continue
            entry = aggregated.setdefault(item_id, {
                "item": item, "name": name, "artist": artist, "score_sum": 0.0,
                "best_score": 0.0, "seed_count": 0, "seed_samples": [],
            })
            entry["score_sum"] += score
            entry["best_score"] = max(entry["best_score"], score)
            entry["seed_count"] += 1
            if len(entry["seed_samples"]) < 3:
                label = f"{record.get('seed_name')} - {record.get('seed_artist')}"
                if label not in entry["seed_samples"]:
                    entry["seed_samples"].append(label)
    ranked = sorted(
        aggregated.values(),
        key=lambda e: (e["score_sum"], e["seed_count"], e["best_score"]),
        reverse=True,
    )
    selected: list[dict] = []
    artist_counts: dict[str, int] = {}
    for entry in ranked:
        artist_key = identity_text(entry["artist"])
        if artist_counts.get(artist_key, 0) >= max_per_artist:
            continue
        artist_counts[artist_key] = artist_counts.get(artist_key, 0) + 1
        selected.append(entry)
    if limit is not None:
        selected = selected[:limit]
    output_dir.mkdir(parents=True, exist_ok=True)
    playlists = []
    chunks = [selected[i:i + max_per_playlist] for i in range(0, len(selected), max_per_playlist)]
    for number, chunk in enumerate(chunks, 1):
        items = []
        for entry in chunk:
            item = entry["item"]
            items.append({
                "id": str(item.get("url_id")),
                "name": entry["name"],
                "artist": item.get("artist") or [entry["artist"]],
                "album": item.get("album") or "",
                "source": "embeat",
                "url_id": str(item.get("url_id")),
                "pic_id": str(item.get("pic_id") or item.get("url_id")),
                "lyric_id": str(item.get("lyric_id") or item.get("url_id")),
                "isrc": str((item.get("extra_data") or {}).get("isrc") or ""),
                "extra_data": {
                    "score": entry["best_score"],
                    "popularity": (item.get("extra_data") or {}).get("popularity"),
                },
            })
        path = output_dir / f"推荐歌单_{number:02d}.json"
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump({"format": PLAYLIST_FORMAT, "name": f"根据曲库推荐 {number:02d}", "items": items},
                      stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        playlists.append(path)
    csv_path = output_dir / "推荐明细.csv"
    with csv_path.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["rank", "id", "name", "artist", "album", "seed_count", "score_sum", "best_score", "seeds"])
        for rank, entry in enumerate(selected, 1):
            item = entry["item"]
            writer.writerow([
                rank, item.get("url_id"), entry["name"], entry["artist"], item.get("album") or "",
                entry["seed_count"], round(entry["score_sum"], 3), round(entry["best_score"], 3),
                "; ".join(entry["seed_samples"]),
            ])
    return {
        "seeds": len(cache), "candidates": len(aggregated), "selected": len(selected),
        "playlists": [str(p) for p in playlists], "csv": str(csv_path),
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="按本地曲库调用 GD 站内 Embeat 生成推荐")
    sub = parser.add_subparsers(dest="command", required=True)
    fetch = sub.add_parser("fetch")
    fetch.add_argument("--target-id", required=True)
    fetch.add_argument("--limit", type=int, default=None)
    fetch.add_argument("--interval", type=float, default=7.0)
    build = sub.add_parser("build")
    build.add_argument("--output-dir", type=Path, default=BASE)
    build.add_argument("--max-per-playlist", type=int, default=200)
    build.add_argument("--min-score", type=float, default=0.5)
    build.add_argument("--max-per-artist", type=int, default=3)
    build.add_argument("--limit", type=int, default=None)
    sub.add_parser("status")
    args = parser.parse_args(argv)

    if args.command == "fetch":
        if args.interval < 6.0:
            parser.error("interval 不能小于 6 秒")
        count = fetch_seeds(args.target_id, args.limit, args.interval)
        print(f"完成 {count} 首", flush=True)
    elif args.command == "build":
        result = build_outputs(args.output_dir, args.max_per_playlist, args.min_score,
                               args.max_per_artist, args.limit)
        print(json.dumps(result, ensure_ascii=False))
    else:
        cache = load_cache()
        seeds = load_seeds()
        print(f"种子 {len(seeds)} 首，已缓存 {len(cache)} 首，剩余 {len(seeds) - len(cache)} 首")


if __name__ == "__main__":
    main()
