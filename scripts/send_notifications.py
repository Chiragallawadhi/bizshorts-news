#!/usr/bin/env python3
"""Sends at most one news notification per language per run through Firebase Cloud Messaging.

Reads:  feeds.json (publisher feeds, optional), rewrites.json (AI-rewritten PIB stories)
Writes: sent.json (what was already sent)
Secret: FIREBASE_SERVICE_ACCOUNT (the service account JSON). Without it, nothing is sent.
"""
import datetime as dt
import email.utils
import html
import json
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
DAY_START, NIGHT_START = 7, 22          # IST hours
DAY_CAP, NIGHT_CAP = 8, 3               # per language
DAY_GAP_MIN, NIGHT_GAP_MIN = 100, 170   # spreads the alerts across the window
FEED_MAX_AGE_H, AI_MAX_AGE_H = 3, 12
CHANNEL_ID = "bizshorts_news"
MAX_FEED_BYTES = 3_000_000
# Indian business, startup and tech sources are alerted first; others fill the gaps.
PREFERRED = ("CNBC-TV18", "NDTV Profit", "ABP Live", "Inc42", "YourStory", "Gadgets 360", "Press Information Bureau")


def parse_date(text):
    text = (text or "").strip()
    if not text:
        return None
    text = re.sub(r"\bIST$", "+0530", text)
    try:
        d = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError):
        try:
            d = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    return d if d.tzinfo else None


def clean(text, limit=500):
    """Plain text from a feed field, cut at a word so the message stays under FCM's 4 KB."""
    text = re.sub(r"<[^>]+>", " ", html.unescape(text or ""))
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "..."


def title_key(title):
    return "".join(ch for ch in title.lower() if ch.isalnum() or "\u0900" <= ch <= "\u0dff")[:80]


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "BizShorts/1.0 (+https://bizshorts.co)"})
    with urllib.request.urlopen(req, timeout=10) as r:
        data = r.read(MAX_FEED_BYTES + 1)
    if len(data) > MAX_FEED_BYTES:
        raise ValueError("feed too large")
    return data


def parse_feed(xml_bytes, source, language):
    """Items from an RSS or Atom feed. Items without a date are skipped."""
    items = []
    for node in ET.fromstring(xml_bytes).iter():
        if node.tag.split("}")[-1] not in ("item", "entry"):
            continue
        title = link = date = image = summary = ""
        for child in node:
            name = child.tag.split("}")[-1]
            if name == "title":
                title = re.sub(r"<[^>]+>", "", child.text or "").strip()
            elif name in ("description", "summary"):
                summary = summary or clean(child.text)
            elif name == "link":
                link = link or (child.text or "").strip() or child.get("href", "")
            elif name in ("pubDate", "published", "updated", "date"):
                date = date or (child.text or "")
            elif name in ("enclosure", "content", "thumbnail"):
                url = child.get("url", "")
                kind = child.get("type", "") + child.get("medium", "")
                if url.startswith("https://") and (name == "thumbnail" or "image" in kind):
                    image = image or url
        published = parse_date(date)
        if title and link.startswith("http") and published:
            items.append({"url": link, "title": title, "source": source, "language": language,
                          "published": published, "image": image, "summary": summary, "ai": False})
    return items


def candidates(now):
    found = []
    for item in load_json("rewrites.json", {}).values():
        published = parse_date(item.get("publishedAt", ""))
        if published and dt.timedelta(0) <= now - published <= dt.timedelta(hours=AI_MAX_AGE_H):
            found.append({"url": item["url"], "title": item["headline"], "source": item.get("source", "PIB"),
                          "language": item.get("language", "en"), "published": published, "image": "",
                          "summary": clean(item.get("summary", ""), 900), "ai": True})
    feeds = load_json("feeds.json", [])
    failed = 0
    for feed in feeds:
        # PIB is sent only in its rewritten form, taken from rewrites.json above.
        if "pib.gov.in" in feed["url"]:
            continue
        try:
            items = parse_feed(fetch(feed["url"]), feed["source"], feed["language"])
            if not items:
                print(f"[Feed has no dated stories] {feed['source']}: {feed['url']}")
            for item in items:
                if dt.timedelta(0) <= now - item["published"] <= dt.timedelta(hours=FEED_MAX_AGE_H):
                    found.append(item)
        except Exception as e:  # one broken feed must not stop the rest
            failed += 1
            print(f"[Feed skipped] {feed['source']}: {type(e).__name__}")
    print(f"{len(found)} fresh stories; {len(feeds)} feeds listed, {failed} failed")
    return found


def window(now):
    """Start of the current window in IST, its cap and the minimum gap."""
    local = now.astimezone(IST)
    if DAY_START <= local.hour < NIGHT_START:
        return local.replace(hour=DAY_START, minute=0, second=0, microsecond=0), DAY_CAP, DAY_GAP_MIN
    start = local.replace(hour=NIGHT_START, minute=0, second=0, microsecond=0)
    if local.hour < DAY_START:
        start -= dt.timedelta(days=1)
    return start, NIGHT_CAP, NIGHT_GAP_MIN


def choose(found, sent, now):
    """At most one story per language, within the cap and gap."""
    start, cap, gap = window(now)
    used_urls = {s["url"] for s in sent}
    used_titles = {s["title_key"] for s in sent}
    picks = []
    for language in sorted({c["language"] for c in found}):
        history = sorted((s for s in sent if s["language"] == language), key=lambda s: s["at"])
        if sum(parse_date(s["at"]) >= start for s in history) >= cap:
            print(f"[{language}] limit of {cap} reached")
            continue
        if history and now - parse_date(history[-1]["at"]) < dt.timedelta(minutes=gap):
            print(f"[{language}] too soon after the last alert")
            continue
        fresh = [c for c in found if c["language"] == language
                 and c["url"] not in used_urls and title_key(c["title"]) not in used_titles]
        if not fresh:
            continue
        last_source = history[-1]["source"] if history else ""
        fresh.sort(key=lambda c: (c["source"] != last_source, c["source"].startswith(PREFERRED), c["published"]), reverse=True)
        picks.append(fresh[0])
    return picks


def build_message(story):
    body = ("AI summary · " if story["ai"] else "") + story["source"]
    notification = {"title": story["title"][:150], "body": body}
    if story["image"]:
        notification["image"] = story["image"]
    return {"message": {
        "topic": f"news_{story['language']}",
        "notification": notification,
        "data": {"url": story["url"], "title": story["title"][:150], "source": story["source"],
                 "language": story["language"], "summary": story["summary"], "imageUrl": story["image"],
                 "publishedAt": story["published"].isoformat(), "ai": "true" if story["ai"] else "false"},
        "android": {"priority": "HIGH", "ttl": "10800s", "notification": {"channel_id": CHANNEL_ID}},
    }}


def access_token(info):
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account
    creds = service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/firebase.messaging"])
    creds.refresh(Request())
    return creds.token


def send(message, project_id, token):
    req = urllib.request.Request(
        f"https://fcm.googleapis.com/v1/projects/{project_id}/messages:send",
        data=json.dumps(message).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        r.read()


def main():
    now = dt.datetime.now(dt.timezone.utc)
    sent = [s for s in load_json("sent.json", []) if now - parse_date(s["at"]) < dt.timedelta(days=7)]
    picks = choose(candidates(now), sent, now)
    if not picks:
        print("Nothing to send.")
        return 0
    secret = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "").strip()
    if os.environ.get("SEND", "true").lower() != "true" or not secret:
        for p in picks:
            print(f"[Practice run, not sent] {p['language']}: {p['title']} ({p['source']})")
        return 0
    info = json.loads(secret)
    token = access_token(info)
    ok = 0
    for p in picks:
        try:
            send(build_message(p), info["project_id"], token)
        except Exception as e:
            print(f"[Send failed] {p['language']}: {type(e).__name__} {getattr(e, 'code', '')}")
            continue
        ok += 1
        sent.append({"url": p["url"], "title_key": title_key(p["title"]), "language": p["language"],
                     "source": p["source"], "at": now.isoformat()})
        with open("sent.json", "w", encoding="utf-8") as f:
            json.dump(sent, f, ensure_ascii=False, indent=1)
        print(f"[Sent] {p['language']}: {p['title']} ({p['source']})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
