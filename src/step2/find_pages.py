import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

import requests
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

ROOT = Path(__file__).resolve().parents[2]
INPUT = ROOT / "data" / "step1" / "sentences.json"
DATA = ROOT / "data" / "step2"
OUTPUT = DATA / "pages.json"
CHECKPOINT = DATA / "pages_checkpoint.json"

PROMPTS = ROOT / "prompts" / "step2"
SYSTEM_PROMPT = (PROMPTS / "pages_system.txt").read_text(encoding="utf-8").strip()
USER_PROMPT = (PROMPTS / "pages_user.txt").read_text(encoding="utf-8").strip()

TOP_K = 3
INTRO_CHARS = 1500
SEARCH_PAUSE = 2
SEARCH_ATTEMPTS = 3
WIKIPEDIA_PAUSE = 1
WIKIPEDIA_API = "https://en.wikipedia.org/w/api.php"
HEADERS = {"User-Agent": "Facts-Out-Of-Sync/1.0 (EURECOM student project; https://github.com/ArchibaldBonnet/Facts-Out-Of-Sync)"}
NAMESPACES = {"Special", "File", "Category", "Template", "Wikipedia", "Talk", "Help", "Portal", "User", "Draft"}
SEARCH_URL = "https://searx.tools.eurecom.fr/search"
SITE_FILTER = "site:en.wikipedia.org"

client = OpenAI(base_url=os.environ["EURECOM_LLM_URL"], api_key=os.environ["EURECOM_LLM_KEY"], timeout=900, max_retries=0)
MODEL = os.environ["EURECOM_LLM_MODEL"]


def parse_json(content):
    start = content.find("{")
    end = content.rfind("}")
    return json.loads(content[start:end + 1])


def search(query):
    for attempt in range(SEARCH_ATTEMPTS):
        try:
            response = requests.get(SEARCH_URL, params={"q": query, "format": "json", "language": "en"}, headers=HEADERS, timeout=30)
            response.raise_for_status()
            data = response.json()
            results = data.get("results", [])
        except Exception as error:
            print(f"    search attempt {attempt + 1}: {error}")
            data, results = {}, []
        time.sleep(SEARCH_PAUSE)
        titles = []
        for result in results:
            url = urlparse(result["url"])
            if url.netloc != "en.wikipedia.org" or not url.path.startswith("/wiki/"):
                continue
            title = unquote(url.path[len("/wiki/"):]).replace("_", " ")
            if title.split(":")[0] in NAMESPACES or title in titles:
                continue
            titles.append(title)
        if titles:
            return titles[:TOP_K]
        print(f"    search attempt {attempt + 1}: no Wikipedia link ({len(results)} raw results, unresponsive engines: {data.get('unresponsive_engines')})")
    return []


def page_info(title):
    params = {
        "action": "query",
        "titles": title,
        "prop": "pageprops|extracts",
        "ppprop": "wikibase_item",
        "exintro": 1,
        "explaintext": 1,
        "redirects": 1,
        "format": "json",
        "formatversion": 2,
    }
    response = requests.get(WIKIPEDIA_API, params=params, headers=HEADERS, timeout=30)
    time.sleep(WIKIPEDIA_PAUSE)
    response.raise_for_status()
    page = response.json()["query"]["pages"][0]
    if page.get("missing"):
        return None
    return {
        "title": page["title"],
        "url": "https://en.wikipedia.org/wiki/" + page["title"].replace(" ", "_"),
        "wikidata_id": page.get("pageprops", {}).get("wikibase_item"),
        "intro": (page.get("extract") or "")[:INTRO_CHARS],
    }


def choose(card, candidates):
    listing = "\n\n".join(
        f"CANDIDATE {i}: {c['title']}\nURL: {c['url']}\nINTRODUCTION: {c['intro']}"
        for i, c in enumerate(candidates, start=1)
    )
    prompt = USER_PROMPT.format(
        sentence=card["sentence"],
        question=card["question"],
        answer=card["answer"],
        subject=card["subject"],
        relation=card["relation"],
        object=card["object"],
        event_date=card["event_date"],
        candidates=listing,
    )
    response = client.chat.completions.create(
        model=MODEL,
        temperature=0,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
    )
    answer = parse_json(response.choices[0].message.content)
    choice = answer.get("choice")
    if choice is not None and (type(choice) is not int or not 1 <= choice <= len(candidates)):
        raise ValueError(f"bad choice {choice}")
    return choice, answer.get("thoughts")


def process(card):
    query = f"{card['question']} {SITE_FILTER}"
    titles = search(query)
    if not titles:
        query = f"{card['subject']} {SITE_FILTER}"
        titles = search(query)
    candidates = []
    for title in titles:
        info = page_info(title)
        if info is not None and info["title"] not in [c["title"] for c in candidates]:
            candidates.append(info)
    entry = {
        "query": query,
        "candidates": [{key: c[key] for key in ("title", "url", "wikidata_id")} for c in candidates],
        "choice": None,
        "thoughts": None,
        "wikipedia_title": None,
        "wikipedia_url": None,
        "wikidata_id": None,
        "wikidata_url": None,
    }
    if not candidates:
        return entry
    choice, thoughts = choose(card, candidates)
    entry["choice"] = choice
    entry["thoughts"] = thoughts
    if choice is not None:
        chosen = candidates[choice - 1]
        entry["wikipedia_title"] = chosen["title"]
        entry["wikipedia_url"] = chosen["url"]
        entry["wikidata_id"] = chosen["wikidata_id"]
        if chosen["wikidata_id"]:
            entry["wikidata_url"] = f"https://www.wikidata.org/wiki/{chosen['wikidata_id']}"
    return entry


def main():
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else None
    DATA.mkdir(parents=True, exist_ok=True)
    cards = json.loads(INPUT.read_text(encoding="utf-8"))
    cards = [c for c in cards if c["sentence"] and not c["retrospective"]]
    print(f"{len(cards)} fact cards")
    done = json.loads(CHECKPOINT.read_text(encoding="utf-8")) if CHECKPOINT.exists() else {}

    for card in cards[:limit]:
        if card["id"] in done:
            continue
        entry = None
        for attempt in range(3):
            try:
                entry = process(card)
                break
            except Exception as error:
                print(f"{card['id']} attempt {attempt + 1} failed: {error}")
                time.sleep(10)
        if entry is None:
            print(f"{card['id']} skipped")
            continue
        done[card["id"]] = entry
        CHECKPOINT.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
        print(f"{card['id']} {card['question']}")
        print(f"    candidates: {[c['title'] for c in entry['candidates']]}")
        print(f"    chosen: {entry['wikipedia_title']} | {entry['wikidata_id']}")

    pages = []
    for card in cards:
        if card["id"] not in done:
            continue
        pages.append({
            "id": card["id"],
            "source": card["source"],
            "url": card["url"],
            "published": card["published"],
            "sentence": card["sentence"],
            "question": card["question"],
            "answer": card["answer"],
            "subject": card["subject"],
            "relation": card["relation"],
            "object": card["object"],
            "event_date": card["event_date"],
            **done[card["id"]],
        })
    OUTPUT.write_text(json.dumps(pages, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved {len(pages)} entries to {OUTPUT}")
    print(f"With a chosen page: {sum(1 for p in pages if p['wikipedia_url'])} | with a Wikidata entity: {sum(1 for p in pages if p['wikidata_id'])} | no Wikipedia candidate: {sum(1 for p in pages if not p['candidates'])}")


if __name__ == "__main__":
    main()
