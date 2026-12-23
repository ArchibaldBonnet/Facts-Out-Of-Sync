import json
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

import mwparserfromhell
import requests
from mwparserfromhell.nodes import Comment, Heading, Tag, Template, Wikilink
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

ROOT = Path(__file__).resolve().parents[2]
INPUT = ROOT / "data" / "step3" / "facts.json"
DATA = ROOT / "data" / "step3"
OUTPUT = DATA / "anchors.json"
CHECKPOINT = DATA / "anchors_checkpoint.json"

PROMPTS = ROOT / "prompts" / "step3"
WIKIPEDIA_SYSTEM = (PROMPTS / "wikipedia_system.txt").read_text(encoding="utf-8").strip()
WIKIPEDIA_USER = (PROMPTS / "wikipedia_user.txt").read_text(encoding="utf-8").strip()
WIKIDATA_SYSTEM = (PROMPTS / "wikidata_system.txt").read_text(encoding="utf-8").strip()
WIKIDATA_USER = (PROMPTS / "wikidata_user.txt").read_text(encoding="utf-8").strip()
KEYWORDS_SYSTEM = (PROMPTS / "keywords_system.txt").read_text(encoding="utf-8").strip()
KEYWORDS_USER = (PROMPTS / "keywords_user.txt").read_text(encoding="utf-8").strip()

WIKIPEDIA_API = "https://en.wikipedia.org/w/api.php"
WIKIDATA_API = "https://www.wikidata.org/w/api.php"
HEADERS = {"User-Agent": "Facts-Out-Of-Sync/1.0 (EURECOM student project; https://github.com/ArchibaldBonnet/Facts-Out-Of-Sync)"}
PAUSE = 1
ATTEMPTS = 3
PROBE_DAYS = [1, 7, 30, 365]
CONTEXT_LINES = 2
MAX_EXCERPT = 30000
MAX_LEAD = 12000
MAX_KEYWORDS = 10
LABEL_BATCH = 50
STRUCTURED_TEMPLATES = re.compile(r"infobox|bracket|round ?robin", re.IGNORECASE)
NAVIGATION_TEMPLATES = re.compile(r"navbox|sidebar", re.IGNORECASE)
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]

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


def ask(system, user):
    throttle()
    response = client.chat.completions.create(
        model=MODEL,
        temperature=0,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
    )
    return parse_json(response.choices[0].message.content)


def get(api, params):
    for attempt in range(ATTEMPTS):
        try:
            response = requests.get(api, params={**params, "format": "json", "formatversion": 2, "maxlag": 5}, headers=HEADERS, timeout=60)
            time.sleep(PAUSE)
            response.raise_for_status()
            data = response.json()
            if "error" in data:
                raise RuntimeError(data["error"].get("info"))
            return data
        except Exception as error:
            print(f"    request attempt {attempt + 1}: {error}")
            time.sleep(10)
    raise RuntimeError(f"request failed: {params}")


def probe_times(event_date):
    parts = [int(p) for p in event_date.split("-")] + [1, 1]
    base = datetime(parts[0], parts[1], parts[2], tzinfo=timezone.utc)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    times = [base + timedelta(days=d) for d in PROBE_DAYS if base + timedelta(days=d) < now]
    return times + [now]


def stamp(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def revision_at(api, title, moment):
    data = get(api, {"action": "query", "prop": "revisions", "titles": title, "redirects": 1,
                     "rvprop": "ids|timestamp|tags|content", "rvslots": "main",
                     "rvdir": "older", "rvstart": stamp(moment), "rvlimit": 1})
    page = data["query"]["pages"][0]
    if page.get("missing") or not page.get("revisions"):
        return None
    revision = page["revisions"][0]
    return {"revid": revision["revid"], "parentid": revision.get("parentid"), "timestamp": revision["timestamp"],
            "tags": revision.get("tags", []), "content": revision["slots"]["main"]["content"]}


def date_keys(event_date):
    parts = event_date.split("-")
    if len(parts) != 3:
        return set()
    year, month, day = int(parts[0]), MONTHS[int(parts[1]) - 1], int(parts[2])
    return {f"{day} {month} {year}".lower(), f"{month} {day}, {year}".lower(), event_date}


def fold(text):
    return "".join(c for c in unicodedata.normalize("NFKD", str(text)) if not unicodedata.combining(c)).lower()


def relation_keywords(fact):
    answer = ask(KEYWORDS_SYSTEM, KEYWORDS_USER.format(
        sentence=fact["sentence"], subject=fact["subject"], relation=fact["relation"], object=fact["object"]))
    terms = answer.get("keywords") if isinstance(answer.get("keywords"), list) else []
    return [t.strip() for t in terms if isinstance(t, str) and 0 < len(t.strip()) <= 40][:MAX_KEYWORDS]


def phrase_keys(phrases):
    keys = set()
    for phrase in phrases:
        tokens = re.findall(r"[^\W_]+", fold(phrase))
        if len(tokens) == 1 and len(tokens[0]) >= 4:
            keys.add(tokens[0])
        if len(tokens) > 1:
            keys.add("".join(tokens))
            keys.update(a + b for a, b in zip(tokens, tokens[1:]) if len(a + b) >= 6)
    return keys


def value_keys(fact):
    full, words, numbers = set(), set(), set()
    for value in (fact["object"], fact["answer"]):
        if not value:
            continue
        value = fold(str(value).strip())
        full.add(value)
        words.update(w for w in re.findall(r"[^\W\d_]+", value) if len(w) > 3)
        digits = re.sub(r"\D", "", value)
        if not re.search(r"[^\W\d_]", value) and len(digits) >= 4:
            numbers.add(digits)
    return full, words, numbers


def excerpt(wikitext, fact, keywords):
    lines = wikitext.split("\n")
    folded = [fold(line) for line in lines]
    squashed = [re.sub(r"[\W_]+", "", line) for line in folded]
    compact = [re.sub(r"[,.\s]", "", line) for line in lines]
    full, words, numbers = value_keys(fact)
    relations = phrase_keys([fact["relation"]] + keywords)
    dates = date_keys(fact["event_date"])
    lead = next((i for i, line in enumerate(lines) if line.lstrip().startswith("==")), len(lines))
    everywhere = range(len(lines))
    tiers = [
        list(range(lead)),
        [i for i in everywhere if any(v in folded[i] for v in full) or any(n in compact[i] for n in numbers)],
        [i for i in everywhere if any(k in squashed[i] for k in relations)],
        [i for i in everywhere if any(d in folded[i] for d in dates)],
        [i for i in everywhere if any(w in folded[i] for w in words)],
    ]
    chosen, size = set(), 0
    for level, tier in enumerate(tiers):
        for i in tier:
            block = [i] if level == 0 else range(max(0, i - CONTEXT_LINES), min(len(lines), i + CONTEXT_LINES + 1))
            new = [j for j in block if j not in chosen]
            cost = sum(len(lines[j]) + 8 for j in new)
            if size + cost > (MAX_LEAD if level == 0 else MAX_EXCERPT):
                continue
            chosen.update(new)
            size += cost
    return lines, "\n".join(f"[{i}] {lines[i]}" for i in sorted(chosen))


def check_anchor(lines, number, anchor):
    if anchor is None or number is None:
        return None
    if type(number) is not int or not 0 <= number < len(lines) or anchor not in lines[number]:
        print(f"    invalid anchor at line {number}: {anchor}")
        return None
    return anchor


def node_spans(wikitext):
    spans, position = [], 0
    for node in mwparserfromhell.parse(wikitext).nodes:
        size = len(str(node))
        spans.append((position, position + size, node))
        position += size
    return spans


def classify(lines, spans, number, anchor):
    offset = sum(len(line) + 1 for line in lines[:number]) + lines[number].index(anchor)
    node = next((n for start, end, n in spans if start <= offset < end), None)
    if isinstance(node, Tag) and str(node.tag).lower() == "table":
        return "table"
    if isinstance(node, Template):
        if STRUCTURED_TEMPLATES.search(str(node.name)):
            return "table"
        if "\n" in str(node):
            named = sum(1 for param in node.params if param.showkey)
            if named >= 2 and not NAVIGATION_TEMPLATES.search(str(node.name)):
                return "table"
            return "other_template"
    if isinstance(node, Tag) and str(node.tag).lower() == "ref":
        return "reference"
    if isinstance(node, Wikilink) and str(node.title).strip().lower().startswith(("file:", "image:")):
        return "caption"
    if isinstance(node, (Heading, Comment)) or node is None:
        return "other"
    if lines[number].lstrip().startswith(("*", "#", ";", ":")):
        return "list"
    return "text"


def wikipedia_probe(fact, revision, keywords):
    lines, text = excerpt(revision["content"], fact, keywords)
    result = {"revid": revision["revid"], "timestamp": revision["timestamp"], "excerpt_lines": text.count("\n") + 1 if text else 0,
              "mentions": [], "thoughts": None}
    if not text:
        return result
    answer = ask(WIKIPEDIA_SYSTEM, WIKIPEDIA_USER.format(
        sentence=fact["sentence"], subject=fact["subject"], relation=fact["relation"],
        object=fact["object"], event_date=fact["event_date"], title=fact["wikipedia_title"], excerpt=text))
    result["thoughts"] = answer.get("thoughts")
    mentions = answer.get("mentions") if isinstance(answer.get("mentions"), list) else []
    spans = node_spans(revision["content"])
    for mention in mentions:
        if not isinstance(mention, dict):
            continue
        anchor = check_anchor(lines, mention.get("line"), mention.get("anchor"))
        value = mention.get("value")
        if not anchor:
            continue
        if not isinstance(value, str) or not value or value not in anchor:
            print(f"    invalid value: {value} not in {anchor}")
            continue
        result["mentions"].append({"line": mention["line"], "anchor": anchor, "value": value,
                                   "matches_fact": mention.get("matches_fact") is True,
                                   "kind": classify(lines, spans, mention["line"], anchor)})
    return result


def find_wikipedia(fact, keywords):
    probes, found, conflicts = [], {"text": None, "table": None}, []
    last = None
    for moment in probe_times(fact["event_date"]):
        revision = revision_at(WIKIPEDIA_API, fact["wikipedia_title"], moment)
        if revision is None or revision["revid"] == last:
            continue
        last = revision["revid"]
        probe = wikipedia_probe(fact, revision, keywords)
        probe["probe_time"] = stamp(moment)
        probes.append(probe)
        print(f"    wikipedia {probe['probe_time']} rev {probe['revid']}: "
              f"{[(m['kind'], 'same' if m['matches_fact'] else 'different') for m in probe['mentions']]}")
        for kind in ("text", "table"):
            mention = next((m for m in probe["mentions"] if m["kind"] == kind and m["matches_fact"]), None)
            if found[kind] is None and mention:
                found[kind] = {"probe_time": probe["probe_time"], "revid": probe["revid"], "timestamp": probe["timestamp"],
                               "anchor": mention["anchor"], "line": mention["line"], "value": mention["value"]}
        for mention in probe["mentions"]:
            if not mention["matches_fact"] and mention["kind"] in ("text", "table") \
                    and (mention["kind"], mention["value"]) not in {(c["kind"], c["value"]) for c in conflicts}:
                conflicts.append({"kind": mention["kind"], "value": mention["value"], "anchor": mention["anchor"],
                                  "probe_time": probe["probe_time"], "revid": probe["revid"], "timestamp": probe["timestamp"]})
        if found["text"] and found["table"]:
            break
    return {"text": found["text"], "table": found["table"], "conflicts": conflicts, "probes": probes}


def snak_value(snak):
    if snak.get("snaktype") != "value":
        return snak.get("snaktype")
    kind, value = snak["datavalue"]["type"], snak["datavalue"]["value"]
    if kind == "wikibase-entityid":
        return value["id"]
    if kind == "quantity":
        return value["amount"]
    if kind == "time":
        return value["time"]
    if kind == "monolingualtext":
        return value["text"]
    if kind == "globecoordinate":
        return f"{value['latitude']},{value['longitude']}"
    return str(value)


def labels(ids, cache):
    missing = [i for i in ids if i not in cache]
    for start in range(0, len(missing), LABEL_BATCH):
        batch = missing[start:start + LABEL_BATCH]
        data = get(WIKIDATA_API, {"action": "wbgetentities", "ids": "|".join(batch), "props": "labels", "languages": "en"})
        for key, entity in data.get("entities", {}).items():
            cache[key] = entity.get("labels", {}).get("en", {}).get("value", key)
        for key in batch:
            cache.setdefault(key, key)
    return cache


def statements(claims):
    rows = []
    for prop, group in claims.items():
        for statement in group:
            snak = statement["mainsnak"]
            if snak.get("datatype") == "external-id":
                continue
            qualifiers = [(qp, snak_value(q)) for qp, qs in statement.get("qualifiers", {}).items() for q in qs]
            rows.append({"id": statement["id"], "property": prop, "value": snak_value(snak),
                         "rank": statement.get("rank"), "qualifiers": qualifiers})
    return rows


def describe(rows, cache):
    is_id = re.compile(r"^[PQ]\d+$")
    ids = {r["property"] for r in rows} | {r["value"] for r in rows if is_id.match(str(r["value"]))}
    ids |= {qp for r in rows for qp, _ in r["qualifiers"]} | {qv for r in rows for _, qv in r["qualifiers"] if is_id.match(str(qv))}
    labels(sorted(ids), cache)

    def show(value):
        return f"{value} ({cache[value]})" if is_id.match(str(value)) else str(value)

    listing = []
    for r in rows:
        qualifiers = "; ".join(f"{show(qp)} = {show(qv)}" for qp, qv in r["qualifiers"])
        listing.append(f"{r['property']} ({cache[r['property']]}) = {show(r['value'])} [rank: {r['rank']}]" + (f" {{{qualifiers}}}" if qualifiers else ""))
    return "\n".join(listing)


def wikidata_probe(fact, revision, cache):
    entity = json.loads(revision["content"])
    rows = statements(entity.get("claims", {}))
    result = {"revid": revision["revid"], "timestamp": revision["timestamp"], "statements": len(rows),
              "statement": None, "others": [], "thoughts": None}
    if not rows:
        return result
    label = entity.get("labels", {}).get("en", {}).get("value", fact["wikidata_id"])
    answer = ask(WIKIDATA_SYSTEM, WIKIDATA_USER.format(
        sentence=fact["sentence"], subject=fact["subject"], relation=fact["relation"],
        object=fact["object"], event_date=fact["event_date"], qid=fact["wikidata_id"], label=label,
        statements=describe(rows, cache)))
    result["thoughts"] = answer.get("thoughts")

    def find(prop, value):
        match = [r for r in rows if r["property"] == prop and str(r["value"]) == str(value)]
        if not match:
            print(f"    invalid statement: {prop} = {value}")
            return None
        return {"statement_id": match[0]["id"], "property": match[0]["property"], "value": match[0]["value"],
                "property_label": cache.get(match[0]["property"]), "value_label": cache.get(str(match[0]["value"]))}

    if answer.get("present"):
        result["statement"] = find(answer.get("property"), answer.get("value"))
    others = answer.get("other_statements") if isinstance(answer.get("other_statements"), list) else []
    for other in others:
        if isinstance(other, dict):
            found = find(other.get("property"), other.get("value"))
            if found:
                result["others"].append(found)
    return result


def find_wikidata(fact, cache):
    probes, found, conflicts, last = [], None, [], None
    for moment in probe_times(fact["event_date"]):
        revision = revision_at(WIKIDATA_API, fact["wikidata_id"], moment)
        if revision is None or revision["revid"] == last:
            continue
        last = revision["revid"]
        probe = wikidata_probe(fact, revision, cache)
        probe["probe_time"] = stamp(moment)
        probes.append(probe)
        print(f"    wikidata {probe['probe_time']} rev {probe['revid']}: statement={probe['statement'] is not None} others={len(probe['others'])}")
        for other in probe["others"]:
            if other["statement_id"] not in {c["statement_id"] for c in conflicts}:
                conflicts.append({**other, "probe_time": probe["probe_time"], "revid": probe["revid"], "timestamp": probe["timestamp"]})
        if probe["statement"]:
            found = {"probe_time": probe["probe_time"], "revid": probe["revid"], "timestamp": probe["timestamp"], **probe["statement"]}
            break
    return {"statement": found, "conflicts": conflicts, "probes": probes}


def main():
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else None
    DATA.mkdir(parents=True, exist_ok=True)
    facts = [p for p in json.loads(INPUT.read_text(encoding="utf-8")) if p["wikidata_id"]]
    print(f"{len(facts)} facts with a page")
    done = json.loads(CHECKPOINT.read_text(encoding="utf-8")) if CHECKPOINT.exists() else {}
    cache = {}

    for fact in facts[:limit]:
        if fact["id"] in done:
            continue
        print(f"{fact['id']} {fact['sentence'][:100]}")
        entry = None
        for attempt in range(3):
            try:
                keywords = relation_keywords(fact)
                print(f"    keywords: {keywords}")
                entry = {"keywords": keywords, "wikipedia": find_wikipedia(fact, keywords), "wikidata": find_wikidata(fact, cache)}
                break
            except Exception as error:
                print(f"{fact['id']} attempt {attempt + 1} failed: {error}")
                time.sleep(10)
        if entry is None:
            print(f"{fact['id']} skipped")
            continue
        done[fact["id"]] = entry
        CHECKPOINT.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")

    anchors = []
    for fact in facts:
        if fact["id"] not in done:
            continue
        anchors.append({
            "id": fact["id"],
            "sentence": fact["sentence"],
            "subject": fact["subject"],
            "relation": fact["relation"],
            "object": fact["object"],
            "event_date": fact["event_date"],
            "wikipedia_title": fact["wikipedia_title"],
            "wikipedia_url": fact["wikipedia_url"],
            "wikidata_id": fact["wikidata_id"],
            "duplicates": fact["duplicates"],
            **done[fact["id"]],
        })
    OUTPUT.write_text(json.dumps(anchors, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved {len(anchors)} entries to {OUTPUT}")
    print(f"Text anchor: {sum(1 for a in anchors if a['wikipedia']['text'])} | "
          f"Table anchor: {sum(1 for a in anchors if a['wikipedia']['table'])} | "
          f"Wikidata statement: {sum(1 for a in anchors if a['wikidata']['statement'])}")


if __name__ == "__main__":
    main()
