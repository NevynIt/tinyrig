import unittest

from integration.label import make_label
from modules.formatter.formatter import format_label
from modules.normalizer.normalizer import normalize


class LabelTests(unittest.TestCase):
    def test_normalizer_trims_outside_whitespace(self):
        self.assertEqual(normalize("  Mixed   Case\t"), "Mixed   Case")

    def test_formatter_wraps_text(self):
        self.assertEqual(format_label("Mixed Case"), "[Mixed Case]")

    def test_label_composes_modules(self):
        self.assertEqual(make_label("  Mixed   Case  "), "[Mixed   Case]")
        self.assertEqual(make_label("  "), "[]")
