import json
import os
import sys
import time
from collections import defaultdict
from datetime import date
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

ROOT = Path(__file__).resolve().parents[2]
INPUT = ROOT / "data" / "step2" / "pages.json"
DATA = ROOT / "data" / "step3"
OUTPUT = DATA / "facts.json"
CHECKPOINT = DATA / "dedup_checkpoint.json"

PROMPTS = ROOT / "prompts" / "step3"
SYSTEM_PROMPT = (PROMPTS / "dedup_system.txt").read_text(encoding="utf-8").strip()
USER_PROMPT = (PROMPTS / "dedup_user.txt").read_text(encoding="utf-8").strip()

WINDOW_DAYS = 7

client = OpenAI(base_url=os.environ["EURECOM_LLM_URL"], api_key=os.environ["EURECOM_LLM_KEY"], timeout=900, max_retries=0)
MODEL = os.environ["EURECOM_LLM_MODEL"]
REQUESTS_PER_MINUTE = 12
last_call = 0.0


def throttle():
    global last_call
    wait = 60 / REQUESTS_PER_MINUTE - (time.monotonic() - last_call)
    if wait > 0:
        time.sleep(wait)
    last_call = time.monotonic()


def parse_json(content):
    start = content.find("{")
    end = content.rfind("}")
    return json.loads(content[start:end + 1])


def to_date(event_date):
    parts = [int(p) for p in event_date.split("-")] + [1, 1]
    return date(parts[0], parts[1], parts[2])


def candidate_groups(facts):
    by_key = defaultdict(list)
    for fact in facts:
        by_key[(fact["wikidata_id"], str(fact["object"]).strip().lower())].append(fact)
    groups = []
    for members in by_key.values():
        members.sort(key=lambda f: (to_date(f["event_date"]), f["id"]))
        current = [members[0]]
        for fact in members[1:]:
            if (to_date(fact["event_date"]) - to_date(current[-1]["event_date"])).days <= WINDOW_DAYS:
                current.append(fact)
            else:
                groups.append(current)
                current = [fact]
        groups.append(current)
    return groups


def split(group):
    listing = "\n".join(
        f"{i}. [{f['id']}] {f['sentence']} | TRIPLE: ({f['subject']}, {f['relation']}, {f['object']}) | EVENT DATE: {f['event_date']}"
        for i, f in enumerate(group, start=1)
    )
    throttle()
    response = client.chat.completions.create(
        model=MODEL,
        temperature=0,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": USER_PROMPT.format(page=group[0]["wikipedia_title"], facts=listing)},
        ],
    )
    answer = parse_json(response.choices[0].message.content)
    clusters = answer.get("clusters")
    numbers = sorted(n for cluster in clusters for n in cluster)
    if numbers != list(range(1, len(group) + 1)):
        raise ValueError(f"clusters are not a partition: {clusters}")
    return clusters, answer.get("thoughts")


def representative(cluster):
    return sorted(cluster, key=lambda f: (f["event_date"].count("-") < 2, to_date(f["event_date"]), f["id"]))[0]


def main():
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else None
    DATA.mkdir(parents=True, exist_ok=True)
    facts = [p for p in json.loads(INPUT.read_text(encoding="utf-8")) if p["wikidata_id"]]
    groups = candidate_groups(facts)
    multiple = [g for g in groups if len(g) > 1]
    print(f"{len(facts)} facts | {len(groups)} candidate groups | {len(multiple)} groups to check with the LLM")
    done = json.loads(CHECKPOINT.read_text(encoding="utf-8")) if CHECKPOINT.exists() else {}

    for group in multiple[:limit]:
        key = "|".join(f["id"] for f in group)
        if key in done:
            continue
        result = None
        for attempt in range(3):
            try:
                clusters, thoughts = split(group)
                result = {"clusters": clusters, "thoughts": thoughts}
                break
            except Exception as error:
                print(f"{key} attempt {attempt + 1} failed: {error}")
                time.sleep(10)
        if result is None:
            print(f"{key} skipped")
            continue
        done[key] = result
        CHECKPOINT.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
        print(f"{group[0]['wikipedia_title']} | {group[0]['object']}")
        for cluster in result["clusters"]:
            print(f"    same fact: {[group[n - 1]['id'] for n in cluster]}")

    kept = []
    for group in groups:
        key = "|".join(f["id"] for f in group)
        clusters = done[key]["clusters"] if key in done else [[n] for n in range(1, len(group) + 1)]
        for cluster in clusters:
            members = [group[n - 1] for n in cluster]
            chosen = representative(members)
            kept.append({**chosen, "duplicates": [f["id"] for f in members if f["id"] != chosen["id"]]})
    kept.sort(key=lambda f: [f2["id"] for f2 in facts].index(f["id"]))
    OUTPUT.write_text(json.dumps(kept, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved {len(kept)} facts to {OUTPUT} ({len(facts) - len(kept)} duplicates removed)")


if __name__ == "__main__":
    main()
