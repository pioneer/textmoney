"""Read-only summary of the published shared defaults, by display name."""

from collections import Counter
from collections.abc import Callable, Mapping
from datetime import date

import flet as ft

from app.domain.ledger import BANK_FEES, Ledger
from app.infrastructure.preferences import FeePreferences, fee_category_in_branches
from app.shared_defaults import DefaultValue, SharedDefaults
from app.ui.entity_labels import account_label, choice_suffixes, entity_display_name, ledger_names

FOREGROUND = ft.Colors.ON_SECONDARY_CONTAINER


def summary_panel(width: float) -> ft.Container:
    """A tinted, borderless surface: it marks current values and is not a control."""
    return ft.Container(
        width=width,
        padding=12,
        border_radius=12,
        bgcolor=ft.Colors.SECONDARY_CONTAINER,
    )


def summary_content(
    store: SharedDefaults,
    ledger: Ledger,
    tr: Callable[..., str],
    *,
    show_codes: bool,
    icon: Callable[[str], ft.Control | None],
    today: date,
) -> ft.Column:
    """The published account, fee category and fee branches, or every conflicting choice."""
    accounts = {account.id: account for account in ledger.accounts}
    categories = {category.id: category for category in ledger.categories}
    published: dict[str, tuple[DefaultValue, ...]] = {
        group: store.conflicts.get(group, (store.values.get(group),))
        for group in ("account", "commission")
        if group in store.heads
    }
    chosen_accounts = [v for v in published.get("account", ()) if isinstance(v, str)]
    fees = [v for v in published.get("commission", ()) if isinstance(v, FeePreferences)]

    account_labels = {
        account.id: account_label(
            entity_display_name(account.id, account.name), ledger.account_currencies(account.id)
        )
        for account in ledger.accounts
    }
    for identifier in chosen_accounts:
        account_labels.setdefault(identifier, entity_display_name(identifier, ""))

    def category_label(identifier: str) -> str:
        if identifier == "Expenses":
            return tr("fee_categories_all")
        if category := categories.get(identifier):
            return entity_display_name(identifier, category.name)
        if identifier == BANK_FEES:
            return tr("transfer_bank_fees")
        return entity_display_name(identifier, "")

    category_labels = {
        identifier: category_label(identifier)
        for identifier in (
            *(item for item in categories if item.startswith("Expenses:")),
            *(
                item
                for fee in fees
                for item in (*([fee.default] if fee.default else []), *fee.branches)
            ),
        )
    }

    def suffixes(labels: Mapping[str, str], names: Mapping[str, str]) -> dict[str, str]:
        # The summary is flat, so equal names collide wherever they are in the hierarchy.
        counts = Counter(labels.values())
        return choice_suffixes(
            labels,
            labels,
            names,
            tr,
            show_codes=show_codes,
            ambiguous=[identifier for identifier, label in labels.items() if counts[label] > 1],
        )

    names = ledger_names(ledger)
    account_suffixes = suffixes(account_labels, names)
    category_suffixes = suffixes(category_labels, {**names, **category_labels})

    def caption(text: str) -> ft.Text:
        return ft.Text(text, size=12, color=FOREGROUND)

    def line(text: str, *, identifier: str = "", suffix: str | None = None) -> ft.Control:
        value = ft.Text(
            text,
            size=16,
            weight=ft.FontWeight.W_600,
            color=FOREGROUND,
            selectable=True,
            spans=(
                [
                    ft.TextSpan(
                        f" ({suffix})",
                        style=ft.TextStyle(size=12, weight=ft.FontWeight.NORMAL),
                    )
                ]
                if suffix
                else None
            ),
        )
        image = icon(identifier) if identifier else None
        if image is None:
            return value
        value.expand = True
        return ft.Row([image, value], spacing=8)

    def entity(identifier: str, label: str, suffix: str | None, *, available: bool) -> ft.Control:
        if not available:
            label = tr("default_account_unavailable_choice", identifier=label)
        return line(label, identifier=identifier, suffix=suffix)

    def account_lines(value: DefaultValue) -> list[ft.Control]:
        if not isinstance(value, str):
            return [line(tr("default_account_none"))]
        account = accounts.get(value)
        return [
            entity(
                value,
                account_labels[value],
                account_suffixes.get(value),
                available=account is not None and account.usable(today),
            )
        ]

    def fee_lines(value: DefaultValue) -> list[ft.Control]:
        assert isinstance(value, FeePreferences)
        default = value.default
        controls = [
            line(tr("default_fee_none"))
            if default is None
            else entity(
                default,
                category_labels[default],
                category_suffixes.get(default),
                # The built-in fee category is declared when a fee first uses it.
                available=ledger.category_usable(default, today)
                or (default == BANK_FEES and default not in categories),
            ),
            caption(tr("shared_settings_fee_offered")),
        ]
        for branch in value.branches:
            available = branch == "Expenses" or (
                branch not in categories
                and BANK_FEES not in categories
                and fee_category_in_branches(BANK_FEES, (branch,))
            )
            available = available or any(
                fee_category_in_branches(item, (branch,)) and ledger.category_usable(item, today)
                for item in categories
            )
            controls.append(
                entity(
                    branch,
                    category_labels[branch],
                    category_suffixes.get(branch),
                    available=available,
                )
            )
        return controls

    def group(
        name: str, label: str, lines: Callable[[DefaultValue], list[ft.Control]]
    ) -> ft.Column:
        controls: list[ft.Control] = [caption(tr(label))]
        if name not in published:
            controls.append(line(tr("shared_settings_unpublished")))
        else:
            if name in store.conflicts:
                controls.append(caption(tr("shared_settings_conflict_choices")))
            for index, choice in enumerate(published[name]):
                if index:
                    controls.append(ft.Divider(height=9))
                controls.extend(lines(choice))
        return ft.Column(controls, spacing=2)

    return ft.Column(
        [
            ft.Text(tr("shared_settings_now"), weight=ft.FontWeight.W_600, color=FOREGROUND),
            group("account", "default_account", account_lines),
            group("commission", "transfer_default_fee", fee_lines),
        ],
        tight=True,
        spacing=12,
    )
