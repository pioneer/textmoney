import asyncio
import shutil
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest
from flet.controls.device_info import DeviceInfo

from app import localization
from app.domain.ledger import CURRENCY_REASON, Transaction
from app.infrastructure.preferences import DesktopPreferences
from app.localization import (
    LANGUAGES,
    LOCALE_DIR,
    MissingTranslationKey,
    catalog_keys,
    date_input,
    format_amount,
    format_date,
    format_date_compact,
    format_epoch_compact,
    format_signed_amount,
    locale_parts,
    localized_error,
    parse_date_input,
    system_language,
    translate,
    translate_plural,
)
from app.ui.finance import (
    COMPACT_MAX_WIDTH,
    MEDIUM_MAX_WIDTH,
    FinanceView,
    ScreenClass,
    screen_class,
)
from app.ui.locales import flet_locale, supported_flet_locales
from tools import locales as locale_tools

LOCALES_SOURCE = Path(__file__).resolve().parents[1] / "locales"


def test_all_locales_have_a_nonempty_translation_for_each_ui_key() -> None:
    keys = catalog_keys()
    assert set(keys) == set(LANGUAGES)
    assert len({keys[language] for language in LANGUAGES}) == 1
    for language in LANGUAGES:
        for key in keys[language]:
            text = translate(
                language,
                key,
                currency="UAH",
                currencies="UAH, USD",
                account="Cash",
                fields="Amount",
                format="YYYY-MM-DD",
                zone="Europe/Kyiv",
                identifier="synthetic-id",
                name="Synthetic item",
                place="Synthetic place",
                setting="Settings → Synthetic switch",
                code="synthetic-code",
                details="Synthetic expense",
                debited="105 USD",
                credited="4200 UAH",
                amount="100 UAH",
                difference="+5 UAH",
                principal="100 USD",
                gross="4200 UAH",
                total="105 USD",
                fee="5 UAH",
                totals="105 USD",
                number=1,
                rate="1 USD = 42 UAH",
                start="10 UAH",
                pad_line=3,
                balance_line=7,
                change="+5 UAH",
                now="10 UAH",
                after="15 UAH",
                count=3,
                size=1024,
                state="candidate",
                valid="valid",
                captures="amount=10",
                apps="Example Bank (1)",
                names="TextMoney Dev",
                category="Synthetic item",
                errors="amount is invalid",
                file="main.beancount",
                saved="main.beancount",
                unsaved="2026.beancount",
                outcome="suggested",
                model="Synthetic model",
                page=1,
                pages=2,
                field="Amount",
                before="5",
                backup="backups/synthetic",
                verified="verified",
                observed="2026-10-24 12:00:00",
                time="12:00",
                kind="Transactions",
                added=1,
                removed=0,
                changed=2,
                categories=2,
                transactions=3,
                inbox="Inbox",
                target="Household",
                current="Savings",
                check="Check",
                budgets=1,
                references=8,
                day="2026-10-29",
                date="2026-01-01",
                interval="Monthly",
                limit=50,
                n=1,
                shown=4,
                chosen=2,
                folder="Records",
                spending=3,
                income=1,
                accounts=2,
                reason="synthetic reason",
                line=3,
                first=1,
                last=2,
                month="Jan",
                year=2026,
                version="0.4.34",
                installed="0.4.33",
                when="today 12:00",
                label="Settings",
            )
            # A thousands separator is a space in some languages, but never empty.
            assert text if key == "number_group_mark" else text.strip(), (language, key)
            assert text != f"ui.{key}", f"{language} shows the raw key {key!r}"


_RULE_EDITOR_KEYS = (
    "notification_inbox_menu_older",
    "notification_inbox_menu_reapply",
    "notification_rule_source_origin",
    "notification_rule_source_saved",
    "notification_rule_source_own",
    "notification_rule_ai_title",
    "notification_rule_ai_text",
    "notification_rule_ai_button",
    "notification_rule_ai_again",
    "notification_rule_ai_drafted",
    "notification_rule_ai_setup_title",
    "notification_rule_ai_setup_text",
    "notification_rule_ai_setup_button",
    "notification_rule_test_title",
    "notification_rule_test_help",
    "notification_rule_verdict_suggest",
    "notification_rule_verdict_suggest_ok",
    "notification_rule_verdict_suggest_gaps",
    "notification_rule_verdict_ignore",
    "notification_rule_verdict_ignore_help",
    "notification_rule_verdict_other",
    "notification_rule_verdict_other_also",
    "notification_rule_verdict_other_not",
    "notification_rule_move_priority",
    "notification_rule_verdict_none",
    "notification_rule_verdict_none_hint",
    "notification_rule_title_matches",
    "notification_rule_title_differs",
    "notification_rule_text_matches",
    "notification_rule_text_differs",
    "notification_rule_verdict_fix",
    "notification_rule_test_now",
    "notification_rule_test_preview",
    "notification_rule_test_values",
    "notification_rule_test_unused",
    "notification_rule_test_required",
)


@pytest.mark.parametrize("language", LANGUAGES)
def test_rule_editor_texts_keep_braces_only_for_values_and_pattern_syntax(language: str) -> None:
    for key in _RULE_EDITOR_KEYS:
        text = translate(language, key, name="Synthetic", n=1, outcome="Synthetic", count=1)
        # Only the hint shows pattern syntax, and it must survive formatting.
        expected = 1 if key == "notification_rule_verdict_none_hint" else 0
        assert text.count("{") == text.count("}") == expected, key
        assert ("{…}" in text) == bool(expected), key


@pytest.mark.parametrize(
    ("language", "forms"),
    [
        ("en", ("file", "files", "files", "files", "files", "files")),
        ("uk", ("файл", "файли", "файлів", "файлів", "файл", "файлів")),
        ("ru", ("файл", "файла", "файлов", "файлов", "файл", "файлов")),
    ],
)
def test_gettext_plural_forms_and_named_interpolation(
    language: str,
    forms: tuple[str, ...],
) -> None:
    counts = (1, 2, 5, 11, 21, 25)
    for count, form in zip(counts, forms, strict=True):
        result = translate_plural(
            language,
            "backups_preview",
            "backups_preview.plural",
            count,
            size=1024,
        )
        assert f"{count} {form}" in result
        assert "1024" in result

    with pytest.raises(ValueError, match="backups_preview"):
        translate_plural("en", "backups_preview", "backups_preview.plural", 1)


def test_missing_english_key_is_reported() -> None:
    with pytest.raises(MissingTranslationKey, match="not_a_real_key"):
        translate("en", "not_a_real_key")


@pytest.mark.parametrize(
    ("language", "label"),
    [
        ("en", "Restore suggested code"),
        ("uk", "Відновити запропонований код"),
        ("ru", "Восстановить предложенный код"),
    ],
)
def test_code_suggestion_action_explicitly_restores_the_suggested_code(
    language: str, label: str
) -> None:
    view = FinanceView()
    view.language = language
    view._refresh_labels()
    assert translate(language, "code_suggestion_regenerate") == label
    assert view.account_suggestion_regenerate.content == label
    assert view.category_suggestion_regenerate.content == label


def test_missing_selected_translation_falls_back_to_english(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class EmptyCatalog:
        @staticmethod
        def gettext(message: str) -> str:
            return message

        @staticmethod
        def ngettext(singular: str, plural: str, count: int) -> str:
            return singular if count == 1 else plural

    empty_catalog = EmptyCatalog()
    translations = localization._translations
    monkeypatch.setattr(
        localization,
        "_translations",
        lambda language: empty_catalog if language == "uk" else translations(language),
    )
    assert translate("uk", "nav_accounts") == translate("en", "nav_accounts")
    assert "1 file" in translate_plural(
        "uk", "backups_preview", "backups_preview.plural", 1, size=10
    )


def test_compiled_catalogs_are_available_as_runtime_resources() -> None:
    for language in LANGUAGES:
        path = LOCALE_DIR / language / "LC_MESSAGES" / "textmoney.mo"
        assert path.is_file()
        assert localization._translations(language).gettext("ui.language_name")


@pytest.mark.parametrize("language", LANGUAGES)
def test_incomplete_transfer_remains_actionable_in_each_language(language: str) -> None:
    assert localization.localized_error(
        language, "Incomplete migration. Review the migration output before opening."
    ) == translate(language, "error_migration_incomplete")


def test_compilation_refreshes_its_catalog_and_preserves_unrelated_domains(tmp_path: Path) -> None:
    directory = tmp_path / "en/LC_MESSAGES"
    directory.mkdir(parents=True)
    (directory / "textmoney.mo").write_bytes(b"stale generated catalog")
    (directory / "other.mo").write_bytes(b"unrelated")
    locale_tools.compile_catalogs(LOCALES_SOURCE, tmp_path)
    assert (directory / "textmoney.mo").read_bytes() != b"stale generated catalog"
    assert (directory / "other.mo").read_bytes() == b"unrelated"


def test_runtime_discovers_compiled_language_directories(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "fr" / "LC_MESSAGES").mkdir(parents=True)
    (tmp_path / "fr" / "LC_MESSAGES" / "textmoney.mo").touch()
    monkeypatch.setattr(localization, "LOCALE_DIR", tmp_path)
    assert localization._available_languages() == ("fr",)


def test_new_language_catalog_can_be_initialized_without_app_code_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shutil.copy(LOCALES_SOURCE / "en.po", tmp_path / "en.po")
    shutil.copy(LOCALES_SOURCE / "messages.pot", tmp_path / "messages.pot")
    monkeypatch.setattr(locale_tools, "LOCALES", tmp_path)

    locale_tools.initialize_catalog("de")
    # A fresh catalog is untranslated: English fills in until it is translated.
    with pytest.raises(ValueError, match="de.po has an untranslated entry"):
        locale_tools.validate_catalogs(tmp_path)
    catalogs = locale_tools.validate_catalogs(tmp_path, allow_untranslated=True)

    assert set(catalogs) == {"en", "de"}
    assert catalogs["de"].num_plurals == 2

    runtime = tmp_path / "runtime"
    locale_tools.compile_catalogs(tmp_path, runtime, allow_untranslated=True)
    monkeypatch.setattr(localization, "LOCALE_DIR", runtime)
    monkeypatch.setattr(localization, "LANGUAGES", ("en", "de"))
    localization._translations.cache_clear()
    try:
        assert localization._available_languages() == ("en", "de")
        assert translate("de", "nav_accounts") == translate("en", "nav_accounts")
    finally:
        localization._translations.cache_clear()


def test_catalog_validation_rejects_invalid_metadata_and_placeholders(
    tmp_path: Path,
) -> None:
    for source in LOCALES_SOURCE.glob("*.po"):
        shutil.copy(source, tmp_path / source.name)
    russian = tmp_path / "ru.po"
    russian_text = russian.read_text(encoding="utf-8")

    russian.write_text(russian_text.replace("{verified}", "{wrong}", 1), encoding="utf-8")
    with pytest.raises(ValueError, match="placeholder mismatch"):
        locale_tools.validate_catalogs(tmp_path)

    russian.write_text(
        russian_text.replace('"Language: ru\\n"', '"Language: xx\\n"', 1), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="Language metadata"):
        locale_tools.validate_catalogs(tmp_path)


@pytest.mark.parametrize(
    ("tags", "expected"),
    [
        (["uk-UA"], "uk"),
        (["uk"], "uk"),
        (["ru-RU"], "ru"),
        (["ru"], "ru"),
        (["en-GB"], "en"),
        (["de-DE"], "de"),
        (["de-AT"], "de"),
        (["de"], "de"),
        (["it-IT", "de-DE"], "de"),
        (["fr-CA"], "fr"),
        (["es-MX"], "es"),
        (["es-419"], "es"),
        (["pt-BR"], "pt"),
        (["pt-PT"], "pt"),
        (["zh-Hans-CN"], "zh_Hans"),
        (["zh-CN"], "zh_Hans"),
        (["ja-JP"], "ja"),
        (["it-IT"], "en"),
        ([], "en"),
    ],
)
def test_system_language_selection(tags: list[str], expected: str) -> None:
    assert system_language(tags) == expected


def test_locale_sensitive_formatting_does_not_change_decimal_value() -> None:
    amount = Decimal("1234.50")
    assert format_amount(amount, "en", "UAH") == "1,234.50 UAH"
    assert format_amount(amount, "uk", "UAH") == "1\u202f234,50 UAH"
    assert format_amount(Decimal("-0.25"), "ru", "EUR") == "−0,25 EUR"
    assert format_date(date(2026, 10, 18), "uk") == "18 жовт. 2026"
    assert format_date(date(2026, 10, 18), "ru") == "18 окт. 2026"
    assert format_date(date(2026, 10, 18), "en") == "Oct 18, 2026"
    assert amount == Decimal("1234.50")


def test_german_numbers_and_dates_follow_german_conventions() -> None:
    amount = Decimal("1234567.50")
    assert format_amount(amount, "de", "EUR") == "1.234.567,50 EUR"
    assert format_amount(Decimal("-0.25"), "de", "EUR") == "−0,25 EUR"
    assert format_signed_amount(Decimal("1200"), "de", "EUR") == "+1.200,00 EUR"
    assert format_date(date(2026, 5, 5), "de") == "5. Mai 2026"
    assert format_date(date(2026, 12, 18), "de") == "18. Dez. 2026"
    assert format_date_compact(date(2026, 12, 8), "de") == "08.12.2026"
    assert date_input(date(2026, 12, 8), "de") == "08.12.2026"
    assert parse_date_input("08.12.2026", "de") == date(2026, 12, 8)
    assert format_epoch_compact(0, "de", "UTC") == "01.01.1970 00:00"
    assert translate("de", "language_name") == "Deutsch"
    assert translate("de", "date_hint") == "TT.MM.JJJJ"


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_language_formats_dates_and_amounts_from_its_catalog(language: str) -> None:
    day = date(2026, 3, 7)
    assert parse_date_input(date_input(day, language), language) == day
    assert str(day.year) in format_date(day, language)
    assert translate(language, f"date_month_{day.month:02}") in format_date(day, language)
    assert translate(language, "number_decimal_mark") != translate(language, "number_group_mark")
    assert format_amount(Decimal("-1234.5"), language, "EUR").startswith("−1")
    assert format_amount(Decimal("1234.5"), language).endswith(
        translate(language, "number_decimal_mark") + "50"
    )


@pytest.mark.parametrize(
    ("code", "parts"),
    [
        ("de", ("de", None, None)),
        ("pt_BR", ("pt", None, "BR")),
        ("zh_Hans", ("zh", "Hans", None)),
        ("pt-BR", ("pt", None, "BR")),
    ],
)
def test_catalog_codes_map_to_locale_subtags(
    code: str, parts: tuple[str, str | None, str | None]
) -> None:
    assert locale_parts(code) == parts
    flet = flet_locale(code)
    assert (flet.language_code, flet.script_code, flet.country_code) == parts


def test_flet_supports_every_installed_language_with_its_bare_language_first() -> None:
    supported = supported_flet_locales()
    assert ft.Locale(language_code="de") in supported
    assert all(flet_locale(language) in supported for language in LANGUAGES)
    tags = [locale.language_tag for locale in supported]
    assert len(tags) == len(set(tags))


def test_region_and_script_catalog_codes_are_valid_language_codes() -> None:
    for code in ("de", "fr", "es", "pt_BR", "zh_Hans", "ja"):
        assert locale_tools.LANGUAGE_CODE.fullmatch(code), code
    for code in ("DE", "pt_br", "zh-Hans", "english", "d"):
        assert not locale_tools.LANGUAGE_CODE.fullmatch(code), code


def test_english_is_listed_first_and_other_languages_alphabetically() -> None:
    assert LANGUAGES[0] == "en"
    assert list(LANGUAGES[1:]) == sorted(LANGUAGES[1:])


def test_all_catalogs_match_english_keys_and_placeholders() -> None:
    """Every shipped language has English's exact keys and placeholders, fully translated."""
    catalogs = {
        language: locale_tools.read_catalog(path, language)
        for language, path in locale_tools.locale_files(LOCALES_SOURCE).items()
    }
    assert set(catalogs) == set(LANGUAGES)
    problems = locale_tools.catalog_problems(catalogs)
    assert not problems, "Translation catalogs differ from en.po:\n" + "\n".join(
        f"  - {problem}" for problem in problems
    )


def test_catalog_differences_are_all_listed_in_one_message(tmp_path: Path) -> None:
    for source in LOCALES_SOURCE.glob("*.po"):
        shutil.copy(source, tmp_path / source.name)
    shutil.copy(LOCALES_SOURCE / "messages.pot", tmp_path / "messages.pot")
    german = tmp_path / "de.po"
    text = german.read_text(encoding="utf-8")
    # One missing key, one extra key, one changed placeholder and one untranslated entry.
    text = text.replace('msgid "ui.ai_key"\nmsgstr "Neuer API-Schlüssel"\n', "", 1)
    text = text.replace(
        'msgid "ui.ai_save_key"',
        'msgid "ui.not_in_english"\nmsgstr "Extra"\n\nmsgid "ui.ai_save_key"',
        1,
    )
    text = text.replace('{count} Konto"', '{anzahl} Konto"', 1)
    text = text.replace(
        'msgid "ui.ai_loading"\nmsgstr "Lokale KI-Einstellungen werden verarbeitet …"',
        'msgid "ui.ai_loading"\nmsgstr ""',
        1,
    )
    german.write_text(text, encoding="utf-8")

    with pytest.raises(ValueError) as error:
        locale_tools.validate_catalogs(tmp_path)

    message = str(error.value)
    assert "de.po is missing key 'ui.ai_key'" in message
    assert "de.po has key 'ui.not_in_english' that en.po does not" in message
    assert "de.po placeholder mismatch for 'ui.setup_count_accounts'" in message
    assert "de.po has an untranslated entry for 'ui.ai_loading'" in message
    assert message.startswith("4 translation catalog problem(s):")
    assert "uk.po" not in message


def test_signed_amount_marks_only_positive_values() -> None:
    assert format_signed_amount(Decimal("1200"), "uk", "UAH") == "+1\u202f200,00 UAH"
    assert format_signed_amount(Decimal("1200"), "en", "UAH") == "+1,200.00 UAH"
    assert format_signed_amount(Decimal("-1200"), "en", "UAH") == "−1,200.00 UAH"
    assert format_signed_amount(Decimal("0"), "en", "UAH") == "0.00 UAH"


@pytest.mark.parametrize(
    ("language", "accounts", "categories"),
    [
        ("en", "Accounts", "Categories"),
        ("uk", "Рахунки", "Категорії"),
        ("ru", "Счета", "Категории"),
    ],
)
def test_separate_management_navigation_labels(
    language: str, accounts: str, categories: str
) -> None:
    assert translate(language, "accounts_title") == accounts
    assert translate(language, "categories_title") == categories


@pytest.mark.parametrize("language,label", [("en", "More"), ("uk", "Ще"), ("ru", "Ещё")])
def test_overflow_navigation_accessible_name(language: str, label: str) -> None:
    assert translate(language, "nav_more") == label


def test_known_accounting_errors_are_localized() -> None:
    message = "Insufficient funds: an ordinary account would become negative."
    assert localized_error("en", message) == (
        "There is not enough money in this account for that expense."
    )
    assert localized_error("uk", message) == "На рахунку недостатньо коштів для цієї витрати."
    assert localized_error("ru", message) == "На счёте недостаточно средств для этого расхода."


def test_screen_class_breakpoints_cover_requested_widths() -> None:
    assert screen_class(390) == ScreenClass.COMPACT
    assert screen_class(800) == ScreenClass.MEDIUM
    assert screen_class(1366) == ScreenClass.EXPANDED
    assert screen_class(COMPACT_MAX_WIDTH) == ScreenClass.COMPACT
    assert screen_class(COMPACT_MAX_WIDTH + 1) == ScreenClass.MEDIUM
    assert screen_class(MEDIUM_MAX_WIDTH) == ScreenClass.MEDIUM
    assert screen_class(MEDIUM_MAX_WIDTH + 1) == ScreenClass.EXPANDED


def test_navigation_has_consistent_destinations_and_adapts_on_resize(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    view = FinanceView()
    view.startup_complete = True
    page = MagicMock(spec=ft.Page)
    page.width = 390
    monkeypatch.setattr(FinanceView, "page", property(lambda self: page))
    view.update = MagicMock()
    view._apply_layout(390)
    assert [item.tooltip for item in view.bottom_buttons] == [
        ft.Tooltip(label, exclude_from_semantics=True)
        for label in ("Home", "Transactions", "Budgets", "Reports")
    ]
    assert len(view.bottom_buttons) == 4
    assert len(view.nav_rail.destinations) == 7
    assert view.overflow_menu.visible
    assert isinstance(view.overflow_menu.tooltip, ft.Tooltip)
    assert view.overflow_menu.tooltip.message == "More"
    assert view.screen_class == ScreenClass.COMPACT
    assert page.bottom_appbar is view.navigation_bar

    view._apply_layout(800)
    assert view.screen_class == ScreenClass.MEDIUM
    assert not view.nav_rail.extended
    assert isinstance(view.controls[0], ft.Container)
    assert view.controls[0].content is view.nav_rail
    assert page.bottom_appbar is None
    assert not view.overflow_menu.visible
    assert view.nav_rail.destinations[-1].label == "Settings"

    view._apply_layout(1366)
    assert view.screen_class == ScreenClass.EXPANDED
    assert view.nav_rail.extended
    assert not view.overflow_menu.visible


def test_manual_language_switch_is_immediate_and_persisted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        view = FinanceView()
        view.update = MagicMock()
        view.preferences = MagicMock()
        view.preferences.set = AsyncMock(return_value=True)
        page = MagicMock(spec=ft.Page)
        monkeypatch.setattr(FinanceView, "page", property(lambda self: page))
        event = MagicMock()
        event.control.value = "uk"
        await view._language_changed(event)
        assert view.language == "uk"
        assert view.manual_language
        assert view.account_save.content == "Створити рахунок"
        view.preferences.set.assert_awaited_once_with("textmoney.language.v1", "uk")
        assert page.locale_configuration.current_locale.language_code == "uk"

    import asyncio

    asyncio.run(scenario())


def test_system_language_option_tracks_device_even_after_manual_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        page = MagicMock(spec=ft.Page)
        page.locale_configuration = ft.LocaleConfiguration()
        monkeypatch.setattr(FinanceView, "page", property(lambda self: page))
        view = FinanceView()
        view.preferences = MagicMock()
        view.preferences.set = AsyncMock(return_value=True)
        assert view.language_choice.value == "system"
        assert [option.key for option in view.language_choice.options] == ["system", *LANGUAGES]
        locale_event = MagicMock()
        locale_event.locales = [ft.Locale(language_code="uk", country_code="UA")]
        view._host_locale_changed(locale_event)
        assert view.language == "uk"
        assert view.language_choice.value == "system"
        assert view.language_choice.options[0].text == "Системна"
        event = MagicMock()
        event.control.value = "en"
        await view._language_changed(event)
        locale_event.locales = [ft.Locale(language_code="ru")]
        view._host_locale_changed(locale_event)
        assert view.language == "en"
        assert view.language_choice.value == "en"
        event.control.value = "system"
        await view._language_changed(event)
        assert view.language == "ru"
        assert not view.manual_language
        assert view.language_choice.value == "system"
        assert page.locale_configuration.current_locale == ft.Locale(language_code="ru")
        view.preferences.set.assert_awaited_with("textmoney.language.v1", "system")
        locale_event.locales = [ft.Locale(language_code="it")]
        view._host_locale_changed(locale_event)
        assert view.language == "en"
        assert view.language_choice.value == "system"
        assert view.language_choice.options[0].text == "System"

    asyncio.run(scenario())


@pytest.mark.parametrize("saved", [None, "system", *LANGUAGES])
def test_language_mode_restores_on_startup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    saved: str | None,
) -> None:
    async def scenario() -> None:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        monkeypatch.setenv("APPDATA", str(tmp_path))
        if saved is not None:
            await DesktopPreferences().set("textmoney.language.v1", saved)
        page = MagicMock(spec=ft.Page)
        page.platform = ft.PagePlatform.LINUX
        page.width = 390
        page.locale_configuration = ft.LocaleConfiguration(
            current_locale=ft.Locale(language_code="en"),
        )
        page.get_device_info = AsyncMock(
            return_value=DeviceInfo(locales=[ft.Locale(language_code="uk", country_code="UA")])
        )
        monkeypatch.setattr(FinanceView, "page", property(lambda self: page))
        monkeypatch.setattr(asyncio, "sleep", AsyncMock(side_effect=asyncio.CancelledError))
        view = FinanceView()
        with pytest.raises(asyncio.CancelledError):
            await view._lifecycle()
        manual = saved in LANGUAGES
        assert view.manual_language == manual
        assert view.language == (saved if manual else "uk")
        assert view.language_choice.value == (saved if manual else "system")
        assert view.system_language_name == "uk"
        assert page.locale_configuration.current_locale == flet_locale(
            saved if saved in LANGUAGES and saved is not None else "uk"
        )
        page.get_device_info.assert_awaited_once()

    asyncio.run(scenario())


def test_missing_device_language_info_is_reported_explicitly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        monkeypatch.setenv("APPDATA", str(tmp_path))
        page = MagicMock(spec=ft.Page)
        page.platform = ft.PagePlatform.LINUX
        page.width = 390
        page.get_device_info = AsyncMock(return_value=None)
        monkeypatch.setattr(FinanceView, "page", property(lambda self: page))
        monkeypatch.setattr(asyncio, "sleep", AsyncMock(side_effect=asyncio.CancelledError))
        view = FinanceView()
        with pytest.raises(asyncio.CancelledError):
            await view._lifecycle()
        assert view.error_message == "error_system_language"

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "tags, expected",
    [
        (["uk-UA", "en-US"], "uk"),
        (["ru-RU", "uk-UA"], "ru"),
        (["de-DE", "en-US"], "de"),
        (["ja-JP", "en-US"], "ja"),
        (["pt-BR", "en-US"], "pt"),
        (["it-IT"], "en"),
        ([], "en"),
    ],
)
def test_startup_system_language_uses_client_locale_order_not_app_default(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tags: list[str],
    expected: str,
) -> None:
    async def scenario() -> None:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
        monkeypatch.setenv("APPDATA", str(tmp_path))
        page = MagicMock(spec=ft.Page)
        page.platform = ft.PagePlatform.LINUX
        page.width = 390
        page.locale_configuration = ft.LocaleConfiguration()
        page.get_device_info = AsyncMock(
            return_value=DeviceInfo(
                locales=[
                    ft.Locale(language_code=tag.partition("-")[0], country_code=region or None)
                    for tag in tags
                    for region in [tag.partition("-")[2]]
                ]
            )
        )
        monkeypatch.setattr(FinanceView, "page", property(lambda self: page))
        monkeypatch.setattr(asyncio, "sleep", AsyncMock(side_effect=asyncio.CancelledError))
        view = FinanceView()
        with pytest.raises(asyncio.CancelledError):
            await view._lifecycle()
        assert view.language == expected
        assert view.language_choice.value == "system"
        assert page.locale_configuration.current_locale == flet_locale(expected)
        assert not view.error_message

    asyncio.run(scenario())


@pytest.mark.parametrize("language", LANGUAGES)
def test_storage_explanation_names_beancount_format(language: str) -> None:
    explanation = translate(language, "storage_explanation")
    for name in ("Beancount", "Dropbox", "Google Drive", "Syncthing"):
        assert name in explanation
    assert "Dropsync" not in explanation
    if language == "en":
        assert "Dropbox, Google Drive or Syncthing" in explanation


def test_page_owned_controls_receive_language_theme_and_transaction_updates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        page = MagicMock(spec=ft.Page)
        page.width = 390
        monkeypatch.setattr(FinanceView, "page", property(lambda self: page))
        view = FinanceView()
        view.update = MagicMock()
        view.startup_complete = True
        view._apply_layout(390)
        view.preferences = MagicMock()
        view.preferences.set = AsyncMock(return_value=True)

        event = MagicMock()
        event.control = view.language_choice
        event.control.value = "uk"
        await view._language_changed(event)
        assert view.bottom_buttons[0].tooltip == ft.Tooltip("Головна", exclude_from_semantics=True)
        assert page.floating_action_button is None
        assert view.bottom_add_semantics.label == "Додати операцію"
        assert view.fab_label.value == "Додати операцію"
        page.update.assert_called()

        page.update.reset_mock()
        event.control = view.theme_choice
        event.control.value = "dark"
        await view._theme_changed(event)
        assert page.theme_mode == ft.ThemeMode.DARK
        page.update.assert_called()

        # The same page-owned button must be patched when journal readiness changes.
        view.journal = MagicMock()
        view.journal.ready = True
        view.journal.files.multiple = False
        view.journal.refusal = None
        view._refresh()
        view._navigate("accounts")
        assert not view.fab.disabled and not view.bottom_add.disabled
        page.update.assert_called()
        view._new_transaction(MagicMock())
        assert view.current_screen == "accounts"
        assert page.show_dialog.call_args.args[0].title == "Додати операцію"

    asyncio.run(scenario())


@pytest.mark.parametrize("language", ["uk", "ru"])
def test_opening_transaction_label_is_localized_without_rewriting_source(language: str) -> None:
    view = FinanceView()
    view.language = language
    transaction = Transaction(
        id="synthetic-opening",
        date=date(2026, 1, 1),
        timestamp="2026-01-01T00:00:00+00:00",
        payee="",
        narration="Opening balance",
        postings=(),
        kind="opening",
    )
    card = view._transaction_card(transaction, {})
    assert isinstance(card, ft.Container)
    assert isinstance(card.content, ft.Row)
    body = card.content.controls[0]
    assert isinstance(body, ft.Column)
    heading = body.controls[0]
    assert isinstance(heading, ft.Row)
    title = heading.controls[0]
    assert isinstance(title, ft.Text)
    assert translate(language, "kind_opening") in title.value
    assert transaction.narration == "Opening balance"


@pytest.mark.parametrize("language", ["en", "de"])
def test_a_pad_that_adds_nothing_names_its_line_in_the_form(language: str) -> None:
    message = (
        "Line 12 (Pad directive): This pad adds nothing: no later balance check of its account "
        "needs it. Original bytes preserved; saving blocked."
    )

    shown = localized_error(language, message)

    assert shown == translate(language, "error_pad_unused", line=12)
    assert "12" in shown and "Line 12" not in shown


def test_other_lines_of_the_journal_are_unchanged_by_the_pad_message() -> None:
    message = "Line 3 (Pad directive): Something else. Original bytes preserved; saving blocked."

    assert localized_error("en", message) == f"{translate('en', 'error_unsupported')}\n\n{message}"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("0.125", "0.125 BTC"),
        ("1.500", "1.50 BTC"),
        ("3", "3.00 BTC"),
        ("-0.00012345", "−0.00012345 BTC"),
        ("1234567.125", "1,234,567.125 BTC"),
        ("0", "0.00 BTC"),
        ("0.3333333333333333333333333333", "0.3333333333333333333333333333 BTC"),
        (
            "0.33333333333333333333333333333333333333333333",
            "0.33333333333333333333333333333333333333333333 BTC",
        ),
    ],
)
def test_an_amount_is_shown_with_all_its_decimals_and_at_least_two(
    value: str, expected: str
) -> None:
    assert format_amount(Decimal(value), "en", "BTC") == expected


def test_amount_decimals_follow_the_language_and_a_quotient_keeps_two() -> None:
    assert format_amount(Decimal("1234.125"), "uk", "EUR") == "1\u202f234,125 EUR"
    assert format_signed_amount(Decimal("0.125"), "de", "EUR") == "+0,125 EUR"
    assert format_amount(Decimal(1) / Decimal(3), "en", places=2) == "0.33"
    assert format_amount(Decimal("12.3456"), "en", places=2) == "12.35"


def test_the_currency_code_message_has_its_own_key() -> None:
    assert localized_error("en", CURRENCY_REASON) == (
        "Enter a currency code in capital letters, such as EUR, VT or BRK.B."
    )
    assert localized_error("uk", CURRENCY_REASON).startswith("Введіть код валюти")
