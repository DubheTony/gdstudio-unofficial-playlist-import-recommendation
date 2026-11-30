"""只读盘点本地歌曲，并生成可手动修改的多种子清单。

运行：python -I music_seeds.py scan --music-dir <音乐目录>
不修改音乐文件，也不会覆盖已存在的清单。
"""

from __future__ import annotations

import argparse
import json
import random
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

from mutagen import File as MutagenFile

AUDIO_EXTENSIONS = {".flac", ".mp3", ".m4a"}
PROJECT = Path(__file__).resolve().parent
ISRC_PATTERN = re.compile(r"^[A-Z]{2}[A-Z0-9]{3}\d{7}$")


def first_text(tags: object, *keys: str) -> str:
    if not tags:
        return ""
    for key in keys:
        value = tags.get(key)
        if value is None:
            continue
        if hasattr(value, "text"):
            value = value.text
        if isinstance(value, (list, tuple)):
            value = value[0] if value else ""
        if isinstance(value, bytes):
            value = value.decode("utf-8", "replace")
        value = str(value).strip()
        if value:
            return value
    return ""


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    return "".join(c for c in text if c.isalnum())


def scan_file(path: Path, root: Path, index: int) -> dict:
    row = {
        "index": index,
        "file": path.relative_to(root).as_posix(),
        "title": "",
        "artist": "",
        "album": "",
        "isrc": "",
        "duration_seconds": None,
        "issues": [],
    }
    try:
        audio = MutagenFile(path)
        if audio is None:
            raise ValueError("无法识别音频格式")
        tags = audio.tags
        row["title"] = first_text(tags, "title", "TIT2", "\xa9nam")
        row["artist"] = first_text(tags, "artist", "TPE1", "\xa9ART")
        row["album"] = first_text(tags, "album", "TALB", "\xa9alb")
        raw_isrc = first_text(tags, "isrc", "TSRC", "----:com.apple.iTunes:ISRC")
        raw_isrc = raw_isrc.upper().replace("-", "").replace(" ", "")
        if raw_isrc:
            if ISRC_PATTERN.fullmatch(raw_isrc):
                row["isrc"] = raw_isrc
            else:
                row["issues"].append("ISRC 格式不可信")
        if getattr(audio, "info", None) and getattr(audio.info, "length", None):
            row["duration_seconds"] = round(float(audio.info.length), 1)
    except Exception as exc:
        row["issues"].append(f"标签读取失败：{type(exc).__name__}: {exc}")

    if not row["title"] or not row["artist"]:
        row["issues"].append("缺少歌名或歌手")
    elif normalize(row["title"]) not in normalize(path.stem):
        row["issues"].append("文件名与标签歌名不一致，需试听核对")
    return row


def scan_music(root: Path) -> list[dict]:
    if not root.is_dir():
        raise ValueError(f"音乐目录不存在：{root}")
    paths = sorted(
        (p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS),
        key=lambda p: p.relative_to(root).as_posix().casefold(),
    )
    return [scan_file(path, root, i) for i, path in enumerate(paths, 1)]


def pick_candidates(rows: list[dict], limit: int, random_seed: int) -> list[dict]:
    groups: dict[str, list[dict]] = defaultdict(list)
    seen = set()
    for row in rows:
        if row["issues"] or not row["title"] or not row["artist"]:
            continue
        key = (normalize(row["title"]), normalize(row["artist"]))
        if key in seen:
            continue
        seen.add(key)
        groups[normalize(row["artist"])].append(row)
    rng = random.Random(random_seed)
    artists = list(groups)
    rng.shuffle(artists)
    for items in groups.values():
        rng.shuffle(items)
    # 第一轮每位歌手至多一首；第二轮才从歌手较多的组补齐。
    chosen = []
    for round_no in range(2):
        for artist in artists:
            if len(chosen) >= limit:
                return chosen
            if len(groups[artist]) > round_no:
                chosen.append(groups[artist][round_no])
    return chosen


def render_seeds(rows: list[dict]) -> str:
    lines = [
        "# 多首本地歌曲作为 Embeat 推荐起点（自动抽样，尚未确认这些歌代表你的喜好）",
        "# 每行：扫描编号 TAB 相对路径 TAB 歌名 TAB 歌手 TAB 专辑 TAB ISRC",
        "# 不选某首：删掉该行或在行首加 #。标签有误：只改本清单的歌名/歌手，不会修改音频文件。",
        "# 生成推荐前请亲自检查；至少保留 2 首。下次扫描不会覆盖你改过的文件。",
    ]
    for row in rows:
        fields = [str(row["index"]), row["file"], row["title"], row["artist"], row["album"], row["isrc"]]
        lines.append("\t".join(s.replace("\t", " ").replace("\n", " ") for s in fields))
    return "\n".join(lines) + "\n"


def run_scan(args: argparse.Namespace) -> None:
    inventory = args.inventory.resolve()
    seeds = args.seeds.resolve()
    if inventory == seeds:
        raise ValueError("曲库盘点和种子清单不能使用同一个路径")
    # 不覆盖用户编辑过的清单，也不生成一半就发现目标被占用。
    for target in (inventory, seeds):
        if target.exists():
            raise FileExistsError(f"已存在，未覆盖：{target}")
        if target.parent != PROJECT:
            raise ValueError("成品须放在当前项目根目录；请修改输出文件名，不要改输出目录")
    rows = scan_music(args.music_dir.resolve())
    chosen = pick_candidates(rows, args.limit, args.random_seed)
    data = {
        "format": "gd-music-inventory-v1",
        "music_root": str(args.music_dir.resolve()),
        "tracks": rows,
    }
    # 使用独占创建；如果目标被其他进程抢先创建，立即报错而非覆盖。
    with inventory.open("x", encoding="utf-8") as output:
        json.dump(data, output, ensure_ascii=False, indent=2)
        output.write("\n")
    try:
        with seeds.open("x", encoding="utf-8") as output:
            output.write(render_seeds(chosen))
    except Exception:
        inventory.unlink()  # 仅回滚本次新建的文件
        raise
    summary = {
        "audio_files": len(rows),
        "tagged_title_artist": sum(bool(r["title"] and r["artist"]) for r in rows),
        "needs_review": sum(bool(r["issues"]) for r in rows),
        "candidates": len(chosen),
        "inventory": str(inventory),
        "seeds": str(seeds),
    }
    print(json.dumps(summary, ensure_ascii=True))


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    scan = sub.add_parser("scan", help="只读扫描曲库并新建候选种子清单")
    scan.add_argument("--music-dir", type=Path, required=True, help="音乐文件目录")
    scan.add_argument("--inventory", type=Path, default=PROJECT / "曲库扫描.json")
    scan.add_argument("--seeds", type=Path, default=PROJECT / "种子清单.txt")
    scan.add_argument("--limit", type=int, default=30)
    scan.add_argument("--random-seed", type=int, default=20261117)
    return parser


if __name__ == "__main__":
    arguments = make_parser().parse_args()
    if arguments.limit < 2:
        raise SystemExit("至少选 2 首种子歌曲")
    run_scan(arguments)
