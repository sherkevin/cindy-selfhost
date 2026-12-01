"""Regression from a real draft claiming the export command accepts --output."""

import unittest
from delivery_checks import check_text


class OperatorTextContract(unittest.TestCase):
    def test_correct_example_and_incompatible_examples(self):
        rule = {
            "mustContain": ["export_delivery.py --url", "--token-file", "--out "],
            "mustOmit": ["--output", "--token "],
        }
        good = 'python export_delivery.py --url "$BASE" --project P --room R --token-file "$F" --out "$DIR"'
        self.assertIsNone(check_text(rule, good))
        self.assertIn(
            "Missing required", check_text(rule, good.replace("--url ", "--host "))
        )
        self.assertIn("--output", check_text(rule, good + "\nOld example --output DIR"))
        self.assertIn("--token ", check_text(rule, good + "\nPass --token SECRET"))
