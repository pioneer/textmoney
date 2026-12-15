"""Issue #104, experiment 2: seeded random journals, official Beancount against Ledgermill.

Each journal mixes what TextMoney and ordinary Beancount users write: plain and inferred
postings, several currencies, ``@``/``@@`` conversions, lots under FIFO, LIFO, HIFO and STRICT,
sales with and without enough units, balance assertions (mostly right, some wrong), pads,
same-date entries, metadata, tags and links. Ledgermill's own random-journal harness is
TypeScript and not part of the published crate, so this generator stands in for it.

Usage: ``python experiments/ledgermill/tools/random_journals.py --count 300 --seed 104``.
Journals on which the engines disagree are kept in ``build/ledgermill/random`` for replay.
"""

import argparse
import random
import sys
import tempfile
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
KEEP = ROOT / "build/ledgermill/random"
CURRENCIES = ("EUR", "USD", "UAH")
BOOKINGS = ("FIFO", "LIFO", "HIFO", "STRICT")


def amount(rng: random.Random, places: int | None = None) -> Decimal:
    places = rng.choice((0, 1, 2, 2, 2, 3)) if places is None else places
    return Decimal(rng.randint(1, 50_000)).scaleb(-places)


def journal(rng: random.Random) -> str:
    lines = ['option "operating_currency" "EUR"']
    cash = {currency: f"Assets:Cash:{currency}" for currency in CURRENCIES}
    brokers = {booking: f"Assets:Broker:{booking.title()}" for booking in BOOKINGS}
    lines += [f"2025-01-01 open {account} {currency}" for currency, account in cash.items()]
    lines += [f'2025-01-01 open {account} SYNA "{booking}"' for booking, account in brokers.items()]
    lines += [
        "2025-01-01 open Expenses:Food",
        "2025-01-01 open Expenses:Fees",
        "2025-01-01 open Income:Salary",
        "2025-01-01 open Income:Gains",
        "2025-01-01 open Equity:Opening-Balances",
        "2025-01-01 commodity SYNA",
    ]
    totals: dict[str, Decimal] = defaultdict(Decimal)
    lots: dict[str, list[tuple[str, Decimal]]] = defaultdict(list)
    day = 1
    for index in range(rng.randint(5, 40)):
        day += rng.choice((0, 0, 1, 2))
        date = f"2026-{1 + (day // 28) % 12:02d}-{1 + day % 28:02d}"
        header = f'{date} * "Payee {index}" "Entry {index}"'
        if rng.random() < 0.2:
            header += f" #tag{rng.randint(1, 3)}"
        if rng.random() < 0.15:
            header += f" ^link-{rng.randint(1, 3)}"
        body = []
        if rng.random() < 0.3:
            body.append(f'  time: "{rng.randint(0, 23):02d}:{rng.randint(0, 59):02d}"')
        kind = rng.random()
        currency = rng.choice(CURRENCIES)
        account = cash[currency]
        if kind < 0.35:
            value = amount(rng)
            body.append(f"  Expenses:Food {value} {currency}")
            if rng.random() < 0.5:
                body.append(f"  {account}")
            else:
                body.append(f"  {account} -{value} {currency}")
            totals[account] -= value
        elif kind < 0.55:
            value = amount(rng)
            body += [f"  {account} {value} {currency}", f"  Income:Salary -{value} {currency}"]
            totals[account] += value
        elif kind < 0.7:
            target = rng.choice([c for c in CURRENCIES if c != currency])
            units, rate = amount(rng, 2), amount(rng, rng.choice((2, 4)))
            if rng.random() < 0.5:
                price, weight = f"@ {rate} {target}", units * rate
            else:
                weight = amount(rng, 2)
                price = f"@@ {weight} {target}"
            body += [f"  {account} -{units} {currency} {price}", f"  {cash[target]}"]
            totals[account] -= units
            totals[cash[target]] += weight
        elif kind < 0.85 or not any(lots.values()):
            booking = rng.choice(BOOKINGS)
            units, cost = Decimal(rng.randint(1, 20)), amount(rng, 2)
            label = f', "lot{index}"' if booking == "STRICT" else ""
            body += [
                f"  {brokers[booking]} {units} SYNA {{{cost} EUR{label}}}",
                "  Assets:Cash:EUR",
            ]
            lots[booking].append((f"lot{index}", units))
            totals["Assets:Cash:EUR"] -= units * cost
        else:
            booking = rng.choice([name for name, held in lots.items() if held])
            label, available = rng.choice(lots[booking])
            held = sum((units for _, units in lots[booking]), Decimal(0))
            # One sale in ten asks for more than is held: an error both engines must report.
            limit = available if booking == "STRICT" else held
            units = limit + 1 if rng.random() < 0.1 else Decimal(rng.randint(1, int(limit)))
            spec = f'{{"{label}"}}' if booking == "STRICT" else "{}"
            sale = amount(rng, 2)
            body += [
                f"  {brokers[booking]} -{units} SYNA {spec} @ {sale} EUR",
                f"  Assets:Cash:EUR {units * sale} EUR",
                "  Income:Gains",
            ]
            if units <= limit:
                if booking == "STRICT":
                    lots[booking] = [
                        (name, held - units if name == label else held)
                        for name, held in lots[booking]
                        if name != label or held > units
                    ]
                else:
                    remaining = held - units
                    lots[booking] = [("rest", remaining)] if remaining else []
                totals["Assets:Cash:EUR"] += units * sale
        lines += ["", header, *body]
        if rng.random() < 0.12:
            target = rng.choice(list(cash.values()))
            right = totals[target] if rng.random() < 0.85 else totals[target] + Decimal("0.01")
            # A balance checks the start of its day, so it is dated the day after.
            after = f"2026-{1 + ((day + 1) // 28) % 12:02d}-{1 + (day + 1) % 28:02d}"
            lines += ["", f"{after} balance {target} {right} {target.rsplit(':', 1)[1]}"]
        if rng.random() < 0.05:
            lines += ["", f"{date} price SYNA {amount(rng, 2)} EUR"]
    return "\n".join(lines) + "\n"


def compare(path: Path, binding: object) -> str:
    from experiments.ledgermill.tools.probe_matrix import classify, ledgermill, official

    return classify(official(path), ledgermill(binding, path))


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--count", type=int, default=300)
    parser.add_argument("--seed", type=int, default=104)
    args = parser.parse_args()
    sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
    from experiments.ledgermill.tools.binding import import_binding

    binding = import_binding()
    if binding is None:
        print("SKIPPED: run `uv run inv ledgermill-build` first")
        return 0
    rng = random.Random(args.seed)
    outcomes: Counter[str] = Counter()
    with tempfile.TemporaryDirectory(prefix="random-journals-") as directory:
        for number in range(args.count):
            path = Path(directory) / f"random-{args.seed}-{number}.beancount"
            path.write_text(journal(rng), encoding="utf-8")
            outcome = compare(path, binding)
            outcomes[outcome.split(" (")[0]] += 1
            if outcome != "same":
                KEEP.mkdir(parents=True, exist_ok=True)
                (KEEP / path.name).write_bytes(path.read_bytes())
                print(f"{path.name}: {outcome}")
    print(", ".join(f"{name} {count}" for name, count in outcomes.most_common()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
