"""Builds the title list for the Watchspan app from Wikidata.

    python3 build_titles.py OUT_DIR --url-prefix URL [--accept-shrink]

Writes titles-VERSION.sqlite.xz and manifest.json to OUT_DIR and updates stats.json.
Writes nothing if any query or check fails.
"""

import argparse
import datetime
import hashlib
import http.client
import json
import lzma
import re
import sqlite3
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import folding

FORMAT = 1
HERE = Path(__file__).parent
ENDPOINT = "https://query-next.wikidata.org/sparql"
USER_AGENT = "WatchspanTitles/1.0 (https://github.com/juusimaa/watchspan-title)"

PREFIXES = """
PREFIX wd: <http://www.wikidata.org/entity/>
PREFIX wdt: <http://www.wikidata.org/prop/direct/>
PREFIX p: <http://www.wikidata.org/prop/>
PREFIX psv: <http://www.wikidata.org/prop/statement/value/>
PREFIX wikibase: <http://wikiba.se/ontology#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>
"""
FILM = "?item wdt:P31/wdt:P279* wd:Q11424"
# Films on at least 3 Wikimedia sites, Finnish films, films of the last two years, and
# everything with a TVmaze ID.
SCOPE = """{ SELECT DISTINCT ?item WHERE {
  { %(film)s ; wikibase:sitelinks ?sites FILTER(?sites >= 3) }
  UNION { %(film)s ; wdt:P495 wd:Q33 }
  UNION { %(film)s ; wdt:P577 ?date
          FILTER(?date >= "%(since)sT00:00:00Z"^^xsd:dateTime && ?date <= "%(today)sT00:00:00Z"^^xsd:dateTime) }
  UNION { ?item wdt:P8600 ?tvmaze }
} }"""
QUERIES = {
    "sites": "?item ?value WHERE { %s ?item wikibase:sitelinks ?value }",
    "types": "?item ?value WHERE { %s ?item wdt:P31 ?value }",
    "tvmaze": "?item ?value WHERE { ?item wdt:P8600 ?value }",
    "labels": "?item ?value WHERE { %s ?item rdfs:label ?value FILTER(lang(?value) IN ('en', 'fi', 'mul')) }",
    "originals": "?item ?value WHERE { %s ?item wdt:P1476 ?value }",
    "languages": "?item ?value WHERE { %s ?item wdt:P364/wdt:P424 ?value }",
    "released": """?item ?value ?precision WHERE { %s ?item p:P577 ?s . ?s a wikibase:BestRank ; psv:P577 ?v .
        ?v wikibase:timeValue ?value ; wikibase:timePrecision ?precision }""",
    "started": """?item ?value ?precision WHERE { ?item wdt:P8600 ?id ; p:P580 ?s . ?s a wikibase:BestRank ; psv:P580 ?v .
        ?v wikibase:timeValue ?value ; wikibase:timePrecision ?precision }""",
    "lengths": """?item ?value ?unit WHERE { %s ?item p:P2047 ?s . ?s a wikibase:BestRank ; psv:P2047 ?v .
        ?v wikibase:quantityAmount ?value ; wikibase:quantityUnit ?unit }""",
    # Kinds of film that are not something people log: video albums, music videos, adverts
    # and films that were never made.
    "not_films": """?item ?value WHERE { VALUES ?value { wd:Q10590726 wd:Q193977 wd:Q854995 wd:Q11997526 wd:Q18011172 }
        ?item wdt:P279* ?value }""",
    "film_types": "?item ?value WHERE { ?item wdt:P279* ?value VALUES ?value { wd:Q11424 } }",
}

# Something with a TVmaze ID is a film only if it is plainly one of these...
PLAIN_FILMS = {"Q11424", "Q506240", "Q202866", "Q17517379", "Q24862", "Q20650540"}
# ...and none of these: miniseries, series, programme, parts of a longer whole, video series.
SERIES = {"Q1259759", "Q5398426", "Q15416", "Q98701476", "Q122914758", "Q122914801", "Q113687694",
          "Q110940888", "Q581714", "Q63952888"}

MINUTES_PER_UNIT = {"Q7727": 1, "Q25235": 60, "Q11574": 1 / 60}


class BuildError(Exception):
    pass


# Reading Wikidata


def value(cell: str) -> str:
    """The text in one tab-separated cell: an address, a quoted text with a language, or a number."""
    if cell.startswith("<"):
        return cell[1:-1].rsplit("/", 1)[-1]
    if cell.startswith('"'):
        text = cell[1:cell.rindex('"')]
        return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t", "r": "\r"}.get(m[1], m[1]), text)
    return cell


def language(cell: str) -> str:
    return cell[cell.rindex('"') + 1:].lstrip("@") if cell.startswith('"') else ""


def download(query: str, tries: int = 3) -> str:
    request = urllib.request.Request(
        ENDPOINT,
        data=urllib.parse.urlencode({"query": PREFIXES + query}).encode(),
        headers={"Accept": "text/tab-separated-values", "User-Agent": USER_AGENT},
    )
    for attempt in range(1, tries + 1):
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                return response.read().decode()
        except urllib.error.HTTPError as error:
            retry_after = error.headers.get("Retry-After", "")
            wait = min(int(retry_after), 300) if retry_after.isdigit() else 20 * attempt
            problem = f"HTTP {error.code}: {error.read()[:300]!r}"
        except (OSError, http.client.HTTPException) as error:
            wait, problem = 20 * attempt, repr(error)
        if attempt < tries:
            time.sleep(wait)
    raise BuildError(f"Wikidata did not answer: {problem}")


def rows(select: str, get=download) -> list[list[str]]:
    """Raw cells. Counts the rows separately, because a cut-off answer looks like a short one."""
    text = get("SELECT " + select)
    lines = text.split("\n")
    if lines.pop() != "" or not lines or not lines[0].startswith("?"):
        raise BuildError("Wikidata's answer was cut off or is not a table")
    found = [line.split("\t") for line in lines[1:]]
    if not found:
        raise BuildError("Wikidata found nothing")
    columns = lines[0].count("\t") + 1
    if any(len(row) != columns for row in found):
        raise BuildError("Wikidata's answer has a broken row")
    counted = get("SELECT (COUNT(*) AS ?n) WHERE { SELECT " + select + " }").split("\n")
    try:
        expected = int(value(counted[1]))
    except (IndexError, ValueError):
        raise BuildError("Wikidata did not count the rows") from None
    # The data is live, so a few edits may land between the two queries.
    if abs(len(found) - expected) > max(5, expected * 0.001):
        raise BuildError(f"Wikidata sent {len(found)} rows but counted {expected}")
    return found


def fetch(today: datetime.date, get=download) -> dict[str, list[list[str]]]:
    since = today - datetime.timedelta(days=730)
    scope = SCOPE % {"film": FILM, "since": since, "today": today}
    facts = {}
    for name, query in QUERIES.items():
        facts[name] = rows(query.replace("%s", scope), get)
        print(f"{name}: {len(facts[name])} rows", flush=True)
    return facts


# Joining


@dataclass
class Title:
    id: int
    kind: str
    en: str | None
    fi: str | None
    original: str | None
    year: int | None
    minutes: int | None
    tvmaze: int | None
    popularity: int
    names: list[str]


def group(table: list[list[str]]) -> dict[str, list[list[str]]]:
    grouped = defaultdict(list)
    for item, *cells in table:
        grouped[value(item)].append(cells)
    return grouped


def pick_minutes(cells: list[list[str]]) -> int | None:
    """Several versions of a film close in length give the shortest, usually the one shown in
    cinemas. Lengths further apart, or in an unknown unit, give nothing rather than a guess."""
    lengths = []
    for amount, unit in cells:
        factor = MINUTES_PER_UNIT.get(value(unit))
        if factor is None:
            return None
        lengths.append(round(float(value(amount)) * factor))
    if not lengths or min(lengths) < 1 or max(lengths) > min(lengths) * 1.15:
        return None
    return min(lengths)


def pick_year(cells: list[list[str]], today: datetime.date) -> int | None:
    years = []
    for date, precision in cells:
        match = re.match(r"(\d{4})-", value(date))
        if match and int(value(precision)) >= 9 and 1870 <= int(match[1]) <= today.year + 5:
            years.append(int(match[1]))
    return min(years, default=None)


def pick_original(cells: list[list[str]], languages: set[str]) -> str | None:
    """The original title, in the film's own language if it has titles in several."""
    ordered = sorted(cells, key=lambda c: (language(c[0]) not in languages, language(c[0]), c[0]))
    return clean(value(ordered[0][0])) if ordered else None


def clean(text: str) -> str | None:
    return " ".join(text.split()) or None


def join(facts: dict[str, list[list[str]]], today: datetime.date) -> list[Title]:
    sites, types, tvmaze, labels, originals, languages, released, started, lengths = (
        group(facts[name]) for name in
        ("sites", "types", "tvmaze", "labels", "originals", "languages", "released", "started", "lengths"))
    film_types = {value(row[0]) for row in facts["film_types"]}
    not_films = {value(row[0]) for row in facts["not_films"]}

    titles = []
    for item, count in sites.items():
        kinds = {value(cells[0]) for cells in types.get(item, [])}
        ids = [int(value(c[0])) for c in tvmaze.get(item, []) if value(c[0]).isdigit()]
        is_show = bool(ids) and not (kinds & PLAIN_FILMS and not kinds & SERIES)
        if not is_show and not (kinds & film_types) - not_films:
            continue

        by_language = {language(c[0]): clean(value(c[0])) for c in labels.get(item, [])}
        en = by_language.get("en") or by_language.get("mul")
        fi = by_language.get("fi")
        original = pick_original(originals.get(item, []), {value(c[0]) for c in languages.get(item, [])})
        names = [en, fi, by_language.get("mul"), *(clean(value(c[0])) for c in originals.get(item, []))]
        names = list(dict.fromkeys(name for name in names if name))
        if not (en or fi or original) or not any(folding.key(name) for name in names):
            continue

        year = pick_year(started.get(item, []), today) if is_show else None
        titles.append(Title(
            id=int(item[1:]), kind="show" if is_show else "film", en=en, fi=fi, original=original,
            year=year or pick_year(released.get(item, []), today),
            minutes=None if is_show else pick_minutes(lengths.get(item, [])),
            tvmaze=min(ids) if is_show else None, popularity=int(value(count[0][0])), names=names))

    best = {}
    for title in titles:
        if title.tvmaze is not None:
            rival = best.get(title.tvmaze)
            if rival is None or (title.popularity, -title.id) > (rival.popularity, -rival.id):
                best[title.tvmaze] = title
    return sorted((t for t in titles if t.tvmaze is None or best[t.tvmaze] is t), key=lambda t: t.id)


# Checking


def statistics(titles: list[Title]) -> dict[str, int]:
    films = [t for t in titles if t.kind == "film"]
    return {
        "films": len(films),
        "shows": len(titles) - len(films),
        "films_with_length": sum(t.minutes is not None for t in films),
        "titles_with_year": sum(t.year is not None for t in titles),
        "titles_with_english_name": sum(t.en is not None for t in titles),
        "titles_with_original_name": sum(t.original is not None for t in titles),
        "titles_with_finnish_name": sum(t.fi is not None for t in titles),
    }


def problems(titles: list[Title], old: dict[str, int] | None, known: list[dict]) -> list[str]:
    found = []
    by_id = {t.id: t for t in titles}
    for wanted in known:
        title = by_id.get(wanted["id"])
        if title is None:
            found.append(f"{wanted['name']} is missing")
        elif (wanted["name"] not in title.names or title.kind != wanted["kind"]
              or title.year != wanted["year"] or title.tvmaze != wanted.get("tvmaze")):
            found.append(f"{wanted['name']} is wrong: {title}")
    for name, count in statistics(titles).items():
        before = (old or {}).get(name, 0)
        if count < before * 0.9:
            found.append(f"{name} fell from {before} to {count}")
    return found


# Writing

SCHEMA = """
CREATE TABLE info (version TEXT NOT NULL, films INTEGER NOT NULL, shows INTEGER NOT NULL);
CREATE TABLE titles (
  id INTEGER PRIMARY KEY,
  kind INTEGER NOT NULL,
  en TEXT, fi TEXT, original TEXT,
  year INTEGER, minutes INTEGER,
  tvmaze INTEGER,
  popularity INTEGER NOT NULL
);
CREATE TABLE names (key TEXT NOT NULL, id INTEGER NOT NULL, PRIMARY KEY (key, id)) WITHOUT ROWID;
CREATE VIRTUAL TABLE search USING fts5(
  words, content='', detail=none, columnsize=0,
  prefix='1 2', tokenize='unicode61 remove_diacritics 0');
"""


def write_database(titles: list[Title], version: str, path: Path) -> None:
    database = sqlite3.connect(path)
    database.executescript(SCHEMA)
    database.execute(f"PRAGMA user_version = {FORMAT}")
    counts = statistics(titles)
    database.execute("INSERT INTO info VALUES (?, ?, ?)", (version, counts["films"], counts["shows"]))
    for t in titles:
        database.execute("INSERT INTO titles VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (
            t.id, int(t.kind == "show"), t.en, t.fi, t.original, t.year, t.minutes, t.tvmaze, t.popularity))
        keys = {folding.key(name) for name in t.names} - {""}
        database.executemany("INSERT INTO names VALUES (?, ?)", [(key, t.id) for key in sorted(keys)])
        words = dict.fromkeys(word for name in t.names for word in folding.words(name))
        database.execute("INSERT INTO search (rowid, words) VALUES (?, ?)", (t.id, " ".join(words)))
    database.execute("INSERT INTO search (search) VALUES ('optimize')")
    database.commit()
    database.execute("VACUUM")
    if database.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise BuildError("the database is damaged")
    database.close()


def publishable(titles: list[Title], version: str, url_prefix: str, shrunk: str | None = None) -> tuple[str, bytes, dict]:
    """The name and contents of the compressed list, and its manifest."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "titles.sqlite"
        write_database(titles, version, path)
        data = path.read_bytes()
    # iOS unpacks this as NSData.CompressionAlgorithm.lzma, which is made for preset 6.
    packed = lzma.compress(data, preset=6)
    name = f"titles-{version}.sqlite.xz"
    counts = statistics(titles)
    return name, packed, {
        "format": FORMAT, "version": version, "url": f"{url_prefix.rstrip('/')}/{version}/{name}",
        "compressedBytes": len(packed), "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
        "films": counts["films"], "shows": counts["shows"],
        # The last version that was much smaller on purpose. The app refuses a much smaller list
        # unless its own is older than this.
        "shrunk": shrunk}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--url-prefix", required=True, help="the list will be at URL/VERSION/FILE")
    parser.add_argument("--accept-shrink", action="store_true", help="publish a list that is over 10%% smaller")
    options = parser.parse_args()

    now = datetime.datetime.now(datetime.UTC)
    today, version = now.date(), now.strftime("%Y-%m-%d.%H%M")
    stats = HERE / "stats.json"
    old = json.loads(stats.read_text()) if stats.exists() else {}
    shrunk = version if options.accept_shrink else old.pop("shrunk", None)
    try:
        titles = join(fetch(today), today)
        found = problems(titles, None if options.accept_shrink else old, json.loads((HERE / "known_titles.json").read_text()))
        if found:
            raise BuildError("; ".join(found))
        name, packed, manifest = publishable(titles, version, options.url_prefix, shrunk)
    except BuildError as error:
        sys.exit(f"Not published: {error}")
    options.out.mkdir(parents=True, exist_ok=True)
    (options.out / name).write_bytes(packed)
    (options.out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    stats.write_text(json.dumps(statistics(titles) | {"shrunk": shrunk}, indent=2) + "\n")
    print(json.dumps(manifest | statistics(titles), indent=2))


if __name__ == "__main__":
    main()
