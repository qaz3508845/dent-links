#!/usr/bin/env python3
"""Update the latest-video card on the Dent link-in-bio page.

Primary source: YouTube RSS
  https://www.youtube.com/feeds/videos.xml?channel_id=UCClVLXcep5w0LqF4yz6ao0Q
Fallback: public channel /videos and /shorts pages (ytInitialData),
because the RSS feed has recently returned 503.
Upcoming / scheduled videos are skipped.

Usage:
  python3 scripts/update_latest.py [--dry-run] [--path index.html] [--source auto|rss|page]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html import escape
from pathlib import Path

CHANNEL_ID = "UCClVLXcep5w0LqF4yz6ao0Q"
RSS_URL = f"https://www.youtube.com/feeds/videos.xml?channel_id={CHANNEL_ID}"
THUMB_TMPL = "https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
WATCH_TMPL = (
    "https://www.youtube.com/watch?v={vid}"
    "&utm_source=dent_links&utm_medium=link_in_bio&utm_content=latest"
)
ATOM_NS = {
    "a": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
}
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
}
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
ITEM_KEYS = (
    "videoRenderer",
    "gridVideoRenderer",
    "compactVideoRenderer",
    "reelItemRenderer",
    "shortsLockupViewModel",
    "lockupViewModel",
)
RELATIVE_AGE_RE = re.compile(
    r"(\d+)\s*(秒前|秒鐘前|分鐘前|小時前|天前|週前|周前|星期前|個月前|月前|年前|"
    r"seconds? ago|minutes? ago|hours? ago|days? ago|weeks? ago|months? ago|years? ago)",
    re.I,
)
SERIES_TAG_RE = re.compile(r"【|】|AI\s*懶人包|Vibe\s*Coding", re.I)
EPISODE_NAME_RE = re.compile(r"（[上中下]）|EP\s*\d+", re.I)
BLOCK_RE = re.compile(
    r"<!--\s*LATEST_VIDEO_START.*?<!--\s*LATEST_VIDEO_END\s*-->",
    re.S,
)
CURRENT_ID_RE = re.compile(r"data-latest-id=\"([A-Za-z0-9_-]{11})\"")
CURRENT_TITLE_RE = re.compile(r"目前標題:\s*(.+)")


def err_label(exc: BaseException) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code}"
    return type(exc).__name__


def fetch_bytes(url: str, headers: dict | None = None, timeout: int = 30) -> bytes:
    req = urllib.request.Request(url, headers=headers or BROWSER_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def fetch_text(url: str) -> str:
    return fetch_bytes(url).decode("utf-8", errors="replace")


def parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    text = ts.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def display_title(full_title: str) -> str:
    """Pick a short card title from the official YouTube title."""
    full = re.sub(r"\s+", " ", (full_title or "").strip())
    if not full:
        return ""
    parts = [p.strip() for p in re.split(r"[｜|]", full) if p.strip()]
    kept = [p for p in parts if not SERIES_TAG_RE.search(p)]
    pool = kept or parts
    for p in pool:
        if EPISODE_NAME_RE.search(p) and len(p) <= 24:
            return p
    short = [p for p in pool if 2 <= len(p) <= 16]
    if short and (kept or len(parts) >= 2):
        return short[-1]
    chosen = pool[0]
    if len(chosen) > 28:
        chosen = chosen[:28].rstrip(" ，,、!?")
    return chosen


def fetch_rss() -> list[dict]:
    raw = fetch_bytes(RSS_URL, headers={"User-Agent": "Mozilla/5.0"})
    root = ET.fromstring(raw)
    items: list[dict] = []
    for e in root.findall("a:entry", ATOM_NS):
        vid_el = e.find("yt:videoId", ATOM_NS)
        title_el = e.find("a:title", ATOM_NS)
        pub_el = e.find("a:published", ATOM_NS)
        if vid_el is None or not vid_el.text or not VIDEO_ID_RE.match(vid_el.text):
            continue
        items.append({
            "id": vid_el.text,
            "full_title": title_el.text.strip() if title_el is not None and title_el.text else "",
            "published": parse_iso(pub_el.text if pub_el is not None else None),
        })
    if not items:
        raise ValueError("RSS had no public video entries")
    items.sort(key=lambda x: x["published"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return items


def extract_yt_initial(html: str) -> dict:
    marker = "var ytInitialData ="
    i = html.find(marker)
    if i < 0:
        i = html.find("ytInitialData =")
        if i < 0:
            raise ValueError("ytInitialData not found")
    i = html.find("{", i)
    if i < 0:
        raise ValueError("ytInitialData JSON not found")
    obj, _end = json.JSONDecoder().raw_decode(html[i:])
    if not isinstance(obj, dict):
        raise ValueError("ytInitialData is not an object")
    return obj


def text_of(node) -> str:
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, dict):
        if isinstance(node.get("simpleText"), str):
            return node["simpleText"]
        if isinstance(node.get("content"), str):
            return node["content"]
        if isinstance(node.get("runs"), list):
            return "".join(r.get("text", "") for r in node["runs"] if isinstance(r, dict))
    return ""


def deep_get(obj, path):
    cur = obj
    for key in path:
        if not isinstance(cur, dict) or key not in cur:
            return None
        cur = cur[key]
    return cur


def first_video_id(obj, limit: int = 80) -> str | None:
    stack = [obj]
    seen = 0
    while stack and seen < limit:
        x = stack.pop(0)
        seen += 1
        if isinstance(x, dict):
            for key in ("videoId", "contentId"):
                val = x.get(key)
                if isinstance(val, str) and VIDEO_ID_RE.match(val):
                    return val
            for key in ("reelWatchEndpoint", "watchEndpoint"):
                if key in x and isinstance(x[key], dict):
                    val = x[key].get("videoId")
                    if isinstance(val, str) and VIDEO_ID_RE.match(val):
                        return val
            for v in x.values():
                if isinstance(v, (dict, list)):
                    stack.append(v)
        elif isinstance(x, list):
            stack.extend(x)
    return None


def vid_from_entity(entity_id) -> str | None:
    if not isinstance(entity_id, str):
        return None
    m = re.search(r"([A-Za-z0-9_-]{11})$", entity_id)
    if m and VIDEO_ID_RE.match(m.group(1)):
        return m.group(1)
    return None


def is_upcoming(obj, limit: int = 400) -> bool:
    stack = [obj]
    seen = 0
    while stack and seen < limit:
        x = stack.pop()
        seen += 1
        if isinstance(x, dict):
            if "upcomingEventData" in x:
                return True
            style = x.get("style")
            if style in ("UPCOMING", "PREMIERE", "SCHEDULED"):
                return True
            label = text_of(x.get("badgeStyle") or x.get("text") or x.get("label") or "")
            if re.search(r"即將開始|即將直播|即將首播|已排定|Premieres|Scheduled|Upcoming", label):
                return True
            stack.extend(x.values())
        elif isinstance(x, list):
            stack.extend(x)
    return False


def title_from_accessibility(text: str) -> str:
    if not isinstance(text, str) or not text:
        return ""
    for sep in (" , 觀看次數", ", 觀看次數", ", views", " , views"):
        if sep in text:
            return text.split(sep, 1)[0].strip()
    for suffix in (" - 播放 Shorts", " - play Short"):
        if text.endswith(suffix):
            text = text[: -len(suffix)]
    return text.strip()


def parse_relative_age(text: str) -> float | None:
    if not text:
        return None
    if re.search(r"剛剛|just now", text, re.I):
        return 0.0
    m = RELATIVE_AGE_RE.search(text)
    if not m:
        return None
    n = int(m.group(1))
    unit = m.group(2).lower()
    minutes = 60
    hours = 3600
    days = 86400
    table = {
        "秒前": 1, "秒鐘前": 1, "second ago": 1, "seconds ago": 1,
        "分鐘前": minutes, "minute ago": minutes, "minutes ago": minutes,
        "小時前": hours, "hour ago": hours, "hours ago": hours,
        "天前": days, "day ago": days, "days ago": days,
        "週前": 7 * days, "周前": 7 * days, "星期前": 7 * days,
        "week ago": 7 * days, "weeks ago": 7 * days,
        "個月前": 30 * days, "月前": 30 * days,
        "month ago": 30 * days, "months ago": 30 * days,
        "年前": 365 * days, "year ago": 365 * days, "years ago": 365 * days,
    }
    factor = table.get(unit)
    if factor is None:
        return None
    return n * factor


def published_age(obj) -> float | None:
    stack = [obj]
    seen = 0
    while stack and seen < 200:
        x = stack.pop()
        seen += 1
        if isinstance(x, dict):
            if "publishedTimeText" in x:
                age = parse_relative_age(text_of(x.get("publishedTimeText")))
                if age is not None:
                    return age
            stack.extend(x.values())
        elif isinstance(x, list):
            stack.extend(x)
    return None


def parse_item(kind: str, obj: dict) -> dict | None:
    if not isinstance(obj, dict) or is_upcoming(obj):
        return None
    vid, title = None, ""
    if kind == "shortsLockupViewModel":
        vid = deep_get(obj, ["onTap", "innertubeCommand", "reelWatchEndpoint", "videoId"]) or \
            vid_from_entity(obj.get("entityId")) or first_video_id(obj.get("onTap"))
        title = text_of(deep_get(obj, ["overlayMetadata", "primaryText"])) or \
            title_from_accessibility(obj.get("accessibilityText") or "")
    elif kind == "lockupViewModel":
        cid = obj.get("contentId")
        vid = cid if isinstance(cid, str) and VIDEO_ID_RE.match(cid) else first_video_id(obj)
        title = text_of(deep_get(obj, ["metadata", "lockupMetadataViewModel", "title"])) or \
            text_of(obj.get("title"))
    else:
        vid = obj.get("videoId") or first_video_id(obj)
        title = text_of(obj.get("title")) or text_of(obj.get("headline"))
    if not isinstance(vid, str) or not VIDEO_ID_RE.match(vid):
        return None
    return {"id": vid, "full_title": title or "", "age": published_age(obj)}


def iter_items(obj):
    if isinstance(obj, dict):
        hit = False
        for k in ITEM_KEYS:
            if k in obj:
                parsed = parse_item(k, obj[k])
                if parsed:
                    yield parsed
                    hit = True
        if hit:
            return
        for v in obj.values():
            yield from iter_items(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from iter_items(v)


def selected_tab_content(data: dict):
    try:
        tabs = data["contents"]["twoColumnBrowseResultsRenderer"]["tabs"]
    except (KeyError, TypeError):
        return data
    for t in tabs:
        if not isinstance(t, dict):
            continue
        tr = t.get("tabRenderer") or t.get("expandableTabRenderer") or {}
        if tr.get("selected") and isinstance(tr.get("content"), (dict, list)):
            return tr["content"]
    for t in tabs:
        if not isinstance(t, dict):
            continue
        tr = t.get("tabRenderer") or t.get("expandableTabRenderer") or {}
        if isinstance(tr.get("content"), (dict, list)):
            return tr["content"]
    return data


def parse_channel_page(html: str) -> list[dict]:
    data = extract_yt_initial(html)
    items: list[dict] = []
    seen: set[str] = set()
    for item in iter_items(selected_tab_content(data)):
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        items.append(item)
    return items


def fetch_pages() -> list[dict]:
    base = f"https://www.youtube.com/channel/{CHANNEL_ID}"
    errors: list[str] = []
    merged: list[dict] = []
    seen: set[str] = set()
    for path in ("/videos", "/shorts"):
        try:
            html = fetch_text(base + path)
            items = parse_channel_page(html)
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError,
                ValueError, json.JSONDecodeError, UnicodeError) as e:
            errors.append(f"{path}: {err_label(e)}")
            continue
        for item in items:
            if item["id"] in seen:
                continue
            seen.add(item["id"])
            merged.append(item)
    if not merged:
        raise ValueError("page fallback failed" + (f" ({'; '.join(errors)})" if errors else ""))
    dated = [x for x in merged if x.get("age") is not None]
    if dated:
        dated.sort(key=lambda x: x["age"])
        # keep undated items after dated ones
        undated = [x for x in merged if x.get("age") is None]
        return dated + undated
    return merged


def newest_public(source: str) -> tuple[dict, str]:
    rss_error: BaseException | None = None
    if source in ("auto", "rss"):
        try:
            items = fetch_rss()
            item = items[0]
            item["title"] = display_title(item["full_title"])
            return item, "rss"
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError,
                ET.ParseError, ValueError) as e:
            if source == "rss":
                raise
            rss_error = e
    items = fetch_pages()
    item = items[0]
    item["title"] = display_title(item["full_title"])
    label = "page"
    if rss_error is not None:
        label = f"page (rss failed: {err_label(rss_error)})"
    return item, label


def render_block(vid: str, title: str) -> str:
    safe = escape(title, quote=True)
    thumb = THUMB_TMPL.format(vid=vid)
    href = WATCH_TMPL.format(vid=vid)
    return (
        "<!-- LATEST_VIDEO_START\n"
        "      最新影片：之後換片只改這一區 (id、縮圖、標題)\n"
        "      也可由 scripts/update_latest.py 自動改\n"
        f"      目前 id: {vid}\n"
        f"      目前標題: {title}\n"
        "      縮圖格式: https://i.ytimg.com/vi/<id>/hqdefault.jpg\n"
        "    -->\n"
        f"    <section class=\"latest\" aria-label=\"最新影片\" data-latest-id=\"{vid}\">\n"
        "      <div class=\"section-label\">最新影片</div>\n"
        f"      <a class=\"latest-card\" href=\"{href}\" target=\"_blank\" rel=\"noopener noreferrer\">\n"
        f"        <img class=\"latest-thumb\" src=\"{thumb}\" width=\"480\" height=\"160\" alt=\"{safe}\">\n"
        "        <div class=\"latest-meta\">\n"
        f"          <span class=\"label\">{safe}</span>\n"
        "          <span class=\"arrow\" aria-hidden=\"true\">↗</span>\n"
        "        </div>\n"
        "      </a>\n"
        "    </section>\n"
        "    <!-- LATEST_VIDEO_END -->"
    )


def read_current(html: str) -> tuple[str, str]:
    m = BLOCK_RE.search(html)
    if not m:
        raise ValueError("index.html is missing LATEST_VIDEO_START / LATEST_VIDEO_END markers")
    block = m.group(0)
    id_m = CURRENT_ID_RE.search(block)
    title_m = CURRENT_TITLE_RE.search(block)
    return (
        id_m.group(1) if id_m else "",
        title_m.group(1).strip() if title_m else "",
    )


def apply_update(html: str, vid: str, title: str) -> str:
    if not BLOCK_RE.search(html):
        raise ValueError("index.html is missing LATEST_VIDEO_START / LATEST_VIDEO_END markers")
    block = render_block(vid, title)
    # Callable replacement so a backslash in the title stays literal text.
    return BLOCK_RE.sub(lambda _m: block, html, count=1)


def default_index_path() -> Path:
    return Path(__file__).resolve().parent.parent / "index.html"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Update the latest-video card")
    parser.add_argument("--dry-run", action="store_true", help="Print the result, do not write")
    parser.add_argument("--path", type=Path, default=default_index_path(), help="Path to index.html")
    parser.add_argument("--source", choices=("auto", "rss", "page"), default="auto",
                        help="auto uses RSS first, then the channel page")
    args = parser.parse_args(argv)

    path: Path = args.path
    html = path.read_text(encoding="utf-8")
    current_id, current_title = read_current(html)
    item, source = newest_public(args.source)
    vid = item["id"]
    title = item["title"] or display_title(item["full_title"])
    if not title:
        raise ValueError(f"newest video {vid} has an empty title")

    changed = (vid != current_id) or (title != current_title)
    print(f"source: {source}")
    print(f"video_id: {vid}")
    print(f"title: {title}")
    print(f"full_title: {item.get('full_title', '')}")
    print(f"current_id: {current_id}")
    print(f"current_title: {current_title}")
    print(f"path: {path}")

    if not changed:
        print("status: unchanged")
        return 0

    new_html = apply_update(html, vid, title)
    if args.dry_run:
        print("status: would-update")
        return 0
    path.write_text(new_html, encoding="utf-8")
    print("status: updated")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"error: {err_label(exc)}: {exc}", file=sys.stderr)
        raise SystemExit(1)
