# Localization

TextMoney uses standard GNU gettext monolingual PO files. Stable semantic
`msgid` values (currently prefixed `ui.`) are identifiers, not English UI
strings; translate the `msgstr` values. The maintained catalogs are
[English](../locales/en.po) (the source and fallback), [German](../locales/de.po),
[Spanish](../locales/es.po), [French](../locales/fr.po), [Japanese](../locales/ja.po),
[Portuguese](../locales/pt.po), [Russian](../locales/ru.po),
[Ukrainian](../locales/uk.po) and [Simplified Chinese](../locales/zh_Hans.po).
Only English, Ukrainian and Russian have been proofread by native speakers; all
other translations still need review by a native speaker, and feedback or corrections
from native speakers are welcome. The Portuguese catalog currently uses Brazilian wording
and serves every Portuguese device locale. [messages.pot](../locales/messages.pot) is generated
from English. Compiled MO files are build artifacts under `src/app/locale/` and
are included in app packaging. Babel is a runtime dependency for budget number
formatting and journal locale settings; its catalog-authoring tools are also used
during development. Android extracts Babel's bundled locale data through
`tool.flet.android.extract_packages`.

## Maintainer commands

Run project operations through Invoke:

```sh
uv run inv translations-validate
uv run inv translations-template
uv run inv translations-compile
uv run inv translations-init --language=de
uv run inv check
```

When adding UI strings, use stable keys through `translate()` or `translate_plural()`.
Add their English source translations to `locales/en.po`, then refresh
`messages.pot`. Add the same keys to all maintained PO catalogs, translate them,
and run validation. The check verifies key parity, named placeholders, plural
form counts, that no shipped catalog has an untranslated entry, and POT freshness;
it lists every difference at once. `inv check`, test, run and build workflows
compile the catalogs before consuming or packaging them.

## Adding a language

A language is one PO file; no application Python changes.

1. `uv run inv translations-init --language=<code>`. The code is the catalog and
   runtime directory name: a two- or three-letter ISO 639 code (`de`), optionally
   with a region (`pt_BR`) or script (`zh_Hans`).
2. Translate every `msgstr` in `locales/<code>.po`, including
   `ui.language_name` (the language's own name, shown in the language selector)
   and the display conventions below. Keep the placeholders and the
   existing tone: formal "you", the same term for the same accounting concept
   throughout.
3. `uv run inv translations-validate`, then `uv run inv translations-compile`.

Languages in the selector, system-language matching (`de-AT` selects `de`, a
bare language matches a regional catalog), Flet's own widget locale and the
date picker are all derived from the compiled catalogs. English is listed first,
other languages alphabetically by code.

### Display conventions live in the catalog

Formatting never depends on the host's process locale. Each catalog defines:

- `ui.date_format`: the long date, from `{day}`, `{month}` and `{year}`; `{month}`
  comes from the abbreviated `ui.date_month_NN` names.
- `ui.date_input_format`: the numeric date typed into date fields and shown in
  compact rows, as `strftime`/`strptime` codes (`%d.%m.%Y`). It must agree with
  the visible hint `ui.date_hint`.
- `ui.number_decimal_mark` and `ui.number_group_mark`: the separators of amounts.

Journal output is unaffected: dates, amounts and everything else written to the
journal stay in Beancount syntax whatever the app language. Account and category
names are user data and are never translated, except the suggested names of the
setup assistant's presets, which are catalog entries like any other and become
ordinary user data once the person saves them.

## Tests

[`tests/test_localization.py`](../tests/test_localization.py) fails with one
message listing every difference when a catalog's keys, placeholders, plural
forms or translations deviate from English, and covers formatting and
system-language matching for each installed language.

## Weblate configuration

When Weblate is introduced, connect it directly to this Git repository with:

- File format: **Gettext PO file (monolingual)**
- File mask: `locales/*.po`
- Base language file: `locales/en.po`
- Translation template: `locales/messages.pot`

Keep stable `msgid` keys unchanged across releases. Preserve translator comments,
named placeholders and standard gettext plural entries. Do not edit generated
`.mo` files or use another translation format. Weblate hosting and repository
synchronization are not configured yet.
