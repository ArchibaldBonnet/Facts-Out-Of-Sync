# Facts Out of Sync: Tracking Knowledge Freshness Across Text, Tables, and Knowledge Graphs

EURECOM semester project supervised by Raphaël Troncy, Fanfu Wei and Thibault Ehrhart.

The project studies how a real-world fact (domain: professional tennis) propagates, with delays or inconsistencies, across three modalities:
1. **Wikipedia text** (article prose)
2. **Wikipedia tables** (infoboxes and other semi-structured tables)
3. **Wikidata** (statements and their qualifiers)

Each modality can be `UP_TO_DATE`, `STALE`, `EMPTY`, `INCORRECT` or `UNCERTAIN` for a given fact at a given time.

---

## Pipeline overview

| Step | Goal | Status |
| :--- | :--- | :---: |
| **Step 1** | Collect official tennis news and turn each article into one fact card (sentence, QA pair, triple, date) | Done (manual check in progress) |
| **Step 2** | Find the Wikipedia page and the Wikidata entity related to each fact card | Next |
| **Step 3** | Select the related text passage, table/infobox row and Wikidata statement with its qualifiers | Planned |

---

## Repository structure

```text
.
├── README.md
├── requirements.txt
├── .env                          # LLM API credentials (not committed)
├── prompts/
│   └── step1/
│       ├── triage_system.txt     # System prompt of triage_news.py
│       ├── sentences_system.txt  # System prompt of generate_sentences.py
│       └── sentences_user.txt    # User prompt of generate_sentences.py
├── data/
│   ├── manual/
│   │   └── asynchronous_examples.md     # 10 manually collected asynchronous update examples
│   └── step1/
│       ├── raw_news.json                # Collected news headlines
│       ├── triaged_news.json            # Headlines with the LLM keep/reject decision
│       ├── articles.json                # Full text of the kept articles
│       ├── sentences.json               # One fact card per article
│       └── manual_check_sample.csv      # Sample of fact cards to validate manually
└── src/
    ├── test_llm_connection.py           # Checks the EURECOM LLM API connection
    ├── manual/
    │   └── reproduce_examples.py        # Revision timestamps and delays of the manual examples
    └── step1/
        ├── collect_news.py
        ├── triage_news.py
        ├── fetch_articles.py
        ├── generate_sentences.py
        └── sample_manual_check.py
```

Prompts are stored in `prompts/` as plain text files so they can be edited without touching the code. In `sentences_user.txt`, `{title}`, `{source}`, `{published}` and `{content}` are placeholders filled by Python, and literal braces are doubled (`{{ }}`).

---

## Step 1: from news to fact cards

| Script | Input | Output | What it does |
| :--- | :--- | :--- | :--- |
| `collect_news.py` | – | `raw_news.json` | Queries Google News RSS for the 5 official sources (ATP, Australian Open, Roland Garros, US Open, Wimbledon), 2015–2026, with topic keywords (titles, prize money, rankings, retirements, coaches, venues, awards) |
| `triage_news.py` | `raw_news.json` | `triaged_news.json` | The LLM reads headlines in batches of 50 and keeps those reporting a fact worth recording on Wikipedia/Wikidata (rejects previews, interviews, media pages, non-final results, retrospectives, round-ups, headlines without a named subject) |
| `fetch_articles.py` | `triaged_news.json` | `articles.json` | Decodes the Google News link, downloads the page and extracts the full text with trafilatura (Playwright rendering as a fallback) |
| `generate_sentences.py` | `articles.json` | `sentences.json` | The LLM extracts the single most important temporal fact of each article as a fact card; the card is validated in Python and sent back to the LLM with the error if it is invalid (max 3 attempts) |
| `sample_manual_check.py` | `sentences.json` | `manual_check_sample.csv` | Draws a stratified sample (by source and period) of 110 fact cards for manual validation |

### Fact card fields

| Field | Meaning |
| :--- | :--- |
| `fact_type` | Short label of the kind of fact (e.g. tournament winner) |
| `sentence` | One self-contained declarative sentence |
| `question` / `answer` | Time-independent question and its short answer |
| `subject` / `relation` / `object` | The fact as a triple (`object` = `answer`) |
| `previous_value` | Replaced value, if stated in the article |
| `event_date` / `date_basis` | Date of the event, taken from the article text or from the publication date |
| `evidence` / `evidence_source` | Sentence of the article (or title) that states the answer |
| `retrospective` | True if the article recalls a past event |

### Current numbers

| Stage | Count |
| :--- | ---: |
| Collected headlines | 10,725 |
| Kept by triage | 1,365 |
| Articles with full text | 978 (ATP 616, Australian Open 208, Roland Garros 152, Wimbledon 2) |
| Fact cards with a fact | 854 |
| Fact cards in the manual check sample | 110 |

US Open and Wimbledon pages are rendered in JavaScript and protected against bots, so almost no full text could be extracted from them.

---

## Installation and usage

```bash
git clone https://github.com/ArchibaldBonnet/Facts-Out-Of-Sync
cd Facts-Out-Of-Sync
pip install -r requirements.txt
playwright install chromium
```

Create a `.env` file:

```text
EURECOM_LLM_URL=...
EURECOM_LLM_KEY=...
EURECOM_LLM_MODEL=...
```

Run step 1 in order (an optional number argument limits the number of items processed; checkpoints allow resuming):

```bash
python src/step1/collect_news.py
python src/step1/triage_news.py
python src/step1/fetch_articles.py
python src/step1/generate_sentences.py
python src/step1/sample_manual_check.py
```

---

## Next steps

- [ ] Manually validate tens fact cards in `manual_check_sample.csv`
- [ ] **Step 2:** search the web for `question + wikipedia`, keep the top 3 pages, let the LLM choose the most relevant Wikipedia page, then find its Wikidata entity
- [ ] **Step 3:** select the text passage, the table/infobox row and the Wikidata statement with its qualifiers, following the JSON schema `2026-0001.json`
