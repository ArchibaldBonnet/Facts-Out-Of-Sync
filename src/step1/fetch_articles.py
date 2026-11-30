import json
import sys
import time
from pathlib import Path

import requests
import trafilatura
from playwright.sync_api import sync_playwright
from googlenewsdecoder import GoogleDecoder

DATA = Path(__file__).resolve().parents[2] / "data" / "step1"
INPUT = DATA / "triaged_news.json"
OUTPUT = DATA / "articles.json"
CHECKPOINT = DATA / "fetch_checkpoint.json"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}


DECODER = GoogleDecoder()
DECODER.client.cookies.set("SOCS", "CAI", domain=".google.com")
DECODER.client.cookies.set("CONSENT", "YES+", domain=".google.com")


def decode(link):
    result = DECODER.decode_google_news_url(link, interval=1)
    if result.get("success"):
        return result["decoded_url"]
    print(f"decode message: {result.get('message')}")
    return None


def download(url):
    response = requests.get(url, headers=HEADERS, timeout=20)
    response.raise_for_status()
    return response.text


def render(url):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(user_agent=HEADERS["User-Agent"])
        page.goto(url, wait_until="load", timeout=45000)
        page.wait_for_timeout(3000)
        html = page.content()
        browser.close()
    return html


def fetch(record):
    entry = {"url": None, "fetch_status": None, "text": None}
    try:
        entry["url"] = decode(record["link"])
    except Exception as error:
        print(f"{record['id']} decode error: {error}")
    if entry["url"] is None:
        entry["fetch_status"] = "decode_failed"
        return entry
    try:
        html = download(entry["url"])
    except Exception as error:
        print(f"{record['id']} download error: {error}")
        entry["fetch_status"] = "download_failed"
        return entry
    text = trafilatura.extract(html, include_comments=False, include_tables=True)
    entry["fetch_method"] = "requests"
    if not text or not text.strip():
        try:
            text = trafilatura.extract(render(entry["url"]), include_comments=False, include_tables=True)
            entry["fetch_method"] = "browser"
        except Exception as error:
            print(f"{record['id']} browser error: {error}")
    if not text or not text.strip():
        entry["fetch_status"] = "empty_text"
        return entry
    entry["text"] = text.strip()
    entry["fetch_status"] = "ok"
    return entry


def main():
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else None
    news = json.loads(INPUT.read_text(encoding="utf-8"))
    news = [r for r in news if r.get("triage_keep")]
    print(f"{len(news)} news to fetch")
    done = json.loads(CHECKPOINT.read_text(encoding="utf-8")) if CHECKPOINT.exists() else {}

    for record in news[:limit]:
        if record["id"] in done and done[record["id"]]["fetch_status"] == "ok":
            continue
        done[record["id"]] = fetch(record)
        CHECKPOINT.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
        status = done[record["id"]]["fetch_status"]
        print(f"{record['id']} {status} | {record['title'][:70]}")
        time.sleep(1)

    articles = []
    for record in news:
        if record["id"] not in done:
            continue
        articles.append({
            "id": record["id"],
            "source": record["source"],
            "title": record["title"],
            "published": record["published"],
            "triage_fact_type": record["triage_fact_type"],
            "google_link": record["link"],
            **done[record["id"]],
        })
    OUTPUT.write_text(json.dumps(articles, indent=2, ensure_ascii=False), encoding="utf-8")

    statuses = {}
    for article in articles:
        statuses[article["fetch_status"]] = statuses.get(article["fetch_status"], 0) + 1
    print(f"Saved {len(articles)} articles to {OUTPUT}")
    print("Status counts:", statuses)


if __name__ == "__main__":
    main()
