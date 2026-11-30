import json
import os
import re
import sys
import time
from datetime import date
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

DATA = Path(__file__).resolve().parents[2] / "data" / "step1"
INPUT = DATA / "articles.json"
OUTPUT = DATA / "sentences.json"
CHECKPOINT = DATA / "sentences_checkpoint.json"

MAX_CHARS = 15000

SYSTEM_PROMPT = """You are an assistant helping to extract factual updates about professional tennis from news articles. Your goal is to identify and extract the single most important fact reported in the news article provided to you. ONLY extract information that is explicitly stated in the article. DO NOT RESPOND with your own knowledge, only respond BASED on information provided in the text."""

USER_PROMPT = """NEWS TITLE: {title}

NEWS SOURCE: {source}

NEWS ARTICLE DATE: {published}

NEWS ARTICLE CONTENT: {content}


Your goal is to be an EXTRACTOR that identifies the single most important fact reported in the news article above that is WORTHY of being recorded on Wikipedia or Wikidata, i.e. a concrete, verifiable fact that would require updating an encyclopedia article, an infobox or a knowledge graph. You decide yourself which fact qualifies.

Write this fact as ONE declarative English sentence that can be understood without the article:
- use full player names (first name and last name)
- use the full tournament edition and event name (e.g. "the 2024 Australian Open men's singles")
- include the exact values stated in the article (names, numbers, amounts with currency, places)
- include the date of the event, as precise as the article allows

You MUST NOT draw any inferences on your own based on the article content. If a detail is not in the article, leave it out of the sentence. If the article does not report such a fact, set sentence and fact_type to null.

retrospective is true if the article recalls a past event (anniversary, flashback, "on this day", history series) instead of reporting news.

You should only respond in JSON format as described below and ensure the response can be parsed by Python json.loads.
Response Format:
{{
    "thoughts": "Concise justification of which fact was chosen and where it appears in the article.",
    "fact_type": "A short label in your own words (2 to 4 words) for the kind of fact, or null",
    "sentence": "The declarative sentence, or null",
    "event_date": "Date of the event as YYYY-MM-DD, YYYY-MM or YYYY, or null",
    "retrospective": false
}}"""

client = OpenAI(base_url=os.environ["EURECOM_LLM_URL"], api_key=os.environ["EURECOM_LLM_KEY"])
MODEL = os.environ["EURECOM_LLM_MODEL"]


def parse_json(content):
    start = content.find("{")
    end = content.rfind("}")
    return json.loads(content[start:end + 1])


def clean(value):
    if value is None or str(value).strip().lower() in ("", "null", "none"):
        return None
    return str(value).strip()


def validate(answer, record):
    fact_type = clean(answer.get("fact_type"))
    sentence = clean(answer.get("sentence"))
    if fact_type is not None and sentence is None:
        raise ValueError("fact_type without sentence")
    if sentence is not None and fact_type is None:
        raise ValueError("sentence without fact_type")
    event_date = clean(answer.get("event_date"))
    if event_date is not None:
        if not re.fullmatch(r"\d{4}(-\d{2}(-\d{2})?)?", event_date):
            raise ValueError(f"bad event_date {event_date}")
        if len(event_date) == 10 and date.fromisoformat(event_date) > date.fromisoformat(record["published"]):
            raise ValueError(f"event_date {event_date} after publication {record['published']}")
    if not isinstance(answer.get("retrospective"), bool):
        raise ValueError("retrospective must be a boolean")
    return {
        "fact_type": fact_type.lower() if fact_type else None,
        "sentence": sentence,
        "event_date": event_date,
        "retrospective": answer["retrospective"],
        "thoughts": answer.get("thoughts"),
    }


def generate(record):
    prompt = USER_PROMPT.format(
        title=record["title"],
        source=record["source"],
        published=record["published"],
        content=record["text"][:MAX_CHARS],
    )
    response = client.chat.completions.create(
        model=MODEL,
        temperature=0,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
    )
    return validate(parse_json(response.choices[0].message.content), record)


def main():
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else None
    articles = json.loads(INPUT.read_text(encoding="utf-8"))
    articles = [a for a in articles if a["fetch_status"] == "ok"]
    print(f"{len(articles)} articles with text")
    done = json.loads(CHECKPOINT.read_text(encoding="utf-8")) if CHECKPOINT.exists() else {}

    for record in articles[:limit]:
        if record["id"] in done:
            continue
        result = None
        for attempt in range(3):
            try:
                result = generate(record)
                break
            except Exception as error:
                print(f"{record['id']} attempt {attempt + 1} failed: {error}")
                time.sleep(2)
        if result is None:
            print(f"{record['id']} skipped")
            continue
        done[record["id"]] = result
        CHECKPOINT.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
        print(f"{record['id']} [{result['fact_type']}] {result['sentence']}")

    sentences = []
    for record in articles:
        if record["id"] not in done:
            continue
        sentences.append({
            "id": record["id"],
            "source": record["source"],
            "url": record["url"],
            "title": record["title"],
            "published": record["published"],
            **done[record["id"]],
            "manual_check": None,
        })
    OUTPUT.write_text(json.dumps(sentences, indent=2, ensure_ascii=False), encoding="utf-8")

    with_fact = [s for s in sentences if s["sentence"]]
    print(f"Saved {len(sentences)} entries to {OUTPUT}")
    print(f"With a sentence: {len(with_fact)} | retrospective: {sum(s['retrospective'] for s in with_fact)}")


if __name__ == "__main__":
    main()
