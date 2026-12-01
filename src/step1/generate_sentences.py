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

SYSTEM_PROMPT = """You are an assistant helping to extract temporal factual updates about professional tennis from news articles. Your goal is to identify and extract the single most important fact reported in the news article provided to you. ONLY extract information that is explicitly stated in the article. DO NOT RESPOND with your own knowledge, only respond BASED on information provided in the text."""

USER_PROMPT = """NEWS TITLE: {title}

NEWS SOURCE: {source}

NEWS ARTICLE DATE: {published}

NEWS ARTICLE CONTENT: {content}


Your goal is to be an EXTRACTOR that identifies the single most important temporal factual update reported in the news article above. A temporal factual update is a concrete, verifiable fact that became true at a specific date and that would require updating an encyclopedia article, an infobox, a table or a knowledge graph such as Wikidata (for example a tournament winner, a ranking position reached, a total prize money announced, a coach appointed or dismissed, a retirement, an award, a change of venue, surface or category). These are examples, not a closed list: you decide yourself which fact qualifies. The fact must have already happened when the article was published. Results of matches that are not finals, statistics of a single match, quotes, opinions, predictions, projections, plans, schedules, entries or seedings for future events, and temporary situations such as injuries or withdrawals do not qualify. If the article reports several facts, choose only one and keep it atomic: one subject, one relation and one value. If the main news of the article, the one announced in its title, does not qualify, do not fall back on a secondary fact: set every field to null.

Write this fact as ONE declarative English sentence that can be understood without the article:
- use full player names (first name and last name)
- use the full tournament edition and event name (e.g. "the 2024 Australian Open men's singles")
- include the exact values stated in the article (names, numbers, amounts with currency, places)
- include the date of the event, as precise as the article allows

Then turn the same fact into one question-answer pair:
- the question can be understood without the article and never mentions "the article", "the report" or "the news"
- the question is in the past tense and contains the date, year or tournament edition, so that its answer never changes over time
- the question does not contain the answer and is not a yes/no question
- the answer is short and verifiable: a name, a number with its unit or currency, a place or a date
- the answer is a single value, not a list, and it is exactly the same value as the object of the triple below

Then write the same fact as a triple that could be stored in a table or a knowledge graph:
- subject: the entity the fact is about (a player, a tournament edition, a tournament, an organisation)
- relation: a short lowercase phrase in your own words (e.g. "winner", "total prize money", "ranking", "coach")
- object: the value
- qualifiers: extra details a knowledge graph would store with the fact, or an empty object; use only these snake_case keys when they apply: point_in_time, edition, event, location, currency, runner_up

previous_value is the value this fact replaced if the article states it explicitly (e.g. the former world No. 1, the former coach, last year's prize money), otherwise null.

change_type is "one_time" if the value can never change later (e.g. the winner of a past edition, a retirement) and "recurring" if it is expected to change again (e.g. a ranking, a coach, a prize money of future editions).

date_basis is "article" if the event date is stated in the article content and "published" if you used the article date because the content gives no date.

evidence is one sentence copied exactly from the article content that explicitly states the answer, or the news title if the content does not state it.

You MUST NOT draw any inferences on your own based on the article content. If a detail is not in the article, leave it out. If the article does not report such a fact, set every field to null except thoughts and retrospective.

retrospective is true if the article recalls a past event (anniversary, flashback, "on this day", history series) instead of reporting news.

Good question: "Who won the 2025 Wimbledon men's singles title?"
Bad question: "Who won the final described in the article?" (refers to the article)
Bad question: "Did Jannik Sinner win the 2025 Wimbledon men's singles title?" (yes/no, contains the answer)
Bad question: "Who is the current world No. 1?" (no date, the answer changes over time)
Good question and triple for a ranking: "Who finished 2026 as the ATP year-end No. 1?" -> answer "Alexander Zverev", triple ("2026 ATP year-end No. 1", "player", "Alexander Zverev"); the answer and the object are always the same value

You should only respond in JSON format as described below and ensure the response can be parsed by Python json.loads.
Response Format:
{{
    "thoughts": "Concise justification of which fact was chosen and where it appears in the article.",
    "fact_type": "A short label in your own words (2 to 4 words) for the kind of fact, or null",
    "sentence": "The declarative sentence, or null",
    "question": "The question, or null",
    "answer": "The short answer, or null",
    "subject": "The subject of the triple, or null",
    "relation": "The relation of the triple, or null",
    "object": "The object of the triple, or null",
    "qualifiers": {{}},
    "previous_value": null,
    "change_type": "one_time, recurring, or null",
    "event_date": "Date of the event as YYYY-MM-DD, YYYY-MM or YYYY, or null",
    "date_basis": "article, published, or null",
    "evidence": "The supporting sentence copied from the article, or null",
    "retrospective": false
}}"""

FACT_FIELDS = ["fact_type", "sentence", "question", "answer", "subject", "relation", "object", "change_type", "event_date", "date_basis", "evidence"]


class Rejected(ValueError):
    def __init__(self, message, content):
        super().__init__(message)
        self.content = content


client = OpenAI(base_url=os.environ["EURECOM_LLM_URL"], api_key=os.environ["EURECOM_LLM_KEY"], timeout=900, max_retries=0)
MODEL = os.environ["EURECOM_LLM_MODEL"]


def parse_json(content):
    start = content.find("{")
    end = content.rfind("}")
    return json.loads(content[start:end + 1])


def clean(value):
    if value is None or str(value).strip().lower() in ("", "null", "none"):
        return None
    return str(value).strip()


TYPOGRAPHY = str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-", "\u00a0": " "})


def normalize(text):
    return re.sub(r"\s+", " ", text.translate(TYPOGRAPHY)).strip().lower()


def validate(answer, record):
    fields = {name: clean(answer.get(name)) for name in FACT_FIELDS}
    if not isinstance(answer.get("retrospective"), bool):
        raise ValueError("retrospective must be a boolean")
    result = {
        **fields,
        "qualifiers": None,
        "previous_value": None,
        "evidence_source": None,
        "retrospective": answer["retrospective"],
        "thoughts": answer.get("thoughts"),
    }
    if fields["sentence"] is None:
        return {**result, **{name: None for name in FACT_FIELDS}}
    missing = [name for name in FACT_FIELDS if fields[name] is None and name != "event_date"]
    if missing:
        raise ValueError(f"missing fields {missing}")
    event_date = fields["event_date"]
    if event_date is not None:
        if not re.fullmatch(r"\d{4}(-\d{2}(-\d{2})?)?", event_date):
            raise ValueError(f"bad event_date {event_date}")
        if len(event_date) == 10 and date.fromisoformat(event_date) > date.fromisoformat(record["published"]):
            raise ValueError(f"event_date {event_date} after publication {record['published']}")
    if fields["change_type"] not in ("one_time", "recurring"):
        raise ValueError(f"bad change_type {fields['change_type']}")
    if fields["date_basis"] not in ("article", "published"):
        raise ValueError(f"bad date_basis {fields['date_basis']}")
    if normalize(fields["answer"]) in normalize(fields["question"]):
        raise ValueError("answer leaked in question")
    answer_value = normalize(fields["answer"])
    object_value = normalize(fields["object"])
    if answer_value not in object_value and object_value not in answer_value:
        raise ValueError(f"answer {fields['answer']} differs from object {fields['object']}")
    qualifiers = answer.get("qualifiers")
    if not isinstance(qualifiers, dict):
        raise ValueError("qualifiers must be an object")
    result["fact_type"] = fields["fact_type"].lower()
    result["relation"] = fields["relation"].lower()
    result["qualifiers"] = qualifiers
    result["previous_value"] = clean(answer.get("previous_value"))
    evidence = normalize(fields["evidence"])
    if evidence in normalize(record["text"]):
        result["evidence_source"] = "text"
    elif evidence in normalize(record["title"]):
        result["evidence_source"] = "title"
    return result


def generate(record, previous=None):
    prompt = USER_PROMPT.format(
        title=record["title"],
        source=record["source"],
        published=record["published"],
        content=record["text"],
    )
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": prompt},
    ]
    if previous is not None:
        messages.append({"role": "assistant", "content": previous.content})
        messages.append({"role": "user", "content": f"Your answer was rejected: {previous}. Fix this problem and return the corrected JSON only."})
    response = client.chat.completions.create(model=MODEL, temperature=0, messages=messages)
    content = response.choices[0].message.content
    try:
        return validate(parse_json(content), record)
    except ValueError as error:
        raise Rejected(str(error), content) from error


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
        previous = None
        for attempt in range(3):
            try:
                result = generate(record, previous)
                break
            except Rejected as error:
                print(f"{record['id']} attempt {attempt + 1} rejected: {error}")
                previous = error
            except Exception as error:
                print(f"{record['id']} attempt {attempt + 1} failed: {error}")
                time.sleep(2)
        if result is None:
            print(f"{record['id']} skipped")
            continue
        done[record["id"]] = result
        CHECKPOINT.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
        print(f"{record['id']} [{result['fact_type']}] {result['sentence']}")
        print(f"    Q: {result['question']} -> {result['answer']}")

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
    sources = [s["evidence_source"] for s in with_fact]
    print(f"Evidence in text: {sources.count('text')} | in title: {sources.count('title')} | not found: {sources.count(None)}")


if __name__ == "__main__":
    main()
