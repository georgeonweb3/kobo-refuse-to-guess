#!/usr/bin/env python3
"""Kobo: the payment-instruction parser that would rather refuse than guess.

Precision lane, Code Olympics Winter Championship 2026.

Kobo turns one payment instruction into exact integer minor units, or it
refuses with a named reason. It never uses floats, never rounds, and never
resolves an ambiguity silently: if two readings of an amount disagree, or an
amount can be read two ways, the answer is a refusal, not a guess.

Text grammar (one instruction):

    pay AMOUNT CURRENCY to PAYEE [ref REFERENCE]

    AMOUNT   digits      1,234.56   (grouping, if present, must be exact)
             words       one thousand two hundred thirty-four
             cross-check five hundred (500.00)   or   500.00 (five hundred)
             symbol      a currency symbol may prefix the digits: ₦500.00
    CURRENCY an ISO code from the table below (NGN, USD, EUR, GBP, GHS,
             KES, ZAR, CHF, JPY, KRW, KWD, BHD). A symbol with no code is
             accepted only when it names one currency (₦, €, £); $ and ¥
             are refused as ambiguous.
    PAYEE    1-64 chars: letters, digits, spaces, . ' - ; must contain a letter.
    REFERENCE 3-32 chars: letters, digits, - _ ; starts alphanumeric.

JSON grammar (for agent tool calls): an object with exactly the keys
payee, currency, and one of amount (decimal string) or amount_minor
(integer), plus optional ref. Duplicate keys, floats, unknown keys and
non-finite constants are refused.

Every refusal is data: {"status": "refused", "code": ..., "reason": ...}.
The parser raises nothing on hostile input; refusal is the defined outcome.
"""

import hashlib
import json
import os
import re
import sys
import unicodedata

# code -> (minor-unit exponent, subunit name). The exponent is the whole
# point: JPY has no minor unit, KWD has three decimal places. An amount
# with more precision than the currency allows is refused, never rounded.
CURRENCIES = {
    "NGN": (2, "kobo"), "USD": (2, "cent"), "EUR": (2, "cent"),
    "GBP": (2, "penny"), "GHS": (2, "pesewa"), "KES": (2, "cent"),
    "ZAR": (2, "cent"), "CHF": (2, "rappen"), "JPY": (0, None),
    "KRW": (0, None), "KWD": (3, "fils"), "BHD": (3, "fils"),
}
# Symbols that name exactly one supported currency. $ (USD/CAD/AUD/...) and
# ¥ (JPY/CNY) are deliberately absent: symbol-only use is refused.
SYMBOLS = {"₦": "NGN", "€": "EUR", "£": "GBP"}
AMBIGUOUS_SYMBOLS = {"$", "¥", "₹", "R"}

MAX_INPUT = 4096          # one instruction, characters
MAX_BATCH_BYTES = 1_048_576
MAX_BATCH_LINES = 10_000
MAX_MINOR = 10**18        # hard cap: refuse rather than carry absurd money
MAX_PAYEE = 64

ONES = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19,
}
TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
SCALES = {"thousand": 10**3, "million": 10**6, "billion": 10**9,
          "trillion": 10**12}

# Characters that change how text renders without changing its bytes:
# bidi overrides, zero-width joiners/spaces, BOM, soft hyphen. A payee or
# amount carrying one is an attempt to make a human read a different
# instruction from the one the machine executes, so it is refused outright.
FORMAT_CHARS = set("\u200b\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d"
                   "\u202e\u2066\u2067\u2068\u2069\ufeff\u00ad")


class Refusal(Exception):
    """Internal control flow; always converted to refusal data at the edge."""

    def __init__(self, code, reason):
        super().__init__(reason)
        self.code = code
        self.reason = reason


def refuse(code, reason):
    raise Refusal(code, reason)


def check_text_hygiene(text, allow_newlines=False):
    if not isinstance(text, str):
        refuse("NOT_TEXT", "instruction is not text")
    if len(text) > MAX_INPUT:
        refuse("TOO_LARGE", f"instruction is {len(text)} chars, limit {MAX_INPUT}")
    if not text.strip():
        refuse("EMPTY", "instruction is empty")
    # JSON text may be pretty-printed; a text instruction may not smuggle
    # a second line past the reader. Both refuse every other control,
    # every format character (Cf: word joiner, tag chars, bidi marks,
    # not just the FORMAT_CHARS shortlist), line/paragraph separators,
    # and non-ASCII spaces (NBSP grouping is a locale trap, not a space).
    allowed_controls = "\t\r\n" if allow_newlines else "\t"
    for ch in text:
        category = unicodedata.category(ch)
        if ch in FORMAT_CHARS or category == "Cf":
            refuse("HIDDEN_CHARACTER",
                   f"invisible/format character U+{ord(ch):04X} is not allowed")
        if category in ("Cc", "Cs") and ch not in allowed_controls:
            refuse("CONTROL_CHARACTER",
                   f"control character U+{ord(ch):04X} is not allowed")
        if category in ("Zl", "Zp") or (category == "Zs" and ch != " "):
            refuse("HIDDEN_CHARACTER",
                   f"non-ASCII whitespace U+{ord(ch):04X} is not allowed; "
                   "use a plain space")
    return unicodedata.normalize("NFC", text)


def parse_digit_amount(token, currency):
    """Exact decimal string -> minor units. No float ever touches money."""
    exponent, _ = CURRENCIES[currency]
    if token.startswith(("+", "-")):
        refuse("SIGNED_AMOUNT", "signed amounts are refused; state a positive amount")
    if "e" in token or "E" in token:
        refuse("EXPONENT_AMOUNT", "exponent notation is refused; write the amount out")
    if any(not ch.isascii() and ch.isdigit() for ch in token):
        refuse("NON_ASCII_DIGIT",
               "non-ASCII digits are refused; use 0-9 so the amount reads one way")
    if token.count(".") > 1:
        refuse("MALFORMED_AMOUNT", f"{token!r} has more than one decimal point")
    whole, dot, frac = token.partition(".")
    if not whole:
        refuse("MALFORMED_AMOUNT", f"{token!r} has no whole-number part")
    if dot and not frac:
        refuse("MALFORMED_AMOUNT", f"{token!r} ends in a bare decimal point")
    if frac and not frac.isdigit():
        refuse("MALFORMED_AMOUNT", f"fraction {frac!r} is not digits")
    if "," in whole:
        # Grouping is a claim about magnitude. 1,00 and 12,34,567 claim
        # different systems; only exact thousands grouping is accepted.
        groups = whole.split(",")
        if not (1 <= len(groups[0]) <= 3 and groups[0].isdigit()
                and all(len(g) == 3 and g.isdigit() for g in groups[1:])):
            refuse("AMBIGUOUS_GROUPING",
                   f"{token!r} is not exact thousands grouping; "
                   "write 1,234.56 or 1234.56")
        whole_digits = "".join(groups)
    else:
        if not whole.isdigit():
            refuse("MALFORMED_AMOUNT", f"{token!r} is not a decimal amount")
        whole_digits = whole
    if len(whole_digits) > 1 and whole_digits.startswith("0"):
        refuse("LEADING_ZERO",
               f"{token!r} has a leading zero; write the amount plainly")
    if dot and exponent == 0:
        refuse("EXCESS_PRECISION",
               f"{currency} has no minor unit; {token!r} must be a whole amount")
    if len(frac) > exponent:
        refuse("EXCESS_PRECISION",
               f"{currency} allows {exponent} decimal place(s); {token!r} "
               "would need rounding, and Kobo never rounds money")
    minor = int(whole_digits) * 10**exponent
    if frac:
        minor += int(frac.ljust(exponent, "0"))
    return minor


def parse_word_amount(words):
    """English amount in whole major units -> integer major units.

    Strict scale grammar: each scale (thousand/million/...) may appear once,
    in descending order, with a 1-999 group in front of it. "one hundred
    hundred" and "thousand thousand" are refused, not repaired.
    """
    tokens = []
    for word in words:
        tokens.extend(part for part in word.split("-") if part)
    if not tokens:
        refuse("MALFORMED_WORDS", "empty amount in words")
    if tokens == ["zero"]:
        return 0
    if "zero" in tokens:
        refuse("MALFORMED_WORDS", "'zero' only stands alone as an amount")
    total = 0
    group = 0          # current 0-999 group being built
    group_state = 0    # 0 empty, 1 ones/teens, 2 tens, 3 hundred seen
    last_scale = None
    after_and = False  # 'and' must be followed by a ones/teens/tens word
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "and":
            # Only the British forms "one hundred and five" and
            # "one thousand and five"; a stray, doubled or trailing "and"
            # is refused, and what follows it must be a small word:
            # "five hundred and thousand" is not 500,000, it is broken.
            after_hundred = group_state == 3
            after_scale = group == 0 and total > 0
            nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
            if (after_and or not (after_hundred or after_scale)
                    or nxt not in ONES and nxt not in TENS):
                refuse("MALFORMED_WORDS", "misplaced 'and' in amount in words")
            after_and = True
            i += 1
            continue
        if tok in ("a", "an"):
            # "a hundred", "a thousand" only, and only at the start;
            # "one thousand a hundred" and a bare "a" are not amounts.
            nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
            if (after_and or total or group_state != 0 or group != 0
                    or nxt not in ("hundred", *SCALES)):
                refuse("MALFORMED_WORDS", "misplaced 'a' in amount in words")
            group += 1
            group_state = 1
            i += 1
            continue
        if after_and and tok not in ONES and tok not in TENS:
            refuse("MALFORMED_WORDS", "misplaced 'and' in amount in words")
        after_and = False
        if tok in ONES and ONES[tok] < 10:
            if group_state == 1:
                refuse("MALFORMED_WORDS", f"two unit words in a row near {tok!r}")
            group += ONES[tok]
            group_state = 1
        elif tok in ONES:  # ten..nineteen
            if group_state not in (0, 3):
                refuse("MALFORMED_WORDS", f"misplaced {tok!r} in amount in words")
            group += ONES[tok]
            group_state = 1
        elif tok in TENS:
            if group_state not in (0, 3):
                refuse("MALFORMED_WORDS", f"misplaced {tok!r} in amount in words")
            group += TENS[tok]
            group_state = 2
        elif tok == "hundred":
            if group_state != 1 or group >= 10:
                refuse("MALFORMED_WORDS",
                       "'hundred' needs a single unit word before it")
            group *= 100
            group_state = 3
        elif tok in SCALES:
            scale = SCALES[tok]
            if group == 0:
                refuse("MALFORMED_WORDS", f"{tok!r} needs an amount before it")
            if last_scale is not None and scale >= last_scale:
                refuse("MALFORMED_WORDS",
                       f"scale {tok!r} is repeated or out of order")
            total += group * scale
            group = 0
            group_state = 0
            last_scale = scale
        else:
            refuse("UNKNOWN_WORD", f"{tok!r} is not an amount word Kobo accepts")
        i += 1
    return total + group


def words_for(number):
    """Integer -> English words (used by tests to round-trip the parser)."""
    if number == 0:
        return "zero"
    small = {v: k for k, v in {**ONES, **TENS}.items()}
    parts = []
    for name, scale in sorted(SCALES.items(), key=lambda kv: -kv[1]):
        if number >= scale:
            parts.append(words_for(number // scale) + " " + name)
            number %= scale
    if number >= 100:
        parts.append(small[number // 100] + " hundred")
        number %= 100
    if number >= 20:
        word = small[number - number % 10]
        if number % 10:
            word += "-" + small[number % 10]
        parts.append(word)
    elif number:
        parts.append(small[number])
    return " ".join(parts)


def validate_payee(payee):
    if not isinstance(payee, str):
        refuse("BAD_PAYEE", "payee is not text")
    payee = unicodedata.normalize("NFC", payee)
    if any(unicodedata.category(ch) in ("Cc", "Cs") and ch != "\t"
           for ch in payee):
        refuse("BAD_PAYEE", "payee contains a control character")
    # Whitespace is not meaning, in JSON exactly as in text: runs of
    # spaces/tabs collapse to one space instead of refusing one mode
    # and accepting the other.
    payee = re.sub(r"[ \t]+", " ", payee).strip()
    if not payee:
        refuse("BAD_PAYEE", "payee is empty")
    if len(payee) > MAX_PAYEE:
        refuse("BAD_PAYEE", f"payee is longer than {MAX_PAYEE} characters")
    if not any(ch.isalpha() for ch in payee):
        refuse("BAD_PAYEE", "payee must contain a letter")
    if not payee[0].isalpha() or not (payee[-1].isalpha()
                                     or payee[-1].isascii() and payee[-1].isdigit()
                                     or payee[-1] == "."):
        refuse("BAD_PAYEE", "payee must start with a letter and end with "
                            "a letter, digit or full stop")
    scripts = set()
    for ch in payee:
        if ch in FORMAT_CHARS or unicodedata.category(ch) in ("Cc", "Cf", "Cs"):
            refuse("BAD_PAYEE", f"payee contains a hidden/control character U+{ord(ch):04X}")
        # Letters of any script, but digits are 0-9 only: Arabic-Indic
        # digits, vulgar fractions and roman numerals are not a name.
        if not (ch.isalpha() or ch.isascii() and ch.isdigit() or ch in " .'-"):
            refuse("BAD_PAYEE", f"payee character {ch!r} is not allowed")
        if ch.isalpha():
            scripts.add(unicodedata.name(ch, "").split(" ", 1)[0])
    # Homoglyph defence: a Cyrillic or Greek lookalike inside an
    # otherwise Latin name ("Аda" with a Cyrillic А) reads as one
    # payee to a human and is a different string to the machine.
    if "LATIN" in scripts and scripts & {"CYRILLIC", "GREEK"}:
        refuse("BAD_PAYEE", "payee mixes Latin with Cyrillic/Greek "
                            "lookalike letters; refusing a homoglyph name")
    if payee.split()[0].lower() in ("to", "ref", "pay"):
        refuse("BAD_PAYEE", "payee starts with a grammar keyword; ambiguous")
    return payee


def validate_ref(ref):
    if ref is None:
        return None
    if not isinstance(ref, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{2,31}", ref):
        refuse("BAD_REF", "reference must be 3-32 chars of letters, digits, - or _")
    return ref


def finish(minor, currency, payee, ref):
    if minor < 0:
        refuse("NEGATIVE_AMOUNT", "amount is negative; state a positive amount")
    if minor == 0:
        refuse("ZERO_AMOUNT", "amount is zero; a payment of nothing is refused")
    if minor > MAX_MINOR:
        refuse("AMOUNT_TOO_LARGE", f"amount exceeds the {MAX_MINOR} minor-unit cap")
    exponent, _ = CURRENCIES[currency]
    whole, frac = divmod(minor, 10**exponent)
    display = f"{whole:,}"
    if exponent:
        display += f".{frac:0{exponent}d}"
    return {
        "status": "accepted",
        "amount_minor": minor,
        "currency": currency,
        "amount_display": f"{display} {currency}",
        "payee": payee,
        "ref": ref,
    }


def resolve_amount(amount_text, currency):
    """Amount field of the text grammar -> minor units, cross-checks included."""
    exponent, _ = CURRENCIES[currency]
    text = amount_text.strip()
    # Cross-check form: one representation in parentheses, one outside.
    # Both must agree to the minor unit. This is the headline refusal:
    # "five hundred (5,000)" is how altered cheques and prompt-injected
    # agent instructions disagree with themselves.
    match = re.fullmatch(r"(.+?)\s*\(([^()]*)\)", text)
    if match:
        outer, inner = match.group(1).strip(), match.group(2).strip()
        if not outer or not inner:
            refuse("MALFORMED_AMOUNT", "empty side of a cross-checked amount")
        if "(" in outer or ")" in outer:
            # One cross-check pair, never a chain: "5 (5) (5) (5)..."
            # is refused outright instead of recursing on hostile input.
            refuse("MALFORMED_AMOUNT",
                   "only one parenthesised cross-check is allowed")
        outer_minor = resolve_amount(outer, currency)
        inner_minor = resolve_amount(inner, currency)
        if outer_minor != inner_minor:
            refuse("AMOUNT_MISMATCH",
                   f"amount disagrees with itself: one reading is "
                   f"{outer_minor} minor units, the other is {inner_minor}; "
                   "refusing to pick one")
        return outer_minor
    if "(" in text or ")" in text:
        refuse("MALFORMED_AMOUNT", "unbalanced parentheses in amount")
    if text[:1] in ("+", "-"):
        refuse("SIGNED_AMOUNT", "signed amounts are refused; state a positive amount")
    # Optional currency symbol prefix on a digit amount.
    if text and not text[0].isalnum():
        symbol, rest = text[0], text[1:].strip()
        if symbol in AMBIGUOUS_SYMBOLS:
            refuse("AMBIGUOUS_SYMBOL",
                   f"{symbol!r} names more than one currency; use the ISO code")
        if symbol not in SYMBOLS:
            refuse("MALFORMED_AMOUNT", f"unexpected symbol {symbol!r} before amount")
        if SYMBOLS[symbol] != currency:
            refuse("SYMBOL_MISMATCH",
                   f"symbol {symbol!r} is {SYMBOLS[symbol]}, not {currency}")
        if not rest:
            refuse("MALFORMED_AMOUNT", "symbol with no amount after it")
        return parse_digit_amount(rest, currency)
    if re.fullmatch(r"R[0-9][0-9.,]*", text):
        refuse("AMBIGUOUS_SYMBOL",
               "'R' names more than one currency; use the ISO code")
    if re.fullmatch(r"[0-9][0-9.,eE+-]*", text):
        return parse_digit_amount(text, currency)
    # Hyphens join word parts ("twenty-one"); they do not trail, double,
    # or stand alone ("twenty-", "twenty--one", "twenty - one").
    if re.fullmatch(r"[A-Za-z]+(?:-[A-Za-z]+)*(?: [A-Za-z]+(?:-[A-Za-z]+)*)*",
                    text):
        return parse_word_amount(text.lower().split()) * 10**exponent
    refuse("MALFORMED_AMOUNT", f"cannot read amount {text!r} one way")


def parse_instruction(text):
    """Text instruction -> accepted dict or refusal dict. Never raises."""
    try:
        text = check_text_hygiene(text)
        stripped = " ".join(text.split())
        match = re.fullmatch(
            r"pay\s+(.+?)\s+([A-Z]{3})\s+to\s+(.+)", stripped)
        if match:
            amount_text, currency, rest = match.groups()
            if currency not in CURRENCIES:
                refuse("UNKNOWN_CURRENCY",
                       f"{currency} is not a currency Kobo supports "
                       f"({', '.join(sorted(CURRENCIES))})")
        else:
            # Symbol-only currency: pay ₦500.00 to Ada (space after the
            # symbol is the same instruction as with a code: pay € 500)
            match = re.fullmatch(r"pay\s+(\S+)\s+to\s+(.+)", stripped)
            spaced = None
            if not match:
                spaced = re.fullmatch(r"pay\s+([₦€£])\s+(\S+)\s+to\s+(.+)",
                                      stripped)
            if spaced:
                amount_text = spaced.group(1) + spaced.group(2)
                rest = spaced.group(3)
                currency = SYMBOLS[spaced.group(1)]
                match = spaced
            if not match:
                refuse("MALFORMED_INSTRUCTION",
                       "expected: pay AMOUNT CURRENCY to PAYEE [ref REFERENCE]")
            if not spaced:
                amount_text, rest = match.groups()
            symbol = amount_text[:1]
            if symbol in AMBIGUOUS_SYMBOLS:
                refuse("AMBIGUOUS_SYMBOL",
                       f"{symbol!r} names more than one currency; use the ISO code")
            if symbol not in SYMBOLS:
                refuse("MALFORMED_INSTRUCTION",
                       "expected: pay AMOUNT CURRENCY to PAYEE [ref REFERENCE]")
            currency = SYMBOLS[symbol]
        # Split an optional trailing "ref X". A second "ref" inside the
        # payee would make the split ambiguous, so it is refused.
        ref = None
        ref_match = re.fullmatch(r"(.+?)\s+(ref)\s+(\S+)", rest,
                                 re.IGNORECASE)
        if ref_match:
            rest, keyword, ref = ref_match.groups()
            if keyword != "ref":
                # "Ada REF rent-dec": keyword or part of the name?
                # Refusing beats silently paying a payee named that.
                refuse("AMBIGUOUS_REF",
                       "'ref' must be lowercase to be the keyword; "
                       "a capitalised 'REF' in the payee is ambiguous")
            if re.search(r"\bref\b", rest, re.IGNORECASE):
                refuse("AMBIGUOUS_REF", "payee itself contains 'ref'; ambiguous")
        elif re.search(r"\bref\b", rest, re.IGNORECASE):
            refuse("BAD_REF", "'ref' must be followed by one reference token")
        if re.search(r"\bto\b", rest, re.IGNORECASE):
            refuse("AMBIGUOUS_PAYEE",
                   "payee contains 'to'; Kobo will not guess where the payee starts")
        payee = validate_payee(rest)
        ref = validate_ref(ref)
        minor = resolve_amount(amount_text, currency)
        return finish(minor, currency, payee, ref)
    except Refusal as err:
        return {"status": "refused", "code": err.code, "reason": err.reason}
    except Exception as err:  # last-resort guard: hostile input, not a crash
        return {"status": "refused", "code": "UNREADABLE",
                "reason": f"instruction could not be read safely ({type(err).__name__})"}


def _reject_constant(name):
    raise Refusal("NON_FINITE", f"JSON constant {name} is not money")


def _no_duplicate_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise Refusal("DUPLICATE_KEY",
                          f"JSON key {key!r} appears twice; refusing to pick one")
        obj[key] = value
    return obj


def parse_json_instruction(text):
    """Agent tool-call JSON -> accepted dict or refusal dict. Never raises."""
    try:
        text = check_text_hygiene(text, allow_newlines=True)
        try:
            data = json.loads(text, object_pairs_hook=_no_duplicate_keys,
                              parse_constant=_reject_constant)
        except Refusal:
            raise
        except (ValueError, RecursionError):
            refuse("MALFORMED_JSON", "input is not valid JSON")
        if not isinstance(data, dict):
            refuse("MALFORMED_JSON", "instruction must be a JSON object")
        allowed = {"payee", "currency", "amount", "amount_minor", "ref"}
        unknown = sorted(set(data) - allowed)
        if unknown:
            refuse("UNKNOWN_FIELD",
                   f"unknown field(s) {', '.join(unknown)}; refusing to ignore them")
        if ("amount" in data) == ("amount_minor" in data):
            refuse("AMOUNT_FIELD",
                   "give exactly one of amount (decimal string) or amount_minor (integer)")
        currency = data.get("currency")
        if currency not in CURRENCIES:
            refuse("UNKNOWN_CURRENCY", f"currency {currency!r} is not supported")
        payee = validate_payee(data.get("payee"))
        ref = validate_ref(data.get("ref"))
        if "amount_minor" in data:
            minor = data["amount_minor"]
            if isinstance(minor, bool) or not isinstance(minor, int):
                refuse("AMOUNT_NOT_INTEGER",
                       "amount_minor must be an integer; floats are not money")
        else:
            amount = data["amount"]
            if isinstance(amount, bool) or not isinstance(amount, str):
                refuse("AMOUNT_NOT_STRING",
                       "amount must be a decimal string like \"1234.56\"; "
                       "a JSON number may already have lost precision")
            minor = parse_digit_amount(amount.strip(), currency)
        return finish(minor, currency, payee, ref)
    except Refusal as err:
        return {"status": "refused", "code": err.code, "reason": err.reason}
    except Exception as err:
        return {"status": "refused", "code": "UNREADABLE",
                "reason": f"instruction could not be read safely ({type(err).__name__})"}


def canonical(outcome):
    return json.dumps(outcome, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


def process_batch(lines):
    """Lines -> (outcomes, receipts). Receipts hash-chain every outcome,
    accepted or refused, so editing history breaks the chain visibly."""
    if isinstance(lines, str):
        lines = lines.splitlines()
    outcomes, receipts = [], []
    seen_refs = {}
    prev = "0" * 64
    for number, raw in enumerate(lines, 1):
        if not isinstance(raw, str):
            outcome = {"status": "refused", "code": "NOT_TEXT",
                       "reason": "batch line is not text"}
            outcome = {"line": number, **outcome}
            digest = hashlib.sha256(
                (prev + canonical(outcome)).encode()).hexdigest()
            receipts.append({**outcome, "prev": prev, "hash": digest})
            outcomes.append(outcome)
            prev = digest
            continue
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        outcome = parse_instruction(line)
        if outcome["status"] == "accepted" and outcome["ref"]:
            if outcome["ref"] in seen_refs:
                outcome = {"status": "refused", "code": "DUPLICATE_REF",
                           "reason": f"reference {outcome['ref']!r} already used "
                                     f"on line {seen_refs[outcome['ref']]}; "
                                     "a repeated reference is how double payments hide"}
            else:
                seen_refs[outcome["ref"]] = number
        outcome = {"line": number, **outcome}
        digest = hashlib.sha256((prev + canonical(outcome)).encode()).hexdigest()
        receipts.append({**outcome, "prev": prev, "hash": digest})
        outcomes.append(outcome)
        prev = digest
    return outcomes, receipts


def verify_receipts(receipts):
    """Recompute the chain. Returns (ok, first_bad_index_or_None, message)."""
    if not isinstance(receipts, (list, tuple)):
        return False, None, "receipts must be a list of receipt objects"
    prev = "0" * 64
    for index, receipt in enumerate(receipts):
        if not isinstance(receipt, dict) or "hash" not in receipt or "prev" not in receipt:
            return False, index, f"receipt {index} is malformed"
        outcome = {k: v for k, v in receipt.items() if k not in ("hash", "prev")}
        try:
            expect = hashlib.sha256(
                (prev + canonical(outcome)).encode()).hexdigest()
        except (TypeError, ValueError):
            return False, index, f"receipt {index} is malformed"
        if receipt["prev"] != prev or receipt["hash"] != expect:
            return False, index, (f"receipt {index} (line {receipt.get('line')}) "
                                  "does not match its hash; the chain was edited")
        prev = receipt["hash"]
    return True, None, f"chain intact: {len(receipts)} receipt(s) verified"


DEMO = [
    "pay five hundred (500.00) NGN to Ada Lovelace ref rent-dec",
    "pay five hundred (5,000) NGN to Ada Lovelace",
    "pay 1.000 USD to Grace Hopper",
    "pay $50 to Grace Hopper",
    "pay 100.5 JPY to Yuki Tanaka",
    "pay 1.234 KWD to Omar Farouk",
    "pay 1,234.56 EUR to Marie Curie ref lab-01",
    "pay one million two hundred thousand NGN to Chidi Okafor",
]


def _print_outcome(outcome):
    if outcome["status"] == "accepted":
        print(f"ACCEPTED  {outcome['amount_display']}  "
              f"({outcome['amount_minor']} minor units)  to {outcome['payee']}"
              + (f"  ref {outcome['ref']}" if outcome["ref"] else ""))
    else:
        print(f"REFUSED   {outcome['code']}: {outcome['reason']}")


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__.split("Text grammar")[0].strip())
        print("\nCommands:\n"
              "  python3 -m kobo parse \"pay 500.00 NGN to Ada\"\n"
              "  python3 -m kobo parse --json '{\"payee\":\"Ada\","
              "\"currency\":\"NGN\",\"amount\":\"500.00\"}'\n"
              "  python3 -m kobo batch examples/batch.txt [--receipts receipts.jsonl]\n"
              "  python3 -m kobo verify receipts.jsonl\n"
              "  python3 -m kobo demo\n"
              "Exit codes: 0 accepted, 2 refused, 1 usage/IO error.")
        return 0 if argv else 1
    command, args = argv[0], argv[1:]
    try:
        if command == "demo":
            for line in DEMO:
                print(f"> {line}")
                _print_outcome(parse_instruction(line))
            return 0
        if command == "parse":
            if args[:1] == ["--json"]:
                if len(args) != 2:
                    print("usage: parse --json '<json>'", file=sys.stderr)
                    return 1
                outcome = parse_json_instruction(args[1])
            elif len(args) == 1:
                outcome = parse_instruction(args[0])
            else:
                print("usage: parse '<instruction>'", file=sys.stderr)
                return 1
            _print_outcome(outcome)
            print(canonical(outcome))
            return 0 if outcome["status"] == "accepted" else 2
        if command == "batch":
            receipts_path = None
            if "--receipts" in args:
                at = args.index("--receipts")
                if at + 1 >= len(args):
                    print("usage: batch <file> [--receipts <file>]", file=sys.stderr)
                    return 1
                receipts_path = args[at + 1]
                args = args[:at] + args[at + 2:]
            if len(args) != 1:
                print("usage: batch <file> [--receipts <file>]", file=sys.stderr)
                return 1
            if receipts_path and os.path.realpath(receipts_path) == \
                    os.path.realpath(args[0]):
                print("error: receipts file must not overwrite the batch file",
                      file=sys.stderr)
                return 1
            with open(args[0], "rb") as handle:
                raw = handle.read(MAX_BATCH_BYTES + 1)
            if len(raw) > MAX_BATCH_BYTES:
                print(f"REFUSED   TOO_LARGE: batch exceeds {MAX_BATCH_BYTES} bytes")
                return 2
            lines = raw.decode("utf-8", errors="replace").splitlines()
            if len(lines) > MAX_BATCH_LINES:
                print(f"REFUSED   TOO_LARGE: batch exceeds {MAX_BATCH_LINES} lines")
                return 2
            outcomes, receipts = process_batch(lines)
            for outcome in outcomes:
                print(f"line {outcome['line']}: ", end="")
                _print_outcome(outcome)
            accepted = sum(o["status"] == "accepted" for o in outcomes)
            print(f"{accepted} accepted, {len(outcomes) - accepted} refused, "
                  f"{len(outcomes)} total")
            if receipts_path:
                with open(receipts_path, "w", encoding="utf-8") as handle:
                    for receipt in receipts:
                        handle.write(canonical(receipt) + "\n")
                print(f"receipts written to {receipts_path} "
                      f"(verify: python3 -m kobo verify {receipts_path})")
            return 0 if accepted == len(outcomes) else 2
        if command == "verify":
            if len(args) != 1:
                print("usage: verify <receipts.jsonl>", file=sys.stderr)
                return 1
            receipts = []
            with open(args[0], "rb") as handle:
                raw = handle.read(MAX_BATCH_BYTES * 32 + 1)
            if len(raw) > MAX_BATCH_BYTES * 32:
                print("REFUSED   TOO_LARGE: receipts file exceeds "
                      f"{MAX_BATCH_BYTES * 32} bytes")
                return 2
            for line in raw.decode("utf-8").splitlines():
                if line.strip():
                    receipts.append(json.loads(line))
            if len(receipts) > MAX_BATCH_LINES * 10:
                print("REFUSED   TOO_LARGE: receipts file exceeds "
                      f"{MAX_BATCH_LINES * 10} receipts")
                return 2
            ok, _, message = verify_receipts(receipts)
            print(("OK        " if ok else "BROKEN    ") + message)
            return 0 if ok else 2
        print(f"unknown command {command!r}; try --help", file=sys.stderr)
        return 1
    except OSError as err:
        print(f"error: {err.strerror or err}", file=sys.stderr)
        return 1
    except ValueError:
        print("error: receipts file is not valid JSON lines", file=sys.stderr)
        return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        # `kobo demo | head` is a closed pipe, not a crash to report.
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        except OSError:
            pass
        sys.exit(1)
