#!/usr/bin/env python3
"""Fetch TikTok / Instagram follower and YouTube subscriber counts and update the pills in index.html.

Each platform is best-effort: if a count can't be retrieved, that platform is
skipped and its existing value in index.html is left untouched.
"""
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

INDEX = Path(__file__).resolve().parent.parent / "index.html"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


REQUESTS = []  # every request made for the platform currently being fetched


def fetch(url):
    """GET a URL and record what came back, so failures can be diagnosed from the log."""
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
    entry = {"url": url, "status": None, "bytes": None, "type": None, "title": None, "snippet": None}
    REQUESTS.append(entry)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode("utf-8", "replace")
            entry.update(status=r.status, type=r.headers.get("Content-Type"))
    except urllib.error.HTTPError as e:
        entry.update(status=e.code, type=e.headers.get("Content-Type") if e.headers else None)
        raise
    title = re.search(r"<title[^>]*>(.*?)</title>", body, re.S | re.I)
    entry.update(
        bytes=len(body),
        title=" ".join(title.group(1).split())[:120] if title else None,
        snippet=" ".join(body[:300].split()),
    )
    return body


def print_requests(name, full):
    """Log each request made for a platform; with full=True include title and body start."""
    for e in REQUESTS:
        print(f"  [{name}] GET {e['url']} -> status={e['status']} bytes={e['bytes']} type={e['type']}")
        if full:
            print(f"  [{name}]   title: {e['title']!r}")
            print(f"  [{name}]   starts: {e['snippet']!r}")
    if not REQUESTS:
        print(f"  [{name}] (no requests were made)")


def tiktok(username):
    page = fetch(f"https://www.tiktok.com/@{username}")
    m = re.search(r'"followerCount":(\d+)', page)
    return int(m.group(1)) if m else None


def _parse_abbreviated(text):
    """'1.23K' -> 1230, '4M' -> 4000000, '950' -> 950."""
    mult = {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000}.get(text[-1].upper(), 1)
    return round(float(text.rstrip("KMBkmb").replace(",", "")) * mult)


def youtube(handle):
    """Read the (already abbreviated) subscriber count from the channel page."""
    page = fetch(f"https://www.youtube.com/@{handle}")
    m = re.search(r'"([\d.,]+[KMB]?) subscribers?\b', page)
    return _parse_abbreviated(m.group(1)) if m else None


LINKTREE = "https://linktr.ee/vinnybonbon"


def _find_instagram_link(node):
    """Walk the Linktree page data for the INSTAGRAM_PROFILE link."""
    if isinstance(node, dict):
        if node.get("type") == "INSTAGRAM_PROFILE" and node.get("context", {}).get("integrationId"):
            return node
        node = list(node.values())
    if isinstance(node, list):
        for v in node:
            found = _find_instagram_link(v)
            if found:
                return found
    return None


def instagram(_username):
    """Read the count Linktree shows for the Instagram link on linktr.ee/vinnybonbon."""
    page = fetch(LINKTREE)
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    if not m:
        print("Instagram: no page data found on Linktree page")
        return None
    data = json.loads(m.group(1))
    link = _find_instagram_link(data)
    uuid = data.get("props", {}).get("pageProps", {}).get("account", {}).get("uuid")
    if not link or not uuid:
        print("Instagram: Instagram link not found on Linktree page")
        return None
    qs = urllib.parse.urlencode({
        "instagramBusinessIntegrationId": link["context"]["integrationId"],
        "linkId": link["id"],
        "accountUuid": uuid,
    })
    resp = json.loads(fetch(f"https://linktr.ee/api/instagram-business/instagram-profile?{qs}"))
    count = resp.get("user", {}).get("followersCount")
    if not count:
        resp.pop("posts", None)
        print(f"Instagram: Linktree replied without a count: {json.dumps(resp)[:300]}")
        return None
    return int(count)


def abbreviate(n):
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M".replace(".0M", "M")
    if n >= 1_000:
        return f"{n / 1_000:.1f}K".replace(".0K", "K")
    return str(n)


def report(results):
    """Print a clear per-platform summary and add it to the Actions run summary."""
    lines = ["", "===== Results ====="]
    for name, ok, detail in results:
        lines.append(f"{'OK  ' if ok else 'FAIL'} {name}: {detail}")
    ok_n = sum(1 for _, ok, _ in results if ok)
    lines.append(f"{ok_n}/{len(results)} retrieved")
    print("\n".join(lines))
    for name, ok, detail in results:
        if not ok:
            print(f"::error title={name} count not retrieved::{detail}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        md = ["## Follower counts", "", "| Platform | Status | Detail |", "|---|---|---|"]
        for name, ok, detail in results:
            md.append(f"| {name} | {'✅ retrieved' if ok else '❌ failed'} | {detail} |")
        with open(summary, "a") as f:
            f.write("\n".join(md) + "\n")


def main():
    text = INDEX.read_text()
    new = text
    results = []  # (platform, succeeded, detail)
    for name, fn, user, var in [
        ("TikTok", tiktok, "spreadsheetnerd", "tiktokFollowers"),
        ("Instagram", instagram, "vinnyvinnybonbon", "instagramFollowers"),
        ("YouTube", youtube, "Vinny_Bee", "youtubeSubscribers"),
    ]:
        REQUESTS.clear()
        try:
            count = fn(user)
        except Exception as e:  # network error, block, etc.
            print(f"::group::{name} diagnostics (fetch failed)")
            print(f"{name}: fetch failed ({type(e).__name__}: {e}); skipping")
            print_requests(name, full=True)
            print("::endgroup::")
            results.append((name, False, f"fetch failed: {type(e).__name__}: {e}"))
            continue
        if not count:
            print(f"::group::{name} diagnostics (count not found)")
            print(f"{name}: count not found; skipping")
            print_requests(name, full=True)
            print("::endgroup::")
            results.append((name, False, "count not found in response; kept existing value"))
            continue
        label = abbreviate(count)
        print(f"{name}: {count} -> {label}")
        print_requests(name, full=False)
        new, n = re.subn(rf"(const {var} = ')[^']*(';)", rf"\g<1>{label}\g<2>", new)
        if n != 1:
            sys.exit(f"Could not find `const {var}` in index.html")
        results.append((name, True, f"{count} -> {label}"))
    if new != text:
        INDEX.write_text(new)
        print("index.html updated")
    else:
        print("No changes")
    report(results)
    failed = [name for name, ok, _ in results if not ok]
    if failed:
        # Counts that did load are already saved above; exit non-zero so the run shows as failed.
        sys.exit(f"Failed to read follower count for: {', '.join(failed)}")


if __name__ == "__main__":
    main()
