"""Inspect and optionally execute the exact APK parser payload on host CPython."""

import io
import json
import os
import subprocess
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from tools.engine_build import PYTHON_VERSION

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = {"autobean_refactor", "beancount_parser", "lark", "babel"}
MVP_SMOKE = """
import asyncio
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import reset_tzpath
from app.infrastructure.desktop_storage import DesktopFolder
from app.journal import FILENAME, Journal
from app.domain.ledger import LedgerError
from app.timekeeping import picker_timestamp, wall_timestamp

assert FILENAME == "textmoney.beancount"
reset_tzpath(())  # Force the bundled tzdata fallback, not the host's timezone database.
assert picker_timestamp(date(2026, 1, 15), "12:00", "Europe/Kyiv").endswith("+02:00")
assert picker_timestamp(date(2026, 7, 15), "12:00", "Europe/Kyiv").endswith("+03:00")
assert wall_timestamp(date(2026, 7, 15), "12:00", "Europe/Kyiv") == "2026-07-15T12:00:00"
for invalid_clock in ("24:00", "24:00:00", "24:00:00.000000"):
    try:
        wall_timestamp(date(2026, 1, 15), invalid_clock, "UTC")
    except LedgerError as error:
        assert str(error) == "crud_time_invalid"
    else:
        raise AssertionError(f"Invalid time accepted: {invalid_clock}")
print("Timezone APK Python payload: named zones and DST PASS")

async def smoke():
    directory = Path("mvp-smoke")
    directory.mkdir()
    journal = Journal(DesktopFolder(str(directory.resolve()), FILENAME))
    await journal.load()
    await journal.create_account("Cash", "Synthetic", "UAH", "100")
    await journal.create_category("Food:Groceries", "Synthetic groceries")
    backup = await journal.add_expense(
        "Assets:Cash", "Expenses:Food:Groceries", "12.34", "Synthetic", date.today().isoformat()
    )
    assert backup and (directory / backup).is_file()
    await journal.load()
    assert journal.ledger.balances()["Assets:Cash"]["UAH"] == Decimal("87.66")
    print("MVP APK Python payload: account/category/expense/backup/reload PASS")
    expense = next(t for t in journal.ledger.transactions if t.kind == "expense")
    await journal.edit_expense(
        expense.id, "Assets:Cash", "Expenses:Food:Groceries", "7", "",
        date.today().isoformat(), expense.timestamp, "Synthetic\\nsecond line", journal.source,
    )
    await journal.load()
    assert any(t.kind == "expense" and not t.payee and t.narration == "Synthetic\\nsecond line"
               for t in journal.ledger.transactions)
    await journal.create_account("Eur", "Euro wallet", "EUR")
    assert journal.ledger.operating_currencies == ("UAH", "EUR")
    print("Simplified expense APK payload: blank payee/multiline/display currency auto-add PASS")
    await journal.edit_account("Assets:Cash", "Renamed", "120", False, journal.source)
    await journal.edit_category("Expenses:Food:Groceries", "Renamed", False, journal.source)
    await journal.set_operating_currencies("UAH USD EUR", journal.source)
    expense = next(t for t in journal.ledger.transactions if t.kind == "expense")
    await journal.delete_expense(expense.id, journal.source)
    await journal.create_account("Unused", "Unused", "USD")
    await journal.delete_account("Assets:Unused", journal.source)
    await journal.create_category("Unused", "Unused")
    await journal.delete_category("Expenses:Unused", journal.source)
    await journal.load()
    assert journal.ledger.balances()["Assets:Cash"]["UAH"] == Decimal("120")
    assert journal.ledger.transactions[0].kind == "opening"
    assert not any(line.lstrip().startswith("id:") for line in journal.source.splitlines())
    assert "timestamp:" not in journal.source
    assert 'name: "Renamed"' in journal.source and "time:" in journal.source
    assert journal.ledger.operating_currencies == ("UAH", "USD", "EUR")
    print("CRUD APK Python payload: edits/deletion/lifecycle/operating currencies PASS")
    await journal.edit_account("Assets:Cash", "Renamed", "120", True, journal.source)
    await journal.edit_category("Expenses:Food:Groceries", "Renamed", True, journal.source)
    await journal.create_category("Salary", "Salary", root="Income")
    for kind, category, amount in (
        ("income", "Income:Salary", "10"),
        ("reimbursement", "Expenses:Food:Groceries", "2"),
        ("adjustment", "Equity:Balance-Adjustments", "3"),
    ):
        await journal.add_incoming(
            "Assets:Cash", category, amount, "", date.today().isoformat(), kind
        )
    assert journal.ledger.balances()["Assets:Cash"]["UAH"] == Decimal("135")
    totals = journal.ledger.period_totals(date(1970, 1, 1), date.today())
    assert totals == {"income": {"UAH": Decimal("10")}, "expenses": {"UAH": Decimal("-2")}}
    receipt = journal.ledger.transactions[-1]
    await journal.edit_transaction(
        receipt.id, "Assets:Cash", "Equity:Balance-Adjustments", "4", "",
        receipt.date.isoformat(), receipt.timestamp, "Adjusted", journal.source
    )
    receipt = next(t for t in journal.ledger.transactions if t.narration == "Adjusted")
    await journal.delete_transaction(receipt.id, journal.source)
    assert journal.ledger.balances()["Assets:Cash"]["UAH"] == Decimal("132")
    print("Incoming APK Python payload: income/reimbursement/equity/totals/edit/delete PASS")
    await journal.create_account("Loan", "Loan", "UAH", "100", root="Liabilities")
    await journal.save_transfer(
        "Assets:Cash", "Liabilities:Loan", "20", "2", "Expenses:Bank-Fees",
        "added", date.today().isoformat(), datetime.now().astimezone().isoformat(),
        "Repayment", "", journal.source
    )
    transfer = journal.ledger.transactions[-1]
    assert len(transfer.postings) == 3
    assert journal.ledger.balances()["Liabilities:Loan"]["UAH"] == Decimal("-80")
    assert journal.ledger.balances()["Assets:Cash"]["UAH"] == Decimal("110")
    await journal.save_transfer(
        "Assets:Cash", "Liabilities:Loan", "200", "5", "Expenses:Bank-Fees",
        "deducted", transfer.date.isoformat(), transfer.timestamp, "Edited", "",
        journal.source, identifier=transfer.id
    )
    assert journal.ledger.balances()["Assets:Cash"]["UAH"] == Decimal("-68")
    assert journal.ledger.balance_warnings() == {"Assets:Cash"}
    await journal.load()
    transfer = next(t for t in journal.ledger.transactions if t.narration == "Edited")
    await journal.delete_transaction(transfer.id, journal.source)
    assert journal.ledger.balances()["Assets:Cash"]["UAH"] == Decimal("132")
    print("Transfer APK Python payload: fees/liabilities/overdraft/edit/delete PASS")
    await journal.save_transfer(
        "Assets:Eur", "Assets:Cash", "105", "5", "Expenses:Bank-Fees",
        "added", date.today().isoformat(), datetime.now().astimezone().isoformat(),
        "Exchange", "", journal.source, destination_amount="4200", fee_currency="EUR"
    )
    exchange = journal.ledger.transactions[-1]
    details = journal.transfer_details(exchange)
    assert details.converted == Decimal("100") and details.rate == Decimal("42")
    await journal.load()
    await journal.save_transfer(
        "Assets:Eur", "Assets:Cash", "100", "5", "Expenses:Bank-Fees",
        "added", exchange.date.isoformat(), exchange.timestamp, "Edited exchange", "",
        journal.source, identifier=exchange.id, destination_amount="4195", fee_currency="UAH"
    )
    assert journal.ledger.balances()["Assets:Eur"]["EUR"] == Decimal("-100")
    assert journal.ledger.balances()["Assets:Cash"]["UAH"] == Decimal("4327")
    exchange = next(t for t in journal.ledger.transactions if t.narration == "Edited exchange")
    await journal.delete_transaction(exchange.id, journal.source)
    assert journal.ledger.balances()["Assets:Cash"]["UAH"] == Decimal("132")
    print("Exchange APK Python payload: total prices/both fee currencies/edit/delete PASS")
    await journal.add_expense(
        "Assets:Cash", "Expenses:Food:Groceries", "1", "",
        date.today().isoformat(), description="Linked expense"
    )
    expense = next(t for t in journal.ledger.transactions if t.narration == "Linked expense")
    await journal.add_incoming(
        "Assets:Cash", "Expenses:Food:Groceries", "1", "",
        date.today().isoformat(), "reimbursement", related_expense=expense.id,
        expected_source=journal.source
    )
    expense = next(t for t in journal.ledger.transactions if t.narration == "Linked expense")
    refund = journal.ledger.transactions[-1]
    assert refund.related_expense == expense.id
    assert refund.links == expense.links and refund.links[0].startswith("textmoney-")
    assert journal.source.count("^textmoney-") == 2
    assert "textmoney-expense-id:" not in journal.source
    assert not any(line.lstrip().startswith("id:") for line in journal.source.splitlines())
    print("Native APK journal payload: name/time/source positions/reimbursement links PASS")

asyncio.run(smoke())
"""


def host_python() -> Path:
    """The interpreter ``flet build`` downloads to compile the Android payload."""
    return (
        ROOT
        / f"build/flutter/build/build_python_{PYTHON_VERSION}/python/bin"
        / ("python.exe" if os.name == "nt" else "python3")
    )


def main() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = project["project"]["version"]
    build = project["tool"]["flet"]["build_number"]
    with ZipFile(ROOT / f"build/apk/textmoney-{version}.apk") as apk:
        app_bytes = apk.read("assets/app.zip")
        site_bytes = apk.read("assets/sitepackages.zip")
        extract_bytes = apk.read("assets/extract.zip")
    with (
        ZipFile(io.BytesIO(app_bytes)) as app,
        ZipFile(io.BytesIO(site_bytes)) as site,
        ZipFile(io.BytesIO(extract_bytes)) as extracted,
    ):
        assert len([n for n in app.namelist() if n.endswith(".beancount")]) == 6
        assert "app/beancount_diagnostics.pyc" in app.namelist()
        assert not any("beancount_poc" in name for name in app.namelist())
        assert json.loads(app.read("app/.release.json")) == {
            "version": version,
            "build_number": build,
        }
        for module in (
            "domain/ledger",
            "infrastructure/beancount_journal",
            "infrastructure/preferences",
            "journal",
            "ui/finance",
            "ui/datetime_fields",
            "timekeeping",
        ):
            assert f"app/{module}.pyc" in app.namelist()
        assert "autobean_refactor/beancount.lark" in extracted.namelist()
        assert "beancount_parser/grammar/beancount.lark" in extracted.namelist()
        assert "babel/global.dat" in extracted.namelist()
        assert "babel/locale-data/en.dat" in extracted.namelist()
        for language in sorted(path.name for path in (ROOT / "src/app/locale").iterdir()):
            assert f"app/locale/{language}/LC_MESSAGES/textmoney.mo" in app.namelist()
        for package in PACKAGES:
            assert any(n.startswith(f"{package}/") for n in extracted.namelist())
            assert not any(n.startswith(f"{package}/") for n in site.namelist())
        assert not any(n.startswith("beancount/") for n in site.namelist())
        assert not any(n.startswith("fava/") for n in site.namelist())
        assert "tzdata/zoneinfo/Europe/Kyiv" in site.namelist()
        assert "textmoney_engine/__init__.pyc" in site.namelist()
        print(
            "APK: 6 fixtures; parser bytecode; extracted grammar/Babel data; TextMoney catalogs; "
            "the accounting engine; no official Beancount."
        )

        # Flet already provides host CPython to compile the Android payload.
        python = host_python()
        if not python.is_file():
            raise FileNotFoundError(
                f"Flet host CPython {PYTHON_VERSION} not found; payload execution unverified."
            )
        with TemporaryDirectory(prefix="textmoney-beancount-apk-") as temporary:
            directory = Path(temporary)
            (directory / "app.zip").write_bytes(app_bytes)
            # The engine's Android library cannot load on the host, so the host run has no
            # engine package and diagnostics report that it is not included.
            with ZipFile(directory / "sitepackages.zip", "w") as payload:
                for name in site.namelist():
                    if not name.startswith("textmoney_engine/"):
                        payload.writestr(name, site.read(name))
            # Mirror the runtime's extraction, without loading host dependencies.
            for name in extracted.namelist():
                if name.split("/", 1)[0] in PACKAGES and not name.endswith("/"):
                    target = directory / "extracted" / name
                    if not target.resolve().is_relative_to(directory.resolve()):
                        raise ValueError("Unsafe APK archive path.")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(extracted.read(name))
            paths = [directory / "extracted", directory / "app.zip", directory / "sitepackages.zip"]
            subprocess.run(
                [str(python), "-s", "-m", "app.beancount_diagnostics"],
                env=os.environ | {"PYTHONPATH": os.pathsep.join(map(str, paths))},
                cwd=temporary,
                check=True,
            )
            subprocess.run(
                [
                    str(python),
                    "-s",
                    "-c",
                    "from app.version import release_identity\n"
                    f"assert release_identity() == {(version, build)!r}\n" + MVP_SMOKE,
                ],
                env=os.environ | {"PYTHONPATH": os.pathsep.join(map(str, paths))},
                cwd=temporary,
                check=True,
            )
        print("Host CPython payload smoke test passed. This is NOT an Android runtime test.")


if __name__ == "__main__":
    main()
