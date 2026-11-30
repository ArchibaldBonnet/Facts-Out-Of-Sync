import json
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

DATA = Path(__file__).resolve().parents[2] / "data" / "step1"
INPUT = DATA / "raw_news.json"
OUTPUT = DATA / "triaged_news.json"
CHECKPOINT = DATA / "triage_checkpoint.json"
BATCH_SIZE = 50
REJECT_REASONS = {"no_fact", "media_or_stats_page", "retrospective", "roundup", "no_named_subject", "intermediate_result"}

SYSTEM_PROMPT = """You screen tennis news headlines to build a dataset of factual updates.
For each numbered headline, decide whether it reports a concrete, verifiable fact about the real world that is WORTHY of being recorded on Wikipedia or Wikidata, i.e. a fact that would require updating an encyclopedia article, an infobox or a knowledge graph once it happens.
You decide yourself which kinds of facts qualify: do not limit yourself to a predefined list.

Always set keep to false, with the matching reject_reason, in these cases:
- no_fact: interviews, quotes and reactions, previews, predictions, opinions, schedules, tickets, promotions, and facts that have not happened yet (races still in progress, announcements of what someone is "set to", "could" or "eyes" doing)
- media_or_stats_page: the headline points to a video, photo gallery, highlights, best shots, press conference, live score or match tracker, head-to-head page, statistics page or player profile page, even if it mentions a result
- intermediate_result: a match result that is not the final outcome of a tournament or event (group or round-robin matches, early rounds, quarter-finals, semi-finals, reaching or advancing to the final, booking a spot); only a title won or a final won counts as a result to keep
- retrospective: the headline recalls a past event instead of reporting news (flashback, throwback, anniversary, "on this day", "years ago", history series, best-of lists, year-in-review recaps)
- roundup: the headline gathers several unrelated facts about different players or tournaments (weekly wraps, round-ups, "X wins A, Y claims B")
- no_named_subject: the headline does not name the specific player, team, tournament or award the fact is about

If none of these cases applies and you are unsure whether the fact is worthy, keep the headline: the full article will be checked later.
When keep is true, give fact_type: a short label in your own words (2 to 4 words) describing the kind of fact, and set reject_reason to null.
When keep is false, set fact_type to null.
Return only JSON: {"results": [{"id": 1, "keep": true, "fact_type": "...", "reject_reason": null}, ...]}
with exactly one entry per headline, using the same numbers."""

client = OpenAI(base_url=os.environ["EURECOM_LLM_URL"], api_key=os.environ["EURECOM_LLM_KEY"])
MODEL = os.environ["EURECOM_LLM_MODEL"]


def parse_json(content):
    start = content.find("{")
    end = content.rfind("}")
    return json.loads(content[start:end + 1])


def ask(batch):
    headlines = "\n".join(f"{i}. {record['title']}" for i, record in enumerate(batch, start=1))
    response = client.chat.completions.create(
        model=MODEL,
        temperature=0,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": headlines},
        ],
    )
    results = parse_json(response.choices[0].message.content)["results"]
    decisions = {int(result["id"]): result for result in results}
    if set(decisions) != set(range(1, len(batch) + 1)):
        raise ValueError("ids do not match the batch")
    for result in decisions.values():
        if not isinstance(result.get("keep"), bool):
            raise ValueError("keep must be a boolean")
        if result["keep"] and not str(result.get("fact_type") or "").strip():
            raise ValueError("kept headline without fact_type")
        if not result["keep"] and result.get("reject_reason") not in REJECT_REASONS:
            raise ValueError(f"unknown reject_reason {result.get('reject_reason')}")
    return decisions


def main():
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else None
    news = json.loads(INPUT.read_text(encoding="utf-8"))
    done = json.loads(CHECKPOINT.read_text(encoding="utf-8")) if CHECKPOINT.exists() else {}
    batches = [news[i:i + BATCH_SIZE] for i in range(0, len(news), BATCH_SIZE)][:limit]

    for index, batch in enumerate(batches):
        if str(index) in done:
            continue
        decisions = None
        for attempt in range(3):
            try:
                decisions = ask(batch)
                break
            except Exception as error:
                print(f"Batch {index + 1} attempt {attempt + 1} failed: {error}")
                time.sleep(2)
        if decisions is None:
            print(f"Batch {index + 1} skipped")
            continue
        done[str(index)] = [
            {
                "id": record["id"],
                "keep": decisions[i]["keep"],
                "fact_type": str(decisions[i]["fact_type"]).strip().lower() if decisions[i]["keep"] else None,
                "reject_reason": None if decisions[i]["keep"] else decisions[i]["reject_reason"],
            }
            for i, record in enumerate(batch, start=1)
        ]
        CHECKPOINT.write_text(json.dumps(done), encoding="utf-8")
        print(f"Batch {index + 1}/{len(batches)} done")

    by_id = {decision["id"]: decision for batch in done.values() for decision in batch}
    for record in news:
        decision = by_id.get(record["id"])
        record["triage_keep"] = decision["keep"] if decision else None
        record["triage_fact_type"] = decision["fact_type"] if decision else None
        record["triage_reject_reason"] = decision["reject_reason"] if decision else None
    OUTPUT.write_text(json.dumps(news, indent=2, ensure_ascii=False), encoding="utf-8")
    kept = [record for record in news if record["triage_keep"]]
    print(f"Kept {len(kept)} news out of {len(by_id)} triaged ({len(news)} total)")
    counts = {}
    for record in kept:
        counts[record["triage_fact_type"]] = counts.get(record["triage_fact_type"], 0) + 1
    print("Top fact types:", sorted(counts.items(), key=lambda item: -item[1])[:20])
    reasons = {}
    for record in news:
        if record["triage_keep"] is False:
            reasons[record["triage_reject_reason"]] = reasons.get(record["triage_reject_reason"], 0) + 1
    print("Reject reasons:", reasons)


if __name__ == "__main__":
    main()
