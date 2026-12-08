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

PROMPTS = Path(__file__).resolve().parents[2] / "prompts" / "step1"
SYSTEM_PROMPT = (PROMPTS / "sentences_system.txt").read_text(encoding="utf-8").strip()
USER_PROMPT = (PROMPTS / "sentences_user.txt").read_text(encoding="utf-8").strip()

FACT_FIELDS = ["fact_type", "sentence", "question", "answer", "subject", "relation", "object", "event_date", "date_basis", "evidence"]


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
    if fields["date_basis"] not in ("article", "published"):
        raise ValueError(f"bad date_basis {fields['date_basis']}")
    if normalize(fields["answer"]) in normalize(fields["question"]):
        raise ValueError("answer leaked in question")
    answer_value = normalize(fields["answer"])
    object_value = normalize(fields["object"])
    if answer_value not in object_value and object_value not in answer_value:
        raise ValueError(f"answer {fields['answer']} differs from object {fields['object']}")
    result["fact_type"] = fields["fact_type"].lower()
    result["relation"] = fields["relation"].lower()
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
