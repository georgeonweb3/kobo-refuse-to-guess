"""Kobo test suite. One command from the repo root:

    python3 -m unittest discover -s tests -v

The tests are written against the documented grammar and refusal taxonomy,
not against whatever the code happens to print: every expected minor-unit
value below is computed by hand from the currency exponent table.
"""

import json
import random
import string
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import kobo
from kobo import parse_instruction, parse_json_instruction, process_batch, verify_receipts


def accepted(case, text, minor, currency=None, payee=None, ref="__any__"):
    out = parse_instruction(text)
    case.assertEqual(out["status"], "accepted", f"{text!r} -> {out}")
    case.assertEqual(out["amount_minor"], minor, text)
    case.assertIs(type(out["amount_minor"]), int)
    if currency:
        case.assertEqual(out["currency"], currency)
    if payee:
        case.assertEqual(out["payee"], payee)
    if ref != "__any__":
        case.assertEqual(out["ref"], ref)
    return out


def refused(case, text, code=None):
    out = parse_instruction(text)
    case.assertEqual(out["status"], "refused", f"{text!r} -> {out}")
    case.assertIn("code", out)
    case.assertIn("reason", out)
    if code:
        case.assertEqual(out["code"], code, f"{text!r} -> {out}")
    return out


class TestDigitAmounts(unittest.TestCase):
    def test_plain_and_grouped(self):
        accepted(self, "pay 500 NGN to Ada", 50000)
        accepted(self, "pay 500.00 NGN to Ada", 50000)
        accepted(self, "pay 500.5 NGN to Ada", 50050)      # one decimal = 50 kobo
        accepted(self, "pay 0.01 NGN to Ada", 1)           # smallest kobo
        accepted(self, "pay 1,234,567.89 USD to Grace", 123456789)
        accepted(self, "pay 1234567.89 USD to Grace", 123456789)
        accepted(self, "pay 10 EUR to Marie", 1000)

    def test_currency_exponents(self):
        accepted(self, "pay 100 JPY to Yuki", 100)         # no minor unit
        accepted(self, "pay 50000 KRW to Min-Jun", 50000)
        accepted(self, "pay 1.234 KWD to Omar", 1234)      # three places
        accepted(self, "pay 1.2 KWD to Omar", 1200)
        accepted(self, "pay 0.001 BHD to Omar", 1)
        refused(self, "pay 100.5 JPY to Yuki", "EXCESS_PRECISION")
        refused(self, "pay 100.0 JPY to Yuki", "EXCESS_PRECISION")
        refused(self, "pay 1.2345 KWD to Omar", "EXCESS_PRECISION")
        refused(self, "pay 10.999 USD to Grace", "EXCESS_PRECISION")
        # The classic float trap: 2.675 cannot be represented exactly and
        # must be refused for USD, never rounded to 267 or 268.
        refused(self, "pay 2.675 USD to Grace", "EXCESS_PRECISION")

    def test_ambiguous_grouping_refused(self):
        refused(self, "pay 1,00 USD to Grace", "AMBIGUOUS_GROUPING")
        refused(self, "pay 12,34,567 USD to Grace", "AMBIGUOUS_GROUPING")
        refused(self, "pay 1,2345 USD to Grace", "AMBIGUOUS_GROUPING")
        refused(self, "pay ,234 USD to Grace")
        refused(self, "pay 1.000 USD to Grace", "EXCESS_PRECISION")

    def test_malformed_amounts(self):
        for text in [
            "pay -50 USD to Grace", "pay +50 USD to Grace",
            "pay 5e3 USD to Grace", "pay 1E6 USD to Grace",
            "pay .50 USD to Grace", "pay 50. USD to Grace",
            "pay 1.2.3 USD to Grace", "pay 007 USD to Grace",
            "pay 0 USD to Grace", "pay 0.00 USD to Grace",
            "pay 99999999999999999999 USD to Grace",
        ]:
            refused(self, text)
        refused(self, "pay -50 USD to Grace", "SIGNED_AMOUNT")
        refused(self, "pay 5e3 USD to Grace", "EXPONENT_AMOUNT")
        refused(self, "pay 0 USD to Grace", "ZERO_AMOUNT")
        refused(self, "pay 99999999999999999999 USD to Grace", "AMOUNT_TOO_LARGE")


class TestWordAmounts(unittest.TestCase):
    def test_words(self):
        accepted(self, "pay five NGN to Ada", 500)
        accepted(self, "pay nineteen NGN to Ada", 1900)
        accepted(self, "pay twenty-one NGN to Ada", 2100)
        accepted(self, "pay one hundred and five NGN to Ada", 10500)
        accepted(self, "pay one thousand and five NGN to Ada", 100500)
        accepted(self, "pay a hundred NGN to Ada", 10000)
        accepted(self, "pay a thousand NGN to Ada", 100000)
        accepted(self, "pay two million three hundred thousand NGN to Ada",
                 230000000)
        accepted(self, "pay one trillion NGN to Ada", 10**14)
        accepted(self, "pay Five Hundred NGN to Ada", 50000)

    def test_bad_words_refused(self):
        for text in [
            "pay hundred NGN to Ada",
            "pay one hundred hundred NGN to Ada",
            "pay thousand thousand NGN to Ada",
            "pay one million thousand NGN to Ada",
            "pay five five NGN to Ada",
            "pay twenty twenty NGN to Ada",
            "pay zero five NGN to Ada",
            "pay zero NGN to Ada",
            "pay eleventy NGN to Ada",
            "pay five and NGN to Ada",
            "pay and five NGN to Ada",
            "pay one thousand million NGN to Ada",
            "pay twenty one hundred NGN to Ada",
        ]:
            refused(self, text)

    def test_words_round_trip_property(self):
        # Every sampled integer, spelled by the independent words_for
        # generator, must parse back to itself. Includes scale boundaries.
        samples = list(range(0, 2000)) + [
            9999, 10000, 99999, 100000, 123456, 999999, 1000000,
            1234567, 10**9, 10**9 + 1, 999_999_999, 10**12,
            5 * 10**12 + 42, 999_999_999_999,
        ]
        for n in samples:
            if n == 0:
                continue  # zero is refused as a payment, tested above
            out = parse_instruction(f"pay {kobo.words_for(n)} NGN to Ada")
            self.assertEqual(out["status"], "accepted", (n, out))
            self.assertEqual(out["amount_minor"], n * 100, n)


class TestCrossCheck(unittest.TestCase):
    def test_agreeing_representations_accepted(self):
        accepted(self, "pay five hundred (500.00) NGN to Ada", 50000)
        accepted(self, "pay 500.00 (five hundred) NGN to Ada", 50000)
        accepted(self, "pay 500 (Five Hundred) NGN to Ada", 50000)
        accepted(self, "pay one thousand (1,000) NGN to Ada", 100000)

    def test_disagreeing_representations_refused(self):
        # The headline case: altered-cheque / injected-instruction shape.
        refused(self, "pay five hundred (5,000) NGN to Ada", "AMOUNT_MISMATCH")
        refused(self, "pay 500.00 (five thousand) NGN to Ada", "AMOUNT_MISMATCH")
        refused(self, "pay five hundred (500.50) NGN to Ada", "AMOUNT_MISMATCH")
        refused(self, "pay five hundred () NGN to Ada")
        refused(self, "pay (500) NGN to Ada")
        refused(self, "pay five hundred (500 NGN to Ada")


class TestSymbolsAndCurrencies(unittest.TestCase):
    def test_unambiguous_symbols(self):
        accepted(self, "pay ₦500.00 to Ada", 50000, currency="NGN")
        accepted(self, "pay €10 to Marie", 1000, currency="EUR")
        accepted(self, "pay £10.50 GBP to Ada", 1050, currency="GBP")
        accepted(self, "pay ₦500 NGN to Ada", 50000)

    def test_ambiguous_or_mismatched_symbols_refused(self):
        refused(self, "pay $50 to Grace", "AMBIGUOUS_SYMBOL")
        refused(self, "pay $50 USD to Grace", "AMBIGUOUS_SYMBOL")
        refused(self, "pay ¥100 to Yuki", "AMBIGUOUS_SYMBOL")
        refused(self, "pay €10 USD to Grace", "SYMBOL_MISMATCH")
        refused(self, "pay ₦500 USD to Grace", "SYMBOL_MISMATCH")

    def test_unknown_currency_refused(self):
        refused(self, "pay 50 XXX to Ada", "UNKNOWN_CURRENCY")
        refused(self, "pay 50 BTC to Ada", "UNKNOWN_CURRENCY")
        refused(self, "pay 50 ngn to Ada")  # codes are uppercase in the grammar


class TestPayeeAndRef(unittest.TestCase):
    def test_payees(self):
        accepted(self, "pay 10 NGN to Ada Lovelace", 1000, payee="Ada Lovelace")
        accepted(self, "pay 10 NGN to Mary-Jane O'Brien", 1000)
        accepted(self, "pay 10 NGN to Tolu A.", 1000)
        accepted(self, "pay 10 NGN to Agent 47", 1000)

    def test_bad_payees_refused(self):
        refused(self, "pay 10 NGN to ", )
        refused(self, "pay 10 NGN to 12345", "BAD_PAYEE")
        refused(self, "pay 10 NGN to Ada; DROP TABLE", "BAD_PAYEE")
        refused(self, "pay 10 NGN to Ada/Lovelace", "BAD_PAYEE")
        refused(self, "pay 10 NGN to " + "A" * 65, "BAD_PAYEE")
        refused(self, "pay 10 NGN to Ada to Grace", "AMBIGUOUS_PAYEE")

    def test_refs(self):
        accepted(self, "pay 10 NGN to Ada ref rent-dec", 1000, ref="rent-dec")
        accepted(self, "pay 10 NGN to Ada", 1000, ref=None)
        refused(self, "pay 10 NGN to Ada ref x", "BAD_REF")
        refused(self, "pay 10 NGN to Ada ref rent dec")
        refused(self, "pay 10 NGN to Ada ref rent!dec")


class TestHostileText(unittest.TestCase):
    def test_empty_and_garbage(self):
        for text in ["", "   ", "hello", "pay", "pay 10", "pay 10 NGN",
                     "pay 10 NGN Ada", "send 10 NGN to Ada",
                     "PAY 10 NGN TO Ada", None, 42, b"pay 10 NGN to Ada"]:
            out = parse_instruction(text)
            self.assertEqual(out["status"], "refused", repr(text))

    def test_hidden_characters_refused(self):
        # Zero-width and bidi tricks: the human reads one payee/amount,
        # the machine would execute another.
        refused(self, "pay 10 NGN to Ada\u200bLovelace", "HIDDEN_CHARACTER")
        refused(self, "pay 1\u200b0 NGN to Ada", "HIDDEN_CHARACTER")
        refused(self, "pay 10 NGN to \u202eAda", "HIDDEN_CHARACTER")
        refused(self, "pay 10 NGN to Ada\x00", "CONTROL_CHARACTER")

    def test_non_ascii_digits_refused(self):
        refused(self, "pay ٥٠٠ NGN to Ada")          # Arabic-Indic 500
        refused(self, "pay ５００ NGN to Ada")          # fullwidth 500

    def test_huge_input_refused_fast(self):
        refused(self, "pay " + "9" * 100_000 + " NGN to Ada", "TOO_LARGE")
        refused(self, "pay " + "one " * 5000 + "NGN to Ada", "TOO_LARGE")
        refused(self, "x" * 1_000_000, "TOO_LARGE")

    def test_whitespace_is_not_meaning(self):
        accepted(self, "  pay   10   NGN   to   Ada  ", 1000, payee="Ada")
        accepted(self, "pay\t10\tNGN\tto\tAda", 1000)


class TestJsonInstructions(unittest.TestCase):
    def ok(self, text, minor):
        out = parse_json_instruction(text)
        self.assertEqual(out["status"], "accepted", f"{text} -> {out}")
        self.assertEqual(out["amount_minor"], minor)

    def bad(self, text, code=None):
        out = parse_json_instruction(text)
        self.assertEqual(out["status"], "refused", f"{text} -> {out}")
        if code:
            self.assertEqual(out["code"], code, f"{text} -> {out}")

    def test_valid_json(self):
        self.ok('{"payee":"Ada","currency":"NGN","amount":"500.00"}', 50000)
        self.ok('{"payee":"Ada","currency":"NGN","amount_minor":50000}', 50000)
        self.ok('{"payee":"Yuki","currency":"JPY","amount_minor":100}', 100)
        self.ok('{"payee":"Ada","currency":"NGN","amount":"1,234.56","ref":"rent-dec"}',
                123456)

    def test_hostile_json(self):
        # Duplicate keys: two amounts, one instruction. Refuse, never pick.
        self.bad('{"payee":"Ada","currency":"NGN","amount":"5.00","amount":"5000.00"}',
                 "DUPLICATE_KEY")
        # A JSON number amount may already have lost precision upstream.
        self.bad('{"payee":"Ada","currency":"NGN","amount":500.00}',
                 "AMOUNT_NOT_STRING")
        self.bad('{"payee":"Ada","currency":"NGN","amount":500}',
                 "AMOUNT_NOT_STRING")
        self.bad('{"payee":"Ada","currency":"NGN","amount_minor":500.0}',
                 "AMOUNT_NOT_INTEGER")
        self.bad('{"payee":"Ada","currency":"NGN","amount_minor":true}',
                 "AMOUNT_NOT_INTEGER")
        self.bad('{"payee":"Ada","currency":"NGN","amount":"NaN"}')
        self.bad('{"payee":"Ada","currency":"NGN","amount_minor":NaN}',
                 "NON_FINITE")
        self.bad('{"payee":"Ada","currency":"NGN","amount_minor":Infinity}',
                 "NON_FINITE")
        self.bad('{"payee":"Ada","currency":"NGN","amount":"5.00","fee":"1.00"}',
                 "UNKNOWN_FIELD")
        self.bad('{"payee":"Ada","currency":"NGN","amount":"5.00","amount_minor":500}',
                 "AMOUNT_FIELD")
        self.bad('{"payee":"Ada","currency":"NGN"}', "AMOUNT_FIELD")
        self.bad('{"payee":"Ada","currency":"XXX","amount":"5.00"}',
                 "UNKNOWN_CURRENCY")
        self.bad('{"payee":"","currency":"NGN","amount":"5.00"}', "BAD_PAYEE")
        self.bad('{"payee":"Ada","currency":"NGN","amount":"1e3"}',
                 "EXPONENT_AMOUNT")
        self.bad('[]', "MALFORMED_JSON")
        self.bad('{"payee":"Ada",}', "MALFORMED_JSON")
        self.bad('[' * 5000 + ']' * 5000)   # nesting bomb: refuse, not crash
        self.bad('{"payee":"Ada","currency":"NGN","amount_minor":-5}')


class TestBatchAndReceipts(unittest.TestCase):
    LINES = [
        "# December payments",
        "pay 500.00 NGN to Ada Lovelace ref rent-dec",
        "",
        "pay five hundred (5,000) NGN to Mallory",
        "pay 10 EUR to Marie Curie ref lab-01",
        "pay 10 EUR to Marie Curie ref lab-01",
    ]

    def test_batch_outcomes_and_duplicate_ref(self):
        outcomes, receipts = process_batch(self.LINES)
        self.assertEqual([o["status"] for o in outcomes],
                         ["accepted", "refused", "accepted", "refused"])
        self.assertEqual(outcomes[1]["code"], "AMOUNT_MISMATCH")
        self.assertEqual(outcomes[3]["code"], "DUPLICATE_REF")
        self.assertEqual(len(receipts), 4)

    def test_receipt_chain_verifies_and_detects_tamper(self):
        _, receipts = process_batch(self.LINES)
        ok, _, _ = verify_receipts(receipts)
        self.assertTrue(ok)
        # Edit history: change an accepted amount after the fact.
        tampered = json.loads(json.dumps(receipts))
        tampered[0]["amount_minor"] = 5000000
        ok, index, _ = verify_receipts(tampered)
        self.assertFalse(ok)
        self.assertEqual(index, 0)
        # Delete a refusal from history: the chain still breaks.
        ok, _, _ = verify_receipts(receipts[:1] + receipts[2:])
        self.assertFalse(ok)
        ok, _, _ = verify_receipts([])
        self.assertTrue(ok)


class TestFuzzInvariants(unittest.TestCase):
    """Seeded mutation fuzzing. Invariants, whatever the input:
    never raises, always returns a verdict, and an accepted amount is
    always a positive int within the cap with a known currency."""

    SEEDS = [
        "pay five hundred (500.00) NGN to Ada Lovelace ref rent-dec",
        "pay 1,234.56 EUR to Marie Curie",
        "pay ₦500 to Ada",
        '{"payee":"Ada","currency":"NGN","amount":"500.00"}',
    ]

    def check(self, out):
        self.assertIn(out["status"], ("accepted", "refused"))
        if out["status"] == "accepted":
            self.assertIs(type(out["amount_minor"]), int)
            self.assertGreater(out["amount_minor"], 0)
            self.assertLessEqual(out["amount_minor"], kobo.MAX_MINOR)
            self.assertIn(out["currency"], kobo.CURRENCIES)
            self.assertTrue(out["payee"])
        else:
            self.assertTrue(out["code"] and out["reason"])

    def test_mutation_fuzz(self):
        rng = random.Random(20261218)
        alphabet = string.printable + "₦€£$¥\u200b\u202e٥５"
        for _ in range(20000):
            text = list(rng.choice(self.SEEDS))
            for _ in range(rng.randint(1, 6)):
                op = rng.random()
                if not text:
                    break
                at = rng.randrange(len(text))
                if op < 0.4:
                    text[at] = rng.choice(alphabet)
                elif op < 0.6:
                    text.insert(at, rng.choice(alphabet))
                elif op < 0.8:
                    del text[at]
                else:
                    text[at:at] = list(rng.choice(self.SEEDS))
            mutated = "".join(text)
            self.check(parse_instruction(mutated))
            self.check(parse_json_instruction(mutated))

    def test_random_garbage_fuzz(self):
        rng = random.Random(42)
        for _ in range(5000):
            text = "".join(rng.choice(string.printable)
                           for _ in range(rng.randint(0, 120)))
            self.check(parse_instruction(text))
            self.check(parse_json_instruction(text))


class TestRedTeamHardening(unittest.TestCase):
    """Regressions from a judge-style red-team pass (Dec 18): each case
    here was accepted, mislabelled, or crashed before the fix."""

    def test_word_grammar_holes(self):
        # 'and' doubled, or followed by a scale: "five hundred and
        # thousand" used to read as 500,000.
        refused(self, "pay one hundred and and five NGN to Ada",
                "MALFORMED_WORDS")
        refused(self, "pay five hundred and thousand NGN to Ada",
                "MALFORMED_WORDS")
        refused(self, "pay one thousand and and five NGN to Ada",
                "MALFORMED_WORDS")
        refused(self, "pay one thousand a hundred NGN to Ada",
                "MALFORMED_WORDS")
        # Hyphens join parts; they do not trail, double, or stand alone.
        for text in ["pay twenty- NGN to Ada", "pay twenty--one NGN to Ada",
                     "pay twenty - one NGN to Ada"]:
            refused(self, text)
        accepted(self, "pay one hundred and five NGN to Ada", 10500)
        accepted(self, "pay twenty-one NGN to Ada", 2100)

    def test_keyword_case_is_not_silent(self):
        # Uppercase TO/REF used to be swallowed into the payee.
        refused(self, "pay 10 NGN to Ada TO Grace", "AMBIGUOUS_PAYEE")
        refused(self, "pay 10 NGN to Ada REF rent-dec", "AMBIGUOUS_REF")
        refused(self, "pay 10 NGN to Ada Ref Smith", "AMBIGUOUS_REF")
        accepted(self, "pay 10 NGN to Ada ref rent-dec", 1000, ref="rent-dec")

    def test_homoglyph_and_digit_payees(self):
        refused(self, "pay 10 NGN to Аda Lovelace", "BAD_PAYEE")  # Cyrillic А
        refused(self, "pay 10 NGN to Ada Ω", "BAD_PAYEE")          # Greek in Latin
        refused(self, "pay 10 NGN to Agent ٤٧", "BAD_PAYEE")       # Arabic-Indic
        refused(self, "pay 10 NGN to Ada½", "BAD_PAYEE")
        refused(self, "pay 10 NGN to 'Ada", "BAD_PAYEE")
        refused(self, "pay 10 NGN to Ada-", "BAD_PAYEE")
        accepted(self, "pay 10 NGN to José 李", 1000)   # genuinely mixed names
        accepted(self, "pay 10 NGN to Tolu A.", 1000)

    def test_non_ascii_whitespace_and_format(self):
        refused(self, "pay\u00a010 NGN to Ada", "HIDDEN_CHARACTER")   # NBSP
        refused(self, "pay 10 NGN to Ada\u2028Lovelace", "HIDDEN_CHARACTER")
        refused(self, "pay 10\u2060 NGN to Ada", "HIDDEN_CHARACTER")  # word joiner
        refused(self, "pay 10 NGN to Ada\U000e0041", "HIDDEN_CHARACTER")  # tag

    def test_cross_check_chain_refused_not_recursed(self):
        refused(self, "pay 5 (5) (5) NGN to Ada", "MALFORMED_AMOUNT")
        refused(self, "pay 5" + " (5)" * 1000 + " NGN to Ada",
                "MALFORMED_AMOUNT")

    def test_ambiguous_r_symbol_and_spaced_symbol(self):
        refused(self, "pay R500 ZAR to Ada", "AMBIGUOUS_SYMBOL")
        accepted(self, "pay € 500 to Ada", 50000, currency="EUR")

    def test_pretty_json_and_negative_minor(self):
        out = parse_json_instruction(
            '{\n  "payee": "Ada  Lovelace",\n  "currency": "NGN",\n'
            '  "amount": "5.00"\n}')
        self.assertEqual(out["status"], "accepted", out)
        self.assertEqual(out["payee"], "Ada Lovelace")
        out = parse_json_instruction(
            '{"payee":"Ada","currency":"NGN","amount_minor":-5}')
        self.assertEqual(out["code"], "NEGATIVE_AMOUNT")
        # Duplicate key hidden behind a unicode escape is still duplicate.
        out = parse_json_instruction(
            '{"payee":"Ada","currency":"NGN","amount":"5.00",'
            '"\\u0061mount":"9.00"}')
        self.assertEqual(out["code"], "DUPLICATE_KEY")

    def test_batch_and_verify_never_raise_on_hostile_types(self):
        outcomes, receipts = process_batch(
            [123, None, "pay 10 NGN to Ada"])
        self.assertEqual([o["status"] for o in outcomes],
                         ["refused", "refused", "accepted"])
        ok, _, _ = verify_receipts(receipts)
        self.assertTrue(ok)
        self.assertFalse(verify_receipts("abc")[0])
        self.assertFalse(verify_receipts(
            [{"hash": 1, "prev": "0" * 64, "x": {1, 2}}])[0])

    def test_cli_receipts_must_not_overwrite_batch(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "batch.txt")
            Path(path).write_text("pay 10 NGN to Ada\n")
            self.assertEqual(kobo.main(["batch", path, "--receipts", path]), 1)
            self.assertEqual(Path(path).read_text(), "pay 10 NGN to Ada\n")


if __name__ == "__main__":
    unittest.main()
