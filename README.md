# Kobo — the payment parser that would rather refuse than guess

**Discipline: Precision** · Code Olympics Winter Championship 2026 · George Agbe (solo)

> `pay five hundred (5,000) NGN to Ada` → **REFUSED `AMOUNT_MISMATCH`**:
> the words say 500, the digits say 5,000, and Kobo will not pick one.
> A regex-and-float parser pays one of them silently.

Kobo turns one payment instruction into exact integer minor units — or
refuses it with a named reason. It never uses floats, never rounds, and
never resolves an ambiguity quietly. That refusal-first stance is the
product: in payments, a loud "no" costs a retry; a silent misread costs
money. The same shape shows up in altered cheques (words vs digits),
prompt-injected agent tool calls (duplicate JSON keys, float amounts),
and locale traps (`1.000` is one-thousand in Berlin and one-point-zero
in Lagos).

**Proof, up front.** `evals/adversary.py` runs a hand-labelled corpus of
44 instructions (11 valid, 33 must-refuse) against Kobo and against the
obvious baseline — a regex that grabs the first number, `float()` math,
2-decimal assumption. The baseline is **silently wrong on 30 of 44**
(it accepts the altered amount, rounds `2.675 USD` to 268, reads
`100 JPY` as 10000 minor units, pays `-50` as 50). **Kobo is wrong on
0 of 44**, and refuses none of the valid ones. Run it yourself below.

Live demo page: https://georgeonweb3.github.io/kobo-refuse-to-guess/
(recorded output from the commands below; the code is the source of truth)

## Run it (Python 3.10+, standard library only, nothing to install)

```bash
python3 -m kobo demo
python3 -m kobo parse "pay five hundred (500.00) NGN to Ada Lovelace ref rent-dec"
python3 -m kobo parse "pay five hundred (5,000) NGN to Ada Lovelace"
python3 -m kobo parse --json '{"payee":"Ada","currency":"NGN","amount":"500.00"}'
python3 -m kobo batch examples/batch.txt --receipts receipts.jsonl
python3 -m kobo verify receipts.jsonl
python3 evals/adversary.py
```

Exit codes: `0` accepted, `2` refused (a defined outcome, not a crash),
`1` usage/IO error. No input produces a traceback.

## Test it — one command

```bash
python3 -m unittest discover -s tests -v
```

35 tests, ~1.5s, no test framework to install. They cover the named edge
cases below, a words↔digits round-trip property over ~2,000 values
(including scale boundaries), and seeded mutation fuzzing: 25,000 mutated
and garbage inputs asserting the invariants — never raises, always a
verdict, an accepted amount is always a positive `int` within the cap
with a known currency.

## The grammar

```
pay AMOUNT CURRENCY to PAYEE [ref REFERENCE]
```

- **AMOUNT** — digits (`1,234.56`), English words (`one thousand two
  hundred thirty-four`), or both cross-checked (`five hundred (500.00)`,
  either order). A currency symbol may prefix digits (`₦500.00`).
- **CURRENCY** — one of NGN, USD, EUR, GBP, GHS, KES, ZAR, CHF (2 decimal
  places), JPY, KRW (0), KWD, BHD (3). Symbol-only is accepted when the
  symbol names one currency (₦, €, £) and refused when it does not ($, ¥).
- **PAYEE** — 1–64 chars, letters/digits/spaces/`. ' -`, must contain a letter.
- **REFERENCE** — 3–32 chars of letters, digits, `-`, `_`.

JSON mode is for agent tool calls: `{"payee", "currency", "amount"}` where
`amount` is a decimal **string**, or `"amount_minor"` as an integer, plus
optional `"ref"`. Exactly one amount field; no unknown fields.

Batch mode reads one instruction per line (`#` comments allowed), refuses
a repeated `ref` (how double payments hide), and can write hash-chained
receipts — every outcome, accepted or refused, chained by SHA-256 so
editing or deleting history breaks `verify` at the edited line.

## Edge cases handled (each has a test)

- Words vs digits disagreeing, in either order, by any amount
- Ambiguous grouping: `1,00`, `12,34,567`, `1.000` USD
- Precision the currency lacks: `100.5 JPY`, `2.675 USD`, `1.2345 KWD`
  (refused, never rounded); correct 0- and 3-place currencies accepted
- Ambiguous symbols `$`/`¥`; symbol contradicting the code (`€10 USD`)
- Signed, exponent, leading-zero, zero, and over-cap amounts
- Malformed word amounts: `hundred hundred`, `one million thousand`,
  repeated/out-of-order scales, stray `and`
- Hidden characters: zero-width and bidi-override tricks in payee/amount,
  control characters, non-ASCII digits (Arabic-Indic, fullwidth)
- Huge input: 4,096-char instruction cap, 1 MiB / 10,000-line batch cap,
  refused fast rather than processed
- Hostile JSON: duplicate keys, float/number amounts, `NaN`/`Infinity`,
  unknown fields, both amount fields, nesting bombs, bool-as-int
- Duplicate `ref` in a batch; tampered or deleted receipt in the chain
- Empty, garbage, non-text, and keyword-ambiguous instructions
  (`pay 10 NGN to Ada to Grace` — Kobo will not guess where the payee starts;
  uppercase `TO`/`REF` in a payee is refused, not swallowed into the name)
- Word-grammar holes a red-team pass found and closed: doubled `and`,
  `five hundred and thousand` (once read as 500,000), trailing/doubled
  hyphens, cross-check chains `5 (5) (5)`, homoglyph payees (Cyrillic/Greek
  lookalikes inside a Latin name), NBSP and other non-ASCII whitespace,
  pretty-printed JSON (accepted; a newline inside a text instruction is not)

## Deliberately not handled (refused, by design)

- Amounts in words with a fractional part ("five point five") — state
  minor units in digits, or cross-check whole words against exact digits
- Currencies outside the 12-code table, and crypto tickers
- Payees containing `to`/`ref` as standalone words, or characters outside
  the documented set (no `/`, `;`, emoji)
- Dates, recurrence, fees, FX conversion — Kobo reads one instruction;
  it does not move money, and there is no network, account, or wallet
- Non-English amount words

## Decisions

- **Refusal is data, not an exception.** Every outcome is a dict with a
  stable `code` (`AMOUNT_MISMATCH`, `EXCESS_PRECISION`, …) a caller can
  branch on, and a human reason. Deterministic code owns the decision;
  there is no model in the loop to talk out of it.
- **Integers only.** Minor units end to end; the exponent table is the
  single source of truth for what precision a currency allows.
- **Ambiguity is refused, not resolved.** Where two readings exist, the
  instruction is wrong, not the parser. This trades convenience for the
  one property payments cannot lose.
- **Standard library only, one module.** `kobo.py` is the whole program;
  tests and the adversary eval are separate and labelled as such.
- **Receipts chain refusals too.** An audit trail that only records
  successes can hide the altered instruction that was turned away.

## What is real and what is not

| Layer | Real? |
|---|---|
| Parser, CLI, batch, receipt chain, tests, adversary eval | Real, runnable from this repo |
| Money movement | None — Kobo validates instructions; it pays nobody |
| Baseline in the eval | A defined naive parser in `evals/adversary.py`, not a named product |
| Corpus labels | Hand-labelled from the grammar above; the eval prints every disagreement |
| Demo page | Recorded terminal output, labelled as such |

One known weakness, quantified: word amounts cover whole major units
only, so `pay five NGN and fifty kobo` is refused rather than parsed —
the cross-check form `five (5.50)` is refused too, since the words imply
exactly 5.00. That is the safe direction, but it is a real expressiveness
limit a production version would lift with a subunit clause.

## AI disclosure

Built during the 72-hour window (18–21 Dec 2026) by George Agbe with an
AI assistant (Muse) used for implementation, test writing, and this
README, under George's direction. The concept, grammar, and refusal
taxonomy were decided before coding; every claim above is backed by a
test or a runnable command in this repo.
