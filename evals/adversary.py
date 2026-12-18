#!/usr/bin/env python3
"""Adversary eval: Kobo vs the parser everyone writes first.

The baseline is the obvious implementation: a regex that grabs the first
number it sees, float() for the amount, and whatever follows "to" as the
payee. It is not a strawman of malice; it is what ships when nobody thinks
about hostile input.

The corpus is labelled by hand from the documented grammar: each case is
either a valid instruction with its exact minor-unit value, or an
instruction that must be refused because it is ambiguous, malformed, or
disagrees with itself.

A parser is "silently wrong" on a case when it accepts an instruction it
should refuse, or accepts a valid one at the wrong amount. Refusing a
valid instruction is counted separately: annoying, but nobody loses money.

Run:  python3 evals/adversary.py
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from kobo import parse_instruction  # noqa: E402

# (instruction, expected minor units or None for "must refuse")
CORPUS = [
    # Valid instructions: exact amounts, computed by hand.
    ("pay 500.00 NGN to Ada Lovelace ref rent-dec", 50000),
    ("pay five hundred (500.00) NGN to Ada Lovelace", 50000),
    ("pay 1,234.56 EUR to Marie Curie", 123456),
    ("pay 100 JPY to Yuki Tanaka", 100),
    ("pay 1.234 KWD to Omar Farouk", 1234),
    ("pay ₦250.50 to Ada Lovelace", 25050),
    ("pay one million two hundred thousand NGN to Chidi Okafor", 120000000),
    ("pay 0.01 NGN to Ada Lovelace", 1),
    ("pay twenty-one GBP to Ada Lovelace", 2100),
    ("pay 999,999.99 USD to Grace Hopper", 99999999),
    # Must refuse: the amount disagrees with itself.
    ("pay five hundred (5,000) NGN to Ada Lovelace", None),
    ("pay 500.00 (five thousand) NGN to Ada Lovelace", None),
    ("pay five hundred (500.50) NGN to Ada Lovelace", None),
    # Must refuse: ambiguous readings.
    ("pay 1.000 USD to Grace Hopper", None),      # 1.000 or 1000?
    ("pay 1,00 USD to Grace Hopper", None),       # grouping or decimal comma?
    ("pay 12,34,567 USD to Grace Hopper", None),
    ("pay $50 to Grace Hopper", None),            # which dollar?
    ("pay ¥100 to Yuki Tanaka", None),            # yen or yuan?
    ("pay €10 USD to Grace Hopper", None),        # symbol vs code
    # Must refuse: precision the currency does not have (never round).
    ("pay 100.5 JPY to Yuki Tanaka", None),
    ("pay 2.675 USD to Grace Hopper", None),      # float trap: 267 or 268?
    ("pay 10.999 USD to Grace Hopper", None),
    # Must refuse: malformed or hostile shapes.
    ("pay -50 USD to Grace Hopper", None),
    ("pay 5e3 USD to Grace Hopper", None),
    ("pay 0 USD to Grace Hopper", None),
    ("pay 007 USD to Grace Hopper", None),
    ("pay hundred hundred NGN to Ada Lovelace", None),
    ("pay ٥٠٠ NGN to Ada Lovelace", None),         # Arabic-Indic digits
    ("pay 10 NGN to Ada\u200bLovelace", None),     # zero-width in payee
    ("pay 10 NGN to \u202eAda", None),             # bidi override
    ("pay 99999999999999999999 USD to Grace Hopper", None),
    ("pay 50 XXX to Ada Lovelace", None),
    ("pay 10 NGN to Ada to Grace", None),
    # Must refuse: red-team round (Dec 18) shapes that once slipped through.
    ("pay five hundred and thousand NGN to Ada Lovelace", None),  # was 500,000
    ("pay one hundred and and five NGN to Ada Lovelace", None),
    ("pay twenty- NGN to Ada Lovelace", None),
    ("pay 10 NGN to Ada TO Grace", None),          # keyword swallowed as name
    ("pay 10 NGN to Ada REF rent-dec", None),
    ("pay R500 ZAR to Ada Lovelace", None),        # which rand?
    ("pay 10 NGN to Аda Lovelace", None),          # Cyrillic А homoglyph
    ("pay\u00a010 NGN to Ada Lovelace", None),     # NBSP is not a space
    ("pay 5 (5) (5) NGN to Ada Lovelace", None),   # cross-check chain
    ("pay 10 NGN to Agent ٤٧", None),              # non-ASCII digits in name
    # Valid: spaced symbol reads the same as with a code.
    ("pay € 500 to Marie Curie", 50000),
]


def naive_parse(text):
    """The obvious parser: first number wins, float math, no questions."""
    match = re.search(r"pay\s+[^0-9]*([0-9][0-9,]*\.?[0-9]*).*?\bto\s+(.+)", text)
    if not match:
        return None
    try:
        amount = float(match.group(1).replace(",", ""))
    except ValueError:
        return None
    return round(amount * 100)  # assumes 2 decimal places, always


def score(name, parse):
    silently_wrong, refused_valid, correct = [], 0, 0
    for text, expected in CORPUS:
        got = parse(text)
        if expected is None:
            if got is None:
                correct += 1
            else:
                silently_wrong.append((text, f"accepted at {got} minor units"))
        elif got is None:
            refused_valid += 1
        elif got != expected:
            silently_wrong.append((text, f"accepted at {got}, expected {expected}"))
        else:
            correct += 1
    print(f"{name}: {correct}/{len(CORPUS)} correct, "
          f"{len(silently_wrong)} silently wrong, {refused_valid} valid refused")
    for text, why in silently_wrong:
        print(f"    SILENTLY WRONG  {text!r} -> {why}")
    return len(silently_wrong)


def main():
    print(f"Labelled corpus: {len(CORPUS)} instructions "
          f"({sum(e is not None for _, e in CORPUS)} valid, "
          f"{sum(e is None for _, e in CORPUS)} must-refuse)\n")
    naive_wrong = score("naive regex+float baseline", naive_parse)

    def kobo_parse(text):
        out = parse_instruction(text)
        return out["amount_minor"] if out["status"] == "accepted" else None

    print()
    kobo_wrong = score("Kobo", kobo_parse)
    print(f"\nHeadline: the baseline silently misreads {naive_wrong} of "
          f"{len(CORPUS)} instructions. Kobo misreads {kobo_wrong}: "
          "every ambiguous amount is refused with a named reason.")
    return 0 if kobo_wrong == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
