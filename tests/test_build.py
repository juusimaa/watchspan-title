import datetime
import hashlib
import http.client
import json
import lzma
import sqlite3
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import build_titles as build
from build_titles import BuildError

TODAY = datetime.date(2026, 12, 27)
MINUTE, HOUR, SECOND = "Q7727", "Q25235", "Q11574"


def item(number):
    return f"<http://www.wikidata.org/entity/{number}>"


def facts(**tables):
    """Facts with only the given rows. "types" and the class lists have sensible defaults."""
    empty = {name: [] for name in build.QUERIES}
    empty["film_types"] = [[item(q), item("Q11424")] for q in ("Q11424", "Q506240", "Q18011172", "Q98701476")]
    empty["not_films"] = [[item("Q18011172"), item("Q18011172")]]
    return empty | {name: [[item(row[0]), *row[1:]] for row in rows] for name, rows in tables.items()}


def film(**tables):
    """The one title built from Q1, a film on 5 sites named Heat, plus the given rows."""
    base = {"sites": [("Q1", "5")], "types": [("Q1", item("Q11424"))], "labels": [("Q1", '"Heat"@en')]}
    [title] = build.join(facts(**base | tables), TODAY)
    return title


def answers(body, count):
    return lambda query: f"?n\n{count}\n" if "COUNT(*)" in query else body


class Reading(unittest.TestCase):
    def test_reads_rows(self):
        self.assertEqual(build.rows("?item", answers("?item\tx\n<a>\t1\n<b>\t2\n", 2)), [["<a>", "1"], ["<b>", "2"]])

    def test_refuses_half_an_answer(self):
        for body, count in (("?item\n" + "<a>\n" * 50, 100), ("?item\n<a>\n<b", 2), ("?item\tx\n<a>\n", 1), ("oops", 0), ("", 0), ("?item\n", 0)):
            with self.subTest(body[:20]), self.assertRaises(BuildError):
                build.rows("?item", answers(body, count))

    def test_allows_a_few_live_edits(self):
        self.assertEqual(len(build.rows("?item", answers("?item\n" + "<a>\n" * 100, 103))), 100)

    def test_cells(self):
        self.assertEqual(build.value(item("Q42")), "Q42")
        self.assertEqual(build.value(r'"Say \"hi\"\\"@en'), 'Say "hi"\\')
        self.assertEqual(build.language('"a@b"@be-tarask'), "be-tarask")
        self.assertEqual(build.language('"169"'), "")

    def test_tries_again_after_a_hiccup(self):
        answer = mock.MagicMock()
        answer.__enter__.return_value.read.side_effect = [http.client.IncompleteRead(b"?it"), b"?item\n"]
        with mock.patch("urllib.request.urlopen", return_value=answer), mock.patch("time.sleep"):
            self.assertEqual(build.download("x"), "?item\n")

    def test_gives_up_after_three_refusals(self):
        refusal = lambda *a, **k: (_ for _ in ()).throw(
            urllib.error.HTTPError("", 429, "", {"Retry-After": "7"}, mock.Mock(read=lambda: b"slow down")))
        with mock.patch("urllib.request.urlopen", side_effect=refusal) as opened, mock.patch("time.sleep") as slept:
            with self.assertRaisesRegex(BuildError, "429"):
                build.download("x")
        self.assertEqual(opened.call_count, 3)
        self.assertEqual([call.args[0] for call in slept.call_args_list], [7, 7])


class Joining(unittest.TestCase):
    def test_names(self):
        title = film(labels=[("Q1", '"Collateral"@mul'), ("Q1", '"Kollateraali"@fi')], originals=[("Q1", '"Collateral"@en')])
        self.assertEqual((title.en, title.fi, title.original), ("Collateral", "Kollateraali", "Collateral"))
        self.assertEqual(title.names, ["Collateral", "Kollateraali"])
        self.assertIsNone(film().fi)

    def test_original_title_is_in_the_films_own_language(self):
        title = film(originals=[("Q1", '"Першы ўзвод"@be'), ("Q1", '"Первый взвод"@ru')], languages=[("Q1", '"ru"')])
        self.assertEqual(title.original, "Первый взвод")
        self.assertIn("Першы ўзвод", title.names)

    def test_leaves_out_what_cannot_be_found(self):
        for labels in ([], [("Q1", '"..."@en')]):
            tables = facts(sites=[("Q1", "5")], types=[("Q1", item("Q11424"))], labels=labels)
            self.assertEqual(build.join(tables, TODAY), [])

    def test_lengths(self):
        def minutes(*lengths):
            return film(lengths=[("Q1", amount, item(unit)) for amount, unit in lengths]).minutes
        self.assertEqual(minutes(("170.0", MINUTE)), 170)
        self.assertEqual(minutes(("1.5", HOUR)), 90)
        self.assertEqual(minutes(("5400", SECOND)), 90)
        self.assertEqual(minutes(("116", MINUTE), ("112", MINUTE)), 112)
        self.assertIsNone(minutes(("90", MINUTE), ("180", MINUTE)))
        self.assertIsNone(minutes(("90", MINUTE), ("1", "Q199")))
        self.assertIsNone(minutes(("0", MINUTE)))
        self.assertIsNone(film().minutes)

    def test_years(self):
        def year(*dates):
            return film(released=[("Q1", f"{date}T00:00:00Z", precision) for date, precision in dates]).year
        self.assertEqual(year(("1996-02-16", "11"), ("1995-12-15", "11")), 1995)
        self.assertEqual(year(("1900-01-01", "7"), ("1995-01-01", "9")), 1995)
        self.assertIsNone(year(("-0044-01-01", "9")))

    def test_films_and_shows(self):
        def kind(types, tvmaze):
            tables = {"types": [("Q1", item(t)) for t in types], "tvmaze": [("Q1", '"9"')] if tvmaze else []}
            titles = build.join(facts(sites=[("Q1", "5")], labels=[("Q1", '"Heat"@en')], **tables), TODAY)
            return (titles[0].kind, titles[0].tvmaze) if titles else None
        self.assertEqual(kind(["Q5398426"], True), ("show", 9))
        self.assertEqual(kind(["Q11424"], False), ("film", None))
        self.assertEqual(kind(["Q506240"], True), ("film", None))
        self.assertEqual(kind(["Q11424", "Q1259759"], True), ("show", 9))
        self.assertEqual(kind(["Q98701476"], True), ("show", 9))
        self.assertIsNone(kind(["Q18011172"], False))
        self.assertEqual(kind(["Q18011172", "Q11424"], False), ("film", None))

    def test_a_show_starts_when_it_first_airs(self):
        [title] = build.join(facts(
            sites=[("Q1", "5")], types=[("Q1", item("Q5398426"))], labels=[("Q1", '"Friends"@en')], tvmaze=[("Q1", '"431"')],
            started=[("Q1", "1994-09-22T00:00:00Z", "11")], released=[("Q1", "1990-01-01T00:00:00Z", "11")],
            lengths=[("Q1", "22", item(MINUTE))]), TODAY)
        self.assertEqual((title.year, title.minutes), (1994, None))

    def test_one_title_per_tvmaze_id(self):
        both = [("Q1", '"9"'), ("Q2", '"9"')]
        titles = build.join(facts(
            sites=[("Q1", "5"), ("Q2", "8")], types=[("Q1", item("Q5398426")), ("Q2", item("Q5398426"))],
            labels=[("Q1", '"Heat"@en'), ("Q2", '"Heat"@en')], tvmaze=both), TODAY)
        self.assertEqual([t.id for t in titles], [2])


class Checking(unittest.TestCase):
    def setUp(self):
        self.titles = [film(released=[("Q1", "1995-12-15T00:00:00Z", "11")])]
        self.known = [{"id": 1, "kind": "film", "name": "Heat", "year": 1995}]

    def test_good_list(self):
        self.assertEqual(build.problems(self.titles, None, self.known), [])
        self.assertEqual(build.problems(self.titles, {"films": 1, "titles_with_finnish_name": 0}, self.known), [])

    def test_shrunken_list(self):
        self.assertEqual(build.problems(self.titles * 90, {"films": 100}, []), [])
        self.assertEqual(build.problems(self.titles * 89, {"films": 100}, []), ["films fell from 100 to 89"])
        for name in ("finnish", "english", "original"):
            self.assertTrue(build.problems(self.titles, {f"titles_with_{name}_name": 5}, []))

    def test_known_titles(self):
        for change in ({"id": 2}, {"year": 1996}, {"name": "Heatt"}, {"kind": "show"}, {"tvmaze": 4}):
            with self.subTest(change):
                self.assertEqual(len(build.problems(self.titles, None, [self.known[0] | change])), 1)


class Writing(unittest.TestCase):
    def test_list_and_manifest(self):
        titles = [film(labels=[("Q1", '"Spider-Man"@en'), ("Q1", '"Hämähäkkimies"@fi')])]
        name, packed, manifest = build.publishable(titles, "2027-01-04.0317", "https://example.org/list/")
        data = lzma.decompress(packed)
        self.assertEqual(name, "titles-2027-01-04.0317.sqlite.xz")
        self.assertEqual(manifest["url"], f"https://example.org/list/2027-01-04.0317/{name}")
        self.assertEqual((manifest["bytes"], manifest["compressedBytes"]), (len(data), len(packed)))
        self.assertEqual(manifest["sha256"], hashlib.sha256(data).hexdigest())
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "list"
            path.write_bytes(data)
            database = sqlite3.connect(path)
            for typed in ('"spiderman"', '"spider" "m" *', '"hama" *'):
                self.assertEqual(database.execute("SELECT rowid FROM search WHERE search MATCH ?", (typed,)).fetchall(), [(1,)])
            self.assertEqual(database.execute("SELECT key FROM names ORDER BY key").fetchall(), [("hamahakkimies",), ("spider man",)])
            self.assertEqual(database.execute("SELECT * FROM info").fetchall(), [("2027-01-04.0317", 1, 0)])
            self.assertEqual(database.execute("PRAGMA user_version").fetchone(), (build.FORMAT,))
            database.close()

    def test_an_accepted_shrink_is_remembered(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(build, "HERE", Path(folder)), \
                mock.patch.object(build, "fetch", return_value=facts()), \
                mock.patch.object(build, "join", return_value=[film()]):
            def run(*extra):
                with mock.patch("sys.argv", ["build", f"{folder}/out", "--url-prefix", "x", *extra]), mock.patch("builtins.print"):
                    build.main()
                return json.loads(Path(folder, "out", "manifest.json").read_text())
            Path(folder, "known_titles.json").write_text("[]")
            Path(folder, "stats.json").write_text('{"films": 100}')
            with self.assertRaisesRegex(SystemExit, "films fell"):
                run()
            smaller = run("--accept-shrink")
            self.assertEqual(smaller["shrunk"], smaller["version"])
            self.assertEqual(run()["shrunk"], smaller["version"])

    def test_a_failed_build_writes_nothing(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(build, "HERE", Path(folder)), \
                mock.patch.object(build, "fetch", return_value=facts()), \
                mock.patch("sys.argv", ["build", f"{folder}/out", "--url-prefix", "x"]):
            Path(folder, "known_titles.json").write_text(json.dumps([{"id": 1, "kind": "film", "name": "Heat", "year": 1995}]))
            with self.assertRaisesRegex(SystemExit, "Heat is missing"):
                build.main()
            self.assertEqual([p.name for p in Path(folder).iterdir()], ["known_titles.json"])
