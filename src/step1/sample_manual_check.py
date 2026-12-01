import csv
import json
import random
import sys
from collections import defaultdict
from pathlib import Path

DATA = Path(__file__).resolve().parents[2] / "data" / "step1"
INPUT = DATA / "sentences.json"
OUTPUT = DATA / "manual_check_sample.csv"
SAMPLE_SIZE = 110
SEED = 42

COLUMNS = [
    "id", "source", "published", "url", "title",
    "fact_type", "sentence", "question", "answer",
    "subject", "relation", "object", "qualifiers", "previous_value",
    "change_type", "event_date", "date_basis", "evidence_source", "evidence",
    "manual_check", "reject_reason", "comment",
]


def period(card):
    year = int((card["event_date"] or card["published"])[:4])
    if year <= 2021:
        return "2016-2021"
    if year <= 2023:
        return "2022-2023"
    return "2024-2026"


def allocate(strata, size):
    total = sum(len(cards) for cards in strata.values())
    quotas = {key: size * len(cards) / total for key, cards in strata.items()}
    counts = {key: int(quota) for key, quota in quotas.items()}
    remaining = size - sum(counts.values())
    for key in sorted(quotas, key=lambda key: quotas[key] - counts[key], reverse=True)[:remaining]:
        counts[key] += 1
    return counts


def main():
    size = int(sys.argv[1]) if len(sys.argv) > 1 else SAMPLE_SIZE
    if OUTPUT.exists():
        print(f"{OUTPUT} already exists: delete it first to draw a new sample")
        return
    cards = [card for card in json.loads(INPUT.read_text(encoding="utf-8")) if card["sentence"]]
    strata = defaultdict(list)
    for card in cards:
        strata[(card["source"], period(card))].append(card)

    rng = random.Random(SEED)
    sample = []
    counts = allocate(strata, size)
    for key in sorted(counts):
        population = sorted(strata[key], key=lambda card: card["id"])
        sample.extend(rng.sample(population, counts[key]))
    sample.sort(key=lambda card: (card["source"], card["published"]))

    with OUTPUT.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=COLUMNS, delimiter=";", extrasaction="ignore")
        writer.writeheader()
        for card in sample:
            writer.writerow({
                **card,
                "qualifiers": json.dumps(card["qualifiers"], ensure_ascii=False),
                "manual_check": "",
                "reject_reason": "",
                "comment": "",
            })

    print(f"{len(cards)} cards with a fact, {len(sample)} sampled to {OUTPUT}")
    for key in sorted(counts):
        print(f"  {key[0]:16} {key[1]}: {counts[key]:3} of {len(strata[key])}")


if __name__ == "__main__":
    main()
