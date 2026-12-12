"""Map TextMoney catalog codes to Flet locales."""

import flet as ft

from app.localization import LANGUAGES, locale_parts


def flet_locale(language: str) -> ft.Locale:
    """The Flet locale for a catalog code such as ``de``, ``pt_BR`` or ``zh_Hans``."""
    code, script, region = locale_parts(language)
    return ft.Locale(language_code=code, script_code=script, country_code=region)


def supported_flet_locales() -> list[ft.Locale]:
    """Every installed language, each preceded by its bare language fallback."""
    locales: list[ft.Locale] = []
    for language in LANGUAGES:
        for locale in (ft.Locale(language_code=locale_parts(language)[0]), flet_locale(language)):
            if locale not in locales:
                locales.append(locale)
    return locales
