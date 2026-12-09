"""Write a deterministic synthetic journal and preferences for performance measurements.

Every name and amount is invented. The tool writes only into the directory it is given
and never reads the user's configuration.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import random
import re
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path


@dataclass(frozen=True)
class Profile:
    days: int
    per_day: tuple[int, int]
    extra_categories: int


PROFILES = {
    # Small enough for tests.
    "tiny": Profile(days=30, per_day=(1, 3), extra_categories=0),
    # About two years of a household's everyday activity.
    "realistic": Profile(days=730, per_day=(2, 8), extra_categories=0),
    # Ten years with heavier daily use and a deeper category tree.
    "large": Profile(days=3650, per_day=(6, 14), extra_categories=60),
}

ACCOUNTS = (
    ("Assets:Cash", "EUR", "Cash"),
    ("Assets:Card", "EUR", "Everyday card"),
    ("Assets:Savings", "EUR", "Savings"),
    ("Assets:Joint", "EUR", "Joint account"),
    ("Assets:Travel", "UAH", "Travel fund"),
    ("Assets:Wallet-UAH", "UAH", "Wallet UAH"),
    ("Assets:Broker", "USD", "Broker cash"),
    ("Liabilities:CreditCard", "EUR", "Credit card"),
    ("Liabilities:StoreCard", "UAH", "Store card"),
)

CATEGORIES = (
    "Groceries",
    "Groceries:Market",
    "Groceries:Supermarket",
    "Cafes",
    "Cafes:Coffee",
    "Cafes:Lunch",
    "Home",
    "Home:Rent",
    "Home:Utilities",
    "Home:Repairs",
    "Transport",
    "Transport:Pass",
    "Transport:Taxi",
    "Transport:Fuel",
    "Subscriptions",
    "Health",
    "Health:Pharmacy",
    "Health:Dentist",
    "Clothes",
    "Gifts",
    "Education",
    "Entertainment",
    "Entertainment:Cinema",
    "Entertainment:Games",
    "Travel",
    "Travel:Hotels",
    "Travel:Tickets",
    "Fees",
)

INCOME = ("Salary", "Bonus", "Interest", "Gifts")

NARRATIONS = (
    "Weekly groceries",
    "Morning coffee",
    "Lunch",
    "Taxi ride",
    "Pharmacy",
    "Monthly pass",
    "Cinema tickets",
    "Utility bill",
    "Hardware store",
    "Bookshop",
    "Gift for a friend",
    "Hotel night",
    "Fuel",
)


def build(profile: str, end: date, seed: int = 65) -> tuple[str, dict[str, int]]:
    """Return the journal source and its statistics."""
    settings = PROFILES[profile]
    rng = random.Random(seed)
    start = end - timedelta(days=settings.days)
    opened = start.isoformat()
    categories: list[str] = list(CATEGORIES)
    for index in range(settings.extra_categories):
        parent = CATEGORIES[index % len(CATEGORIES)].split(":")[0]
        categories.append(f"{parent}:Extra{index:02d}")
    lines = ['option "operating_currency" "EUR"', 'option "operating_currency" "UAH"', ""]
    for account, currency, name in ACCOUNTS:
        lines += [f"{opened} open {account} {currency}", f'  name: "{name}"']
    lines.append(f"{opened} open Equity:Opening-Balances")
    for category in categories:
        label = category.split(":")[-1].replace("Extra", "Extra ")
        lines += [f"{opened} open Expenses:{category}", f'  name: "{label}"']
    for category in INCOME:
        lines += [f"{opened} open Income:{category}", f'  name: "{category}"']
    lines.append("")
    budget_month = max(start, (end.replace(day=1) - timedelta(days=400))).replace(day=1)
    for category in categories[:: max(1, len(categories) // 15)]:
        lines.append(
            f'{budget_month.isoformat()} custom "budget" Expenses:{category} "monthly" '
            f"{rng.randint(5, 60) * 10}.00 EUR"
        )
    lines += [
        "",
        f'{opened} * "Opening balances"',
        "  Assets:Cash 1500.00 EUR",
        "  Assets:Card 8000.00 EUR",
        "  Assets:Savings 12000.00 EUR",
        "  Assets:Joint 3000.00 EUR",
        "  Equity:Opening-Balances -24500.00 EUR",
        f'{opened} * "Opening balances UAH"',
        "  Assets:Travel 40000.00 UAH",
        "  Assets:Wallet-UAH 5000.00 UAH",
        "  Equity:Opening-Balances -45000.00 UAH",
        f'{opened} * "Opening balance USD"',
        "  Assets:Broker 2000.00 USD",
        "  Equity:Opening-Balances -2000.00 USD",
        "",
    ]
    eur = [account for account, currency, _ in ACCOUNTS if currency == "EUR"]
    uah = [account for account, currency, _ in ACCOUNTS if currency == "UAH"]
    transactions = 3
    day = start + timedelta(days=1)
    while day <= end:
        if day.day == 1:
            lines += [
                f'{day.isoformat()} * "Employer" "Salary"',
                '  time: "08:00:00"',
                "  Assets:Card 3200.00 EUR",
                "  Income:Salary -3200.00 EUR",
            ]
            transactions += 1
        for slot in range(rng.randint(*settings.per_day)):
            minute = 7 * 60 + slot * 37 % (15 * 60)
            time = f'  time: "{minute // 60:02d}:{minute % 60:02d}:00"'
            if rng.random() < 0.06:
                amount = f"{rng.randint(20, 400)}.00"
                source, target = rng.sample(eur, 2)
                lines += [
                    f'{day.isoformat()} * "Transfer"',
                    time,
                    f"  {target} {amount} EUR",
                    f"  {source} -{amount} EUR",
                ]
            else:
                category = rng.choice(categories)
                uses_uah = rng.random() < 0.2
                account = rng.choice(uah if uses_uah else eur)
                currency = "UAH" if uses_uah else "EUR"
                cents = rng.randint(150, 90000 if uses_uah else 9000)
                amount = f"{cents // 100}.{cents % 100:02d}"
                lines += [
                    f'{day.isoformat()} * "{rng.choice(NARRATIONS)}"',
                    time,
                    f"  Expenses:{category} {amount} {currency}",
                    f"  {account} -{amount} {currency}",
                ]
            transactions += 1
        day += timedelta(days=1)
    lines.append("")
    source = "\n".join(lines)
    statistics = {
        "transactions": transactions,
        "accounts": len(ACCOUNTS),
        "categories": len(categories) + len(INCOME),
        "bytes": len(source.encode()),
    }
    return source, statistics


def _picture(rng: random.Random) -> bytes:
    from PIL import Image

    image = Image.new("RGB", (96, 96))
    pixels = image.load()
    assert pixels is not None
    base = [rng.randint(0, 255) for _ in range(3)]
    for x in range(96):
        for y in range(96):
            pixels[x, y] = tuple(
                max(0, min(255, channel + (x + y) // 2 + rng.randint(-12, 12))) for channel in base
            )
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


async def assign_icons(folder: Path, source: str, kind: str) -> int:
    """Give every account and category an icon through the app's own icon store."""
    from app.icons import IconAsset, IconStore
    from app.infrastructure.desktop_storage import DesktopFolder
    from app.infrastructure.icon_files import DesktopIconFiles
    from app.infrastructure.icon_sources import bundled_icons
    from app.journal import FILENAME

    store = IconStore(DesktopIconFiles(DesktopFolder(str(folder), FILENAME)))
    await store.load()
    catalogue = bundled_icons()
    rng = random.Random(7)
    pattern = r"open ((?:Assets|Liabilities|Expenses|Income)(?::[A-Za-z0-9-]+)+)"
    total = 0
    for index, identifier in enumerate(re.findall(pattern, source)):
        if kind == "catalogue":
            asset = catalogue[index % len(catalogue)]
        else:
            asset = IconAsset("Synthetic picture", _picture(rng), False, "picture", "", "", "", "")
        total += len(asset.data)
        await store.assign(identifier, asset, store.heads.get(identifier, ()))
    return total


def write(
    target: Path,
    profile: str,
    *,
    end: date,
    icons: str = "none",
    theme: str = "light",
    motion: str = "system",
) -> dict[str, int]:
    """Create the journal and preferences under an empty or missing target directory."""
    from app.journal import FILENAME
    from app.ui.finance import FOLDER_KEY, LANGUAGE_KEY, MOTION_KEY, THEME_KEY, TIMEZONE_KEY

    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise ValueError(f"{target} must be an empty or missing directory.")
    folder = target / "journal"
    folder.mkdir(parents=True)
    source, statistics = build(profile, end)
    (folder / FILENAME).write_text(source, encoding="utf-8")
    preferences = target / "config/textmoney/preferences.json"
    preferences.parent.mkdir(parents=True)
    preferences.write_text(
        json.dumps(
            {
                FOLDER_KEY: str(folder.resolve()),
                LANGUAGE_KEY: "en",
                THEME_KEY: theme,
                MOTION_KEY: motion,
                TIMEZONE_KEY: "UTC",
            }
        ),
        encoding="utf-8",
    )
    if icons != "none":
        statistics["icon_bytes"] = asyncio.run(assign_icons(folder, source, icons))
    return statistics


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=sorted(PROFILES), default="realistic")
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--end", type=date.fromisoformat, default=date.today())
    parser.add_argument("--icons", choices=["none", "catalogue", "raster"], default="none")
    parser.add_argument("--theme", choices=["system", "light", "dark"], default="light")
    parser.add_argument("--motion", choices=["system", "reduced", "full"], default="system")
    args = parser.parse_args(argv)
    try:
        statistics = write(
            args.target,
            args.profile,
            end=args.end,
            icons=args.icons,
            theme=args.theme,
            motion=args.motion,
        )
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(statistics))
    print(f"XDG_CONFIG_HOME={(args.target / 'config').resolve()}")


if __name__ == "__main__":
    main()
