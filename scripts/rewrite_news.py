#!/usr/bin/env python3
"""
Fetches approved BizShorts news sources (PIB English, PIB Hindi, Global Voices),
generates short grounded curiosity headlines and 65-72 word summaries using
gemini-3.5-flash-lite (via GEMINI_API_KEY env var), validates every output
against the source text, keeps 7 days of entries, and writes rewrites.json
keyed by article URL.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Dict, List, Optional, Set, Tuple

# ---------------------------------------------------------------------------
# 1. Single approved-source list (ONLY these sources are ever rewritten)
# ---------------------------------------------------------------------------
APPROVED_SOURCES = [
    {
        "id": "pib_english",
        "name": "Press Information Bureau (PIB)",
        "language": "en",
        "feed_url": "https://www.pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Regid=3&reg=3",
        "kind": "pib",
        "max_items": 20,
    },
    {
        "id": "pib_hindi",
        "name": "Press Information Bureau (PIB)",
        "language": "hi",
        "feed_url": "https://www.pib.gov.in/RssMain.aspx?ModId=6&Lang=2&Regid=3&reg=48",
        "kind": "pib",
        "max_items": 20,
    },
    {
        "id": "global_voices_business",
        "name": "Global Voices",
        "language": "en",
        "feed_url": "https://globalvoices.org/-/topics/economics-business/feed/",
        "kind": "global_voices",
        "max_items": 15,
    },
    {
        "id": "global_voices_tech",
        "name": "Global Voices",
        "language": "en",
        "feed_url": "https://globalvoices.org/-/topics/technology/feed/",
        "kind": "global_voices",
        "max_items": 15,
    },
]

GEMINI_MODEL = "gemini-3.5-flash-lite"
GEMINI_ENDPOINT = (
    f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
)
OUTPUT_PATH = os.environ.get("REWRITES_OUTPUT_PATH", "rewrites.json")
REJECTED_PATH = "rejected.json"
TIME_BUDGET_SECONDS = 390
MAX_CALLS_PER_RUN = 40
MAX_AGE_HOURS = 48
KEEP_DAYS = 7
MAX_NEW_REWRITES_PER_RUN = int(os.environ.get("MAX_NEW_REWRITES_PER_RUN", "20"))
REQUEST_DELAY_SECONDS = float(os.environ.get("REQUEST_DELAY_SECONDS", "4.5"))
MAX_RETRIES_429 = 3
USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36"
)
IST_TZ = dt.timezone(dt.timedelta(hours=5, minutes=30))

# Same keywords as PibFeedClient.kt
PIB_EN_KEYWORDS = re.compile(
    r"\b(finance|financial|economy|economic|commerce|commercial|trade|export|exports|import|imports|"
    r"industry|industrial|manufacturing|capital goods|msme|gst|tax|taxation|income tax|cbdt|cbic|"
    r"budget|fiscal|inflation|cpi|wpi|gdp|rbi|sebi|bank|banks|banking|investment|investor|investors|"
    r"fdi|startup|startups|enterprise|enterprises|pension|energy security|petroleum|natural gas|oil|"
    r"coal|steel|power|infrastructure|tariff|customs|wto|fta|semiconductor|electronics|telecom|pli|"
    r"disinvestment|psu|financial inclusion|digital governance|rupee|credit|loan|loans|treasury|"
    r"bond|bonds|market|markets|stocks?|shares?|equity|equities|ipo|venture|innovation|fintech|"
    r"agriculture|fertiliser|fertilizer|shipping|port|ports|aviation|logistics|railway|railways|"
    r"highway|highways)\b",
    re.IGNORECASE,
)

PIB_HI_KEYWORDS = [
    "वित्त", "वित्तीय", "अर्थव्यवस्था", "आर्थिक", "वाणिज्य", "व्यापार", "निर्यात", "आयात",
    "उद्योग", "औद्योगिक", "विनिर्माण", "पूंजीगत वस्तु", "एमएसएमई", "जीएसटी", "टैक्स", "आयकर",
    "बजट", "महंगाई", "मुद्रास्फीति", "जीडीपी", "आरबीआई", "सेबी", "बैंक", "बैंकिंग",
    "निवेश", "स्टार्टअप", "उद्यम", "पेंशन", "ऊर्जा", "पेट्रोलियम", "प्राकृतिक गैस", "इस्पात",
    "बिजली", "अवसंरचना", "बुनियादी ढांचा", "सीमा शुल्क", "टैरिफ", "डब्ल्यूटीओ", "सेमीकंडक्टर", "इलेक्ट्रॉनिक्स",
    "दूरसंचार", "पीएसयू", "करोड़", "लाख करोड़", "रुपए", "रुपये", "ऋण", "कर्ज",
    "वित्तीय समावेशन", "सड़क", "बंदरगाह", "लॉजिस्टिक्स", "रेलवे", "शेयर", "बाजार", "बाज़ार",
    "बॉन्ड", "नवाचार", "फिनटेक", "आर्थिक विकास", "सकल घरेलू उत्पाद", "विकास दर", "राजकोषीय", "मौद्रिक नीति",
    "राजस्व", "मुद्रा", "रुपया", "विदेशी मुद्रा", "व्यवसाय", "कारोबार", "कंपनी", "कंपनियां",
    "कॉर्पोरेट", "निजी क्षेत्र", "सार्वजनिक क्षेत्र", "उत्पादन", "पीएमआई", "पीएलआई", "विनिवेश", "अधिग्रहण",
    "विलय", "करदाता", "इनकम टैक्स", "प्रत्यक्ष कर", "अप्रत्यक्ष कर", "कॉर्पोरेट कर", "उत्पाद शुल्क", "टीडीएस",
    "आईटीआर", "रिजर्व बैंक", "नाबार्ड", "सिडबी", "ब्याज दर", "रेपो दर", "लोन", "क्रेडिट",
    "बैंक जमा", "जमा राशि", "जमा खाता", "एनपीए", "यूपीआई", "डिजिटल भुगतान", "बीमा", "किसान क्रेडिट",
    "कृषि", "किसान", "किसानों", "खेती", "फसल", "फसल बीमा", "उर्वरक", "खाद",
    "एमएसपी", "न्यूनतम समर्थन मूल्य", "सिंचाई", "बागवानी", "पशुपालन", "डेयरी", "मत्स्य", "अनाज",
    "खाद्यान्न", "गेहूं", "दलहन", "तिलहन", "एग्री", "पीएम-किसान", "पीएम किसान", "सूक्ष्म",
    "लघु", "सूक्ष्म एवं लघु", "सूक्ष्म उद्यम", "लघु एवं मध्यम", "मध्यम उद्यम", "लघु उद्योग", "कुटीर उद्योग", "उद्यमी",
    "हथकरघा", "हस्तशिल्प", "खादी", "मुद्रा योजना", "विश्वकर्मा", "स्वरोजगार", "स्वयंसहायता", "रोजगार",
    "रोज़गार", "नौकरी", "नौकरियां", "भर्ती", "नियुक्ति", "नियुक्ति पत्र", "कौशल", "कौशल विकास",
    "प्रशिक्षण", "श्रम", "श्रमिक", "वेतन", "मजदूरी", "मनरेगा", "पीएफ", "ईपीएफओ",
    "भविष्य निधि", "ग्रेच्युटी", "अप्रेंटिसशिप", "योजना", "सरकारी योजना", "कल्याण योजना", "सब्सिडी", "अनुदान",
    "डीबीटी", "प्रत्यक्ष लाभ", "आवास योजना", "पीएम आवास", "जन धन", "उज्ज्वला", "आयुष्मान", "सौभाग्य",
    "स्वच्छ भारत", "डिजिटल इंडिया", "मेक इन इंडिया", "आत्मनिर्भर भारत", "वोकल फॉर लोकल", "लखपति दीदी", "पीएम-सूर्य", "राहत पैकेज",
    "आर्थिक पैकेज",
]

# Short words that hide inside other words (प्रधान, पुलिस, लेकर): match whole words only
PIB_HI_WHOLE_WORDS = [
    "पुल", "कर संग्रह", "कर छूट", "कर सुधार", "कर नीति", "बीज", "धान", "करों",
]

GV_TOPIC_KEYWORDS = re.compile(
    r"\b(business|economy|economic|finance|financial|market|markets|trade|tariff|export|import|"
    r"inflation|gdp|bank|banking|currency|tax|taxes|debt|loan|investment|investor|startup|startups|"
    r"company|companies|corporate|industry|manufacturing|energy|oil|gas|mining|labor|labour|wage|"
    r"jobs|employment|agriculture|farming|tech|technology|digital|internet|ai|artificial intelligence|"
    r"software|hardware|data|cyber|cybersecurity|privacy|surveillance|platform|social media|telecom|"
    r"broadband|satellite|chip|semiconductor|app|apps|online|e-commerce|fintech|crypto|blockchain|"
    r"automation|algorithm|regulation|policy|censorship)\b",
    re.IGNORECASE,
)

BANNED_HEADLINE_PHRASES = [
    "you won't believe",
    "you wont believe",
    "won't believe",
    "wont believe",
    "shocking",
    "mind-blowing",
    "mind blowing",
    "jaw-dropping",
    "unbelievable",
    "insane",
    "here's why",
    "heres why",
    "here is why",
    "what happens next",
    "click here",
    "must read",
    "secret to",
    "secrets of",
]

STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "if", "then", "else", "when", "while", "where",
    "to", "of", "in", "on", "at", "by", "for", "with", "from", "into", "onto", "over", "under",
    "as", "is", "are", "was", "were", "be", "been", "being", "has", "have", "had", "do", "does",
    "did", "will", "would", "can", "could", "may", "might", "must", "shall", "should", "this",
    "that", "these", "those", "it", "its", "their", "his", "her", "our", "your", "new", "after",
    "before", "amid", "says", "said", "over", "about", "more", "than", "also", "now", "up", "out",
    "का", "की", "के", "को", "में", "पर", "से", "ने", "है", "हैं", "था", "थे", "थी", "और", "या",
    "तथा", "एवं", "यह", "वह", "इस", "उस", "कहा", "किया", "गया", "हुई", "हुए", "होगा", "लिए", "साथ",
}

COMMON_CAPITALIZED_WORDS = {
    "the", "this", "that", "these", "those", "after", "before", "under", "over", "amid", "during",
    "while", "when", "where", "since", "until", "with", "without", "from", "into", "across", "between",
    "through", "against", "about", "around", "near", "within", "among", "more", "most", "some", "many",
    "several", "both", "other", "another", "each", "every", "such", "also", "however", "meanwhile",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
    "january", "february", "march", "april", "may", "june", "july", "august", "september",
    "october", "november", "december", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep",
    "sept", "oct", "nov", "dec", "india", "indian", "government", "ministry", "minister",
    "union", "national", "state", "central", "president", "prime", "director", "chief",
    "bank", "reserve", "council", "board", "authority", "commission", "department", "committee",
    "crore", "lakh", "billion", "million", "trillion", "percent", "rupee", "rupees", "dollar", "dollars",
    "year", "years", "month", "months", "week", "weeks", "day", "days", "today", "yesterday",
}

DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "fbclid", "gclid", "mc_cid", "mc_eid", "ref", "src",
}

POSTED_ON_RE = re.compile(
    r"(?:Posted On|प्रविष्टि तिथि)\s*:\s*([0-9]{1,2}\s+[A-Za-z]{3}\s+[0-9]{4}\s+[0-9]{1,2}:[0-9]{2}\s*[AP]M)",
    re.IGNORECASE,
)
PARAGRAPH_RE = re.compile(r"<p\b[^>]*>(.*?)</p>", re.IGNORECASE | re.DOTALL)
TAG_RE = re.compile(r"<[^>]+>")
BLOCK_TAG_RE = re.compile(
    r"</?(?:p|div|br|li|ul|ol|h[1-6]|tr|td|blockquote|section|article)[^>]*>",
    re.IGNORECASE,
)
NUMBER_RE = re.compile(r"[$₹€£]?\d[\d,]*(?:\.\d+)?%?")
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?।॥])\s+")
ABBREV_END_RE = re.compile(
    r"\b(?:mr|mrs|ms|dr|prof|sr|jr|st|co|ltd|inc|corp|no|vs|rs|vol|ed|fig|approx|"
    r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec|u\.s|u\.k|e\.g|i\.e|[a-z])\.$",
    re.IGNORECASE,
)


def clean_html(raw: str) -> str:
    if not raw:
        return ""
    text = raw
    for _ in range(3):
        prev = text
        text = html.unescape(text)
        text = re.sub(r"<script[^>]*>.*?</script>", " ", text, flags=re.I | re.S)
        text = re.sub(r"<style[^>]*>.*?</style>", " ", text, flags=re.I | re.S)
        text = re.sub(r"<figure[^>]*>.*?</figure>", " ", text, flags=re.I | re.S)
        text = re.sub(r"<aside[^>]*>.*?</aside>", " ", text, flags=re.I | re.S)
        text = BLOCK_TAG_RE.sub(" ", text)
        text = TAG_RE.sub(" ", text)
        if text == prev:
            break
    text = text.replace("\u00a0", " ")
    text = re.sub(r"[\u200b\u200e\u200f\ufeff\u00ad]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def count_words(text: str) -> int:
    return len([w for w in text.strip().split() if w])


def has_devanagari(text: str) -> bool:
    return any(0x0900 <= ord(ch) <= 0x097F for ch in text)


def normalize_url(url: str) -> str:
    raw = url.strip()
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlsplit(raw)
        scheme = "https" if parsed.scheme in ("http", "https") else parsed.scheme.lower()
        host = (parsed.hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        path = parsed.path.rstrip("/")
        query_pairs = [
            (k, v)
            for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
            if k.lower() not in TRACKING_PARAMS
        ]
        query_pairs.sort(key=lambda kv: (kv[0].lower(), kv[1]))
        query = urllib.parse.urlencode(query_pairs)
        return urllib.parse.urlunsplit((scheme, host, path, query, ""))
    except Exception:
        return raw.split("#", 1)[0].rstrip("/")


def normalize_pib_url(raw_link: str, language: str) -> str:
    trimmed = raw_link.strip().replace("http://", "https://")
    lang_param = "2" if language == "hi" else "1"
    if "reg=" in trimmed.lower():
        return trimmed
    sep = "&" if "?" in trimmed else "?"
    return f"{trimmed}{sep}reg=3&lang={lang_param}"


def fetch_url(url: str, accept: str = "*/*", timeout: int = 15) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": accept,
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        charset = resp.headers.get_content_charset() or "utf-8"
        return raw.decode(charset, errors="replace")


def parse_posted_on_utc(page_html: str) -> Optional[dt.datetime]:
    match = POSTED_ON_RE.search(page_html)
    if not match:
        return None
    normalized = re.sub(r"\s+", " ", match.group(1).strip())
    for fmt in ("%d %b %Y %I:%M%p", "%d %b %Y %I:%M %p"):
        try:
            naive = dt.datetime.strptime(normalized, fmt)
            return naive.replace(tzinfo=IST_TZ).astimezone(dt.timezone.utc)
        except ValueError:
            continue
    return None


def parse_rfc_date_utc(date_str: str) -> Optional[dt.datetime]:
    if not date_str:
        return None
    try:
        parsed = email.utils.parsedate_to_datetime(date_str.strip())
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except Exception:
        return None


def parse_iso_utc(date_str: str) -> Optional[dt.datetime]:
    if not date_str:
        return None
    try:
        cleaned = date_str.strip().replace("Z", "+00:00")
        parsed = dt.datetime.fromisoformat(cleaned)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except Exception:
        return None


def extract_pib_body(page_html: str, max_words: int = 500) -> str:
    paragraphs = []
    for match in PARAGRAPH_RE.finditer(page_html):
        cleaned = clean_html(match.group(1))
        if len(cleaned) < 40:
            continue
        low = cleaned.lower()
        if (
            low.startswith("posted on:")
            or cleaned.startswith("प्रविष्टि तिथि:")
            or "print this page" in low
            or "all rights reserved" in low
            or cleaned.startswith("//")
        ):
            continue
        paragraphs.append(cleaned)
    full = " ".join(paragraphs)
    words = full.split()
    return " ".join(words[:max_words])


def is_pib_relevant(title: str, language: str) -> bool:
    clean = clean_html(title)
    if not clean:
        return False
    if language == "hi":
        spaced = " " + " ".join(re.split(r"[\s,.:;।!?'\"()\-–—‘’“”]+", clean)) + " "
        return (
            any(k in clean for k in PIB_HI_KEYWORDS)
            or any(f" {k} " in spaced for k in PIB_HI_WHOLE_WORDS)
            or bool(PIB_EN_KEYWORDS.search(clean))
        )
    return bool(PIB_EN_KEYWORDS.search(clean))


def fetch_pib_articles(source: dict, now_utc: dt.datetime) -> List[dict]:
    xml_text = fetch_url(
        source["feed_url"],
        accept="application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    )
    items = re.findall(r"<item\b[^>]*>(.*?)</item>", xml_text, flags=re.I | re.S)
    results = []
    seen_links: Set[str] = set()
    cutoff = now_utc - dt.timedelta(hours=MAX_AGE_HOURS)

    for block in items:
        t_match = re.search(r"<title\b[^>]*>(.*?)</title>", block, flags=re.I | re.S)
        l_match = re.search(r"<link\b[^>]*>(.*?)</link>", block, flags=re.I | re.S)
        if not t_match or not l_match:
            continue
        title = clean_html(re.sub(r"<!\[CDATA\[|\]\]>", "", t_match.group(1)))
        raw_link = re.sub(r"<!\[CDATA\[|\]\]>", "", l_match.group(1)).strip()
        if not title or "pib.gov.in" not in raw_link.lower():
            continue
        if not is_pib_relevant(title, source["language"]):
            continue
        url = normalize_pib_url(raw_link, source["language"])
        if url in seen_links:
            continue
        seen_links.add(url)
        if len(results) >= source["max_items"]:
            break
        try:
            page_html = fetch_url(url, accept="text/html;q=0.9, */*;q=0.8")
        except Exception as exc:
            print(f"[PIB] Failed detail fetch {url}: {exc}", file=sys.stderr)
            continue
        published_utc = parse_posted_on_utc(page_html)
        if not published_utc or published_utc < cutoff or published_utc > now_utc + dt.timedelta(hours=1):
            continue
        body = extract_pib_body(page_html)
        if count_words(body) < 30:
            continue
        results.append({
            "url": url,
            "source": source["name"],
            "language": source["language"],
            "author": "",
            "title": title,
            "body": body,
            "published_at": published_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
    return results


def fetch_global_voices_articles(source: dict, now_utc: dt.datetime) -> List[dict]:
    xml_text = fetch_url(
        source["feed_url"],
        accept="application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    )
    root = ET.fromstring(xml_text.encode("utf-8", errors="replace"))
    ns = {
        "dc": "http://purl.org/dc/elements/1.1/",
        "content": "http://purl.org/rss/1.0/modules/content/",
    }
    cutoff = now_utc - dt.timedelta(hours=MAX_AGE_HOURS)
    results = []
    for item in root.findall("./channel/item")[: source["max_items"]]:
        title = clean_html(item.findtext("title") or "")
        url = (item.findtext("link") or "").strip()
        pub_str = (item.findtext("pubDate") or "").strip()
        author = clean_html(item.findtext("dc:creator", namespaces=ns) or "")
        desc = clean_html(item.findtext("description") or "")
        content_encoded = clean_html(item.findtext("content:encoded", namespaces=ns) or "")
        if not title or "globalvoices.org" not in url.lower():
            continue
        published_utc = parse_rfc_date_utc(pub_str)
        if not published_utc or published_utc < cutoff or published_utc > now_utc + dt.timedelta(hours=1):
            continue
        combined_text = f"{title} {desc} {content_encoded[:1500]}"
        if not GV_TOPIC_KEYWORDS.search(combined_text):
            continue
        body_source = content_encoded if count_words(content_encoded) >= 40 else desc
        body = " ".join(body_source.split()[:500])
        if count_words(body) < 35:
            continue
        results.append({
            "url": url,
            "source": source["name"],
            "language": source["language"],
            "author": author,
            "title": title,
            "body": body,
            "published_at": published_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
    return results


def build_prompt(article: dict) -> str:
    lang_label = "Hindi (Devanagari script)" if article["language"] == "hi" else "English"
    return (
        "Rewrite this news release as a short factual news card.\n"
        f"Language: Write BOTH headline and summary strictly in {lang_label}.\n"
        "\n"
        "HEADLINE RULES:\n"
        "- 6 to 10 words, never more than 12. Use sentence case, not Title Case.\n"
        "- In headline and summary, capitalise every proper name (schemes, ministries, authorities), for example Atal Pension Yojana.\n"
        "- In English, write rupee amounts with the symbol and commas, for example ₹1,000.\n"
        "- Create genuine curiosity by naming the subject and the stakes.\n"
        '- Do NOT use "you won\'t believe", sensational adjectives, exaggeration, or question bait.\n'
        "- Every claim in the headline must be directly supported by the summary and source.\n"
        "\n"
        "SUMMARY RULES:\n"
        "- Write 65 to 72 words. Count them before answering.\n"
        "- 3 or 4 short, complete sentences.\n"
        "- First sentence: what happened and the final result or decision.\n"
        "- Then cover everything the reader needs to understand the story without opening it: "
        "key numbers, who is affected, when it applies, why it happened and what comes next, "
        "using only what the source states.\n"
        "- Write every number in digits, with the same unit as the source (never convert lakh to million).\n"
        "- The headline must state what happened, never ask a question.\n"
        "- Simple words, zero opinion, nothing that is not explicitly stated in the source.\n"
        "- Do NOT add any number, date, percentage, currency, or proper name not present in the source.\n"
        "\n"
        "Return ONLY valid JSON with exact keys: {\"headline\": \"...\", \"summary\": \"...\"}\n"
        "\n"
        f"SOURCE: {article['source']}\n"
        f"ORIGINAL HEADLINE: {article['title']}\n"
        f"ORIGINAL TEXT:\n{article['body']}\n"
    )


def gemini_json(api_key: str, prompt: str) -> Optional[dict]:
    payload = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "maxOutputTokens": 2000,
        },
    }).encode("utf-8")

    for attempt in range(MAX_RETRIES_429 + 1):
        req = urllib.request.Request(
            GEMINI_ENDPOINT,
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            text = (
                data.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
                .strip()
            )
            text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I | re.S).strip()
            return json.loads(text)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:300]
            if exc.code in (429, 500, 502, 503, 504) and attempt < MAX_RETRIES_429:
                retry_after = exc.headers.get("Retry-After")
                wait = float(retry_after) if retry_after and retry_after.isdigit() else (6.0 * (2 ** attempt))
                print(f"[Gemini] HTTP {exc.code}, sleeping {wait:.1f}s (attempt {attempt + 1})", file=sys.stderr)
                time.sleep(min(wait, 60.0))
                continue
            print(f"[Gemini] HTTP {exc.code}: {body}", file=sys.stderr)
            return None
        except Exception as exc:
            print(f"[Gemini] Error: {exc}", file=sys.stderr)
            return None
    return None


def call_gemini(api_key: str, prompt: str) -> Optional[Tuple[str, str]]:
    parsed = gemini_json(api_key, prompt)
    if not isinstance(parsed, dict):
        return None
    return str(parsed.get("headline", "")).strip(), str(parsed.get("summary", "")).strip()


def fact_check(api_key: str, article: dict, headline: str, summary: str) -> Optional[Tuple[bool, str]]:
    """Second opinion on meaning: wrong place, group, period, actor or cause."""
    prompt = (
        "You are a strict fact checker. Compare the CARD with the SOURCE, claim by claim.\n"
        "Fail the card if any number is attached to the wrong place, group, period or thing "
        "(for example a district total described as a sub-region total), if the wrong body is "
        "said to have done something, or if anything is not stated in the source.\n"
        'Return ONLY JSON: {"supported": true or false, "problem": "short reason in English"}\n\n'
        f"SOURCE HEADLINE: {article['title']}\nSOURCE TEXT:\n{article['body']}\n\n"
        f"CARD HEADLINE: {headline}\nCARD SUMMARY: {summary}\n"
    )
    parsed = gemini_json(api_key, prompt)
    if not isinstance(parsed, dict):
        return None
    return parsed.get("supported") is True, str(parsed.get("problem", ""))[:200]


def split_sentences(text: str) -> List[str]:
    norm = re.sub(r"\s+", " ", text.strip())
    if not norm:
        return []
    raw_parts = SENTENCE_SPLIT_RE.split(norm)
    merged: List[str] = []
    for part in raw_parts:
        part = part.strip()
        if not part:
            continue
        if merged and ABBREV_END_RE.search(merged[-1]):
            merged[-1] = f"{merged[-1]} {part}"
        else:
            merged.append(part)
    return merged


def normalize_number(token: str) -> str:
    return token.translate(DEVANAGARI_DIGITS).replace(",", "").lstrip("$₹€£").rstrip("%").strip()


def extract_numbers(text: str) -> Set[str]:
    ascii_text = text.translate(DEVANAGARI_DIGITS)
    return {normalize_number(m.group(0)) for m in NUMBER_RE.finditer(ascii_text) if normalize_number(m.group(0))}


def content_tokens(text: str) -> Set[str]:
    cleaned = re.sub(r"[^\w\u0900-\u097F]+", " ", text.lower())
    return {tok for tok in cleaned.split() if len(tok) >= 3 and tok not in STOPWORDS}


RULES_VERSION = 5

SPELLED_EN = re.compile(
    r"\b(eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|"
    r"fifty|sixty|seventy|eighty|ninety|hundred|thousand|point (?:one|two|three|four|five|six|seven|eight|nine))\b")

SPELLED_HI = set((
    "ग्यारह बारह तेरह चौदह पंद्रह सोलह सत्रह अठारह उन्नीस बीस इक्कीस बाईस तेईस चौबीस पच्चीस छब्बीस सत्ताईस अट्ठाईस "
    "उनतीस तीस इकतीस बत्तीस तैंतीस चौंतीस पैंतीस छत्तीस सैंतीस अड़तीस उनतालीस चालीस इकतालीस बयालीस तैंतालीस चवालीस "
    "चौवालीस पैंतालीस छियालीस सैंतालीस अड़तालीस उनचास पचास इक्यावन बावन तिरपन चौवन पचपन छप्पन सत्तावन अट्ठावन उनसठ "
    "साठ इकसठ बासठ तिरसठ चौंसठ पैंसठ छियासठ सड़सठ अड़सठ उनहत्तर सत्तर इकहत्तर बहत्तर तिहत्तर चौहत्तर पचहत्तर छिहत्तर "
    "सतहत्तर अठहत्तर उनासी अस्सी इक्यासी बयासी तिरासी चौरासी पचासी छियासी सत्तासी अट्ठासी नवासी नब्बे इक्यानवे बानवे "
    "तिरानवे चौरानवे पचानवे छियानवे सत्तानवे अट्ठानवे निन्यानवे").split())

SCALE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(lakh crore|crore|lakh|thousand|million|billion|trillion|लाख करोड़|करोड़|लाख|हजार|हज़ार)")


def check_figures(source: str, output: str) -> str:
    """Numbers must be digits, and each number must keep the source's unit."""
    def norm(t: str) -> str:
        t = t.translate(DEVANAGARI_DIGITS).lower().replace(",", "")
        t = re.sub(r"\blmt(pa)?\b", "lakh metric tonnes", t)
        return re.sub(r"\bmmt(pa)?\b", "million metric tonnes", t)
    src, out = norm(source), norm(output)
    for m in SPELLED_EN.finditer(out):
        if m.group(0) not in src:
            return f"number written in words: {m.group(0)}"
    src_words = set(re.split(r"[\s,.।-]+", src))
    for word in re.split(r"[\s,.।-]+", out):
        if word in SPELLED_HI and word not in src_words:
            return f"number written in words: {word}"
    pairs = set(SCALE_RE.findall(src))
    for number, unit in SCALE_RE.findall(out):
        if (number, unit) not in pairs:
            return f"figure not in source: {number} {unit}"
    return ""


def validate_rewrite(article: dict, headline: str, summary: str) -> Tuple[bool, str]:
    if not headline or not summary:
        return False, "blank headline or summary"

    if article["language"] == "hi":
        if not (has_devanagari(headline) and has_devanagari(summary)):
            return False, "expected Hindi Devanagari script"
    else:
        if has_devanagari(headline) or has_devanagari(summary):
            return False, "unexpected Devanagari script in English rewrite"

    # Headline rules: max 12 words, no banned phrases, no question bait
    h_words = count_words(headline)
    if h_words < 3 or h_words > 14:
        return False, f"headline word count out of range ({h_words})"
    h_low = headline.lower()
    for phrase in BANNED_HEADLINE_PHRASES:
        if phrase in h_low:
            return False, f"banned headline phrase: {phrase}"
    if "?" in headline:
        return False, "question bait in headline"

    # Summary rules: 50-60 words, 2-3 short complete sentences
    s_words = count_words(summary)
    if s_words < 55 or s_words > 80:
        return False, f"summary word count out of range ({s_words}, need 55-80)"
    sentences = split_sentences(summary)
    if not (2 <= len(sentences) <= 5):
        return False, f"summary sentence count out of range ({len(sentences)}, need 2-5)"
    for sent in sentences:
        if sent.endswith("...") or sent.endswith("…"):
            return False, "summary contains ellipsis"
        if sent.rstrip("\"'”) ]")[-1:] not in (".", "!", "।", "॥"):
            return False, f"incomplete sentence: {sent[-20:]!r}"

    # Grounding check 1: every number in headline/summary must exist in source
    source_corpus = f"{article['title']} {article['body']} {article['source']}"
    source_lower = source_corpus.lower()
    source_numbers = extract_numbers(source_corpus)
    out_numbers = extract_numbers(f"{headline} {summary}")
    for num in out_numbers:
        if num not in source_numbers:
            return False, f"ungrounded number: {num}"

    problem = check_figures(source_corpus, f"{headline} {summary}")
    if problem:
        return False, problem
    if article["language"] == "hi" and ("कितन" in headline or "क्या " in headline):
        return False, "question headline"

    # Grounding check 2: mid-sentence capitalized Latin proper nouns must exist in source
    source_word_set = {
        re.sub(r"[^a-z0-9]", "", w.lower())
        for w in source_corpus.split()
        if w
    }
    for sent in [headline] + sentences:
        words = sent.split()
        for idx, tok in enumerate(words):
            if idx == 0:
                continue
            cleaned = re.sub(r"^[^A-Za-z0-9]+|[^A-Za-z0-9]+$", "", tok)
            if len(cleaned) < 3:
                continue
            if cleaned[0].isupper() and any(c.islower() for c in cleaned):
                low = cleaned.lower()
                # Headlines may capitalise ordinary verbs ("Imposes" for "imposed")
                same_stem = sent is headline and len(low) >= 6 and any(w.startswith(low[:5]) for w in source_word_set)
                if low not in COMMON_CAPITALIZED_WORDS and low not in source_word_set and low not in source_lower and not same_stem:
                    return False, f"ungrounded proper name: {cleaned}"
            elif len(cleaned) >= 2 and cleaned.isupper() and cleaned.isalpha():
                low = cleaned.lower()
                if low not in source_word_set and low not in source_lower:
                    return False, f"ungrounded acronym/name: {cleaned}"

    # Grounding check 3: headline must be supported by the summary
    h_tokens = content_tokens(headline)
    s_tokens = content_tokens(summary)
    overlap = h_tokens & s_tokens
    needed = min(2, len(h_tokens)) if h_tokens else 1
    if len(overlap) < needed:
        return False, f"headline not supported by summary (overlap={sorted(overlap)})"

    return True, "ok"


def load_existing(path: str) -> Dict[str, dict]:
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if isinstance(v, dict)}
    except Exception as exc:
        print(f"[Load] Could not parse existing {path}: {exc}", file=sys.stderr)
    return {}


def prune_old(entries: Dict[str, dict], now_utc: dt.datetime) -> Dict[str, dict]:
    cutoff = now_utc - dt.timedelta(days=KEEP_DAYS)
    kept: Dict[str, dict] = {}
    for url, item in entries.items():
        ts = parse_iso_utc(str(item.get("rewrittenAt", ""))) or parse_iso_utc(str(item.get("publishedAt", "")))
        if ts and ts >= cutoff and item.get("v") == RULES_VERSION:
            kept[url] = item
    return kept


def save_output(path: str, entries: Dict[str, dict]) -> None:
    tmp_path = f"{path}.tmp"
    ordered = dict(sorted(entries.items(), key=lambda kv: kv[1].get("publishedAt", ""), reverse=True))
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(ordered, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp_path, path)


def load_rejected(path: str, now_utc: dt.datetime) -> Dict[str, str]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        cutoff = now_utc - dt.timedelta(days=KEEP_DAYS)
        return {k: v for k, v in data.items() if v.startswith("v5 ") and (parse_iso_utc(v[3:]) or cutoff) > cutoff}
    except Exception:
        return {}


def save_output_rejected(path: str, entries: Dict[str, str]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(entries, f, indent=2)
        f.write("\n")


def main() -> int:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("ERROR: GEMINI_API_KEY environment variable is not set.", file=sys.stderr)
        return 1

    now_utc = dt.datetime.now(dt.timezone.utc)
    existing = prune_old(load_existing(OUTPUT_PATH), now_utc)
    existing_norm = {normalize_url(k) for k in existing.keys()}

    rejected_seen = load_rejected(REJECTED_PATH, now_utc)
    started = time.monotonic()

    candidates: List[dict] = []
    fetch_errors = 0
    for source in APPROVED_SOURCES:
        try:
            if source["kind"] == "pib":
                fetched = fetch_pib_articles(source, now_utc)
            else:
                fetched = fetch_global_voices_articles(source, now_utc)
            print(f"[Fetch] {source['id']}: {len(fetched)} fresh matching stories")
            candidates.extend(fetched)
        except Exception as exc:
            fetch_errors += 1
            print(f"[Fetch] {source['id']} failed: {exc}", file=sys.stderr)

    # Skip stories already rewritten or already rejected
    deduped: List[dict] = []
    seen_norm: Set[str] = set()
    for art in sorted(candidates, key=lambda a: a["published_at"], reverse=True):
        norm = normalize_url(art["url"])
        if norm in existing_norm or norm in seen_norm or art["url"] in rejected_seen:
            continue
        seen_norm.add(norm)
        deduped.append(art)

    print(f"[Queue] {len(deduped)} new stories to rewrite")
    save_output(OUTPUT_PATH, existing)

    added = rejected = calls = failures = 0
    for art in deduped:
        if added >= MAX_NEW_REWRITES_PER_RUN or calls >= MAX_CALLS_PER_RUN or failures >= 3:
            break
        if time.monotonic() - started > TIME_BUDGET_SECONDS:
            break
        prompt = build_prompt(art)
        ok, reason = False, ""
        for attempt in range(2):
            if calls >= MAX_CALLS_PER_RUN:
                break
            if attempt:
                prompt += f"\nYour previous answer was rejected: {reason}. Fix this and follow every rule.\n"
            result = call_gemini(api_key, prompt)
            calls += 1
            time.sleep(REQUEST_DELAY_SECONDS)
            if result is None:
                failures += 1
                reason = ""
                break
            failures = 0
            headline, summary = result
            ok, reason = validate_rewrite(art, headline, summary)
            if ok:
                verdict = fact_check(api_key, art, headline, summary)
                calls += 1
                time.sleep(REQUEST_DELAY_SECONDS)
                if verdict is None:
                    ok, reason = False, ""  # unchecked: do not publish, try next run
                    failures += 1
                    break
                ok, problem = verdict
                if ok:
                    break
                reason = f"fact check: {problem}"
        if ok:
            existing[art["url"]] = {
                "v": RULES_VERSION,
                "url": art["url"],
                "source": art["source"],
                "language": art["language"],
                "author": art["author"],
                "headline": headline,
                "summary": summary,
                "publishedAt": art["published_at"],
                "rewrittenAt": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
            existing_norm.add(normalize_url(art["url"]))
            added += 1
            save_output(OUTPUT_PATH, existing)
            print(f"[Accept] ({art['language']}) {headline}")
        elif reason:
            rejected += 1
            rejected_seen[art["url"]] = "v5 " + now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
            save_output_rejected(REJECTED_PATH, rejected_seen)
            print(f"[Reject] {art['url']} -> {reason}")

    save_output_rejected(REJECTED_PATH, rejected_seen)
    print(f"[Done] added={added}, rejected={rejected}, calls={calls}, total_kept_7d={len(existing)}")
    # Show a red run in GitHub when nothing can work
    if failures >= 3 or fetch_errors == len(APPROVED_SOURCES):
        return 1
    if any(s["kind"] == "pib" for s in APPROVED_SOURCES) and not any("PIB" in c["source"] for c in candidates):
        print("WARNING: no PIB stories fetched (blocked or none new).", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
