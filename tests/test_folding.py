import json
import unittest
from pathlib import Path

import folding

CASES = json.loads((Path(__file__).parent.parent / "folding-cases.json").read_text())


class Folding(unittest.TestCase):
    def test_cases(self):
        for case in CASES:
            with self.subTest(case["title"]):
                self.assertEqual(" ".join(folding.words(case["title"])), folding.unicodedata.normalize("NFKD", case["words"]))
                self.assertEqual(folding.key(case["title"]), folding.unicodedata.normalize("NFKD", case["key"]))
