"""Choose an AI sample icon from the category and account trees, without showing codes."""

from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass

import flet as ft

from app.icons import DISPLAY_SIZE, IconAsset
from app.localization import translate
from app.ui.dialogs import EditorDialog
from app.ui.entity_labels import entity_display_name
from app.ui.tree_style import compact_tree_leaf, compact_tree_theme, compact_tree_tile

NO_SAMPLE = "none"
OWN_PICTURE = "picture"
OPENING = "opening"
_ASSIGNED = "assigned:"

_CATEGORIES, _ACCOUNTS = 0, 1
_SECTIONS = (("Expenses", "Income"), ("Assets", "Liabilities"))
_SECTION_LABELS = ("categories_title", "icon_sample_accounts")
_COUNT_LABELS = ("icon_sample_categories_count", "icon_sample_accounts_count")
_EMPTY_LABELS = ("icon_sample_no_category_icons", "icon_sample_no_account_icons")
_ROOT_LABELS = {
    "Expenses": "categories_expenses",
    "Income": "categories_income",
    "Assets": "transfer_asset",
    "Liabilities": "transfer_liability",
}
_WIDE_WIDTH = 420
_WIDE_HEIGHT = 560


def assigned_key(identifier: str) -> str:
    return _ASSIGNED + identifier


def assigned_identifier(key: str) -> str:
    """The account or category behind a sample key, or an empty string for other choices."""
    return key.removeprefix(_ASSIGNED) if key.startswith(_ASSIGNED) else ""


def _lineage(identifier: str) -> list[str]:
    """The identifier and its ancestors, from the root down."""
    parts = identifier.split(":")
    return [":".join(parts[:length]) for length in range(1, len(parts) + 1)]


def _section(identifier: str) -> int | None:
    root = identifier.split(":", 1)[0]
    return next((index for index, roots in enumerate(_SECTIONS) if root in roots), None)


@dataclass(frozen=True)
class IconReference:
    """An account or category; only one with an icon can serve as a sample."""

    name: str
    code: str
    asset: IconAsset | None = None
    active: bool = True


class SampleCatalogue:
    """Names and hierarchy behind the sample icons."""

    def __init__(self, language: str, items: Iterable[IconReference], excluded: str = "") -> None:
        self.language = language
        self.items = {item.code: item for item in items}
        self.samples = {
            code: item.asset
            for code, item in self.items.items()
            if item.asset is not None and code != excluded and _section(code) is not None
        }

    def name(self, identifier: str) -> str:
        if identifier in _ROOT_LABELS:
            return translate(self.language, _ROOT_LABELS[identifier])
        item = self.items.get(identifier)
        return entity_display_name(identifier, item.name if item is not None else "")

    def path(self, identifier: str) -> str:
        """Where an entry sits in its tree, by names only."""
        section = _section(identifier)
        labels = [] if section is None else [translate(self.language, _SECTION_LABELS[section])]
        return " › ".join(labels + [self.name(key) for key in _lineage(identifier)[:-1]])

    def matches(self, identifier: str, query: str) -> bool:
        # Root labels would match a whole branch ("cash" is part of an account root).
        return any(query in self.name(key).casefold() for key in _lineage(identifier)[1:])


class IconSampleDialog(EditorDialog):
    """Tapping a row applies that sample and closes; Cancel and Back keep the old one."""

    def __init__(
        self,
        page: ft.Page,
        catalogue: SampleCatalogue,
        *,
        selected: str,
        opening: IconAsset | None,
        edited: str,
        category: bool,
        image: Callable[[IconAsset], ft.Control],
        choose: Callable[[str], Awaitable[None]],
    ) -> None:
        self.owner = page
        self.catalogue = catalogue
        self.language = catalogue.language
        self.selected = selected
        self.image = image
        self.choose = choose
        self.kind = _CATEGORIES if category else _ACCOUNTS
        chosen = assigned_identifier(selected)
        chosen_section = _section(chosen)
        self.tab = self.kind if chosen_section is None else chosen_section
        edited_root = edited.split(":", 1)[0]
        self.expanded = {
            root: not (section == self.kind and edited_root in roots) or root == edited_root
            for section, roots in enumerate(_SECTIONS)
            for root in roots
        }
        for identifier in (edited, chosen):
            self.expanded.update(dict.fromkeys(_lineage(identifier)[:-1], True))
        # Rows are built before the editor shell, so they need the predicate first.
        self._compact = lambda: (page.width or 600) <= 599
        self.search = ft.TextField(
            hint_text=self.tr("icon_sample_search"),
            prefix_icon=ft.Icons.SEARCH,
            max_lines=1,
            # Desktop dialogs map Enter to their only action; searching must not close.
            shift_enter=page.platform
            in {ft.PagePlatform.LINUX, ft.PagePlatform.WINDOWS, ft.PagePlatform.MACOS},
            on_change=self._search,
        )
        self.clear = ft.IconButton(
            icon=ft.Icons.CLOSE, tooltip=self.tr("icon_sample_clear"), on_click=self._clear
        )
        fixed: list[ft.Control] = [
            self._fixed(NO_SAMPLE, "icon_ai_reference_none", ft.Icon(ft.Icons.BLOCK)),
            self._fixed(
                OWN_PICTURE, "icon_ai_reference_picture", ft.Icon(ft.Icons.ADD_PHOTO_ALTERNATE)
            ),
        ]
        if opening is not None:
            fixed.append(self._fixed(OPENING, "icon_ai_reference_opening", image(opening)))
        self.fixed = ft.Column(fixed, spacing=0, tight=True)
        self.tabs = ft.Tabs(
            length=len(_SECTIONS),
            selected_index=self.tab,
            content=ft.TabBar(
                tabs=[ft.Tab(label=self.tr(label)) for label in _SECTION_LABELS],
                scrollable=False,
            ),
            on_change=self._select_tab,
        )
        self.listing = ft.Column(spacing=0, tight=True)
        controls: list[ft.Control] = [
            ft.Container(self.fixed, theme=compact_tree_theme()),
        ]
        if catalogue.samples:
            controls = [
                self.search,
                *controls,
                self.tabs,
                ft.Container(self.listing, theme=compact_tree_theme()),
            ]
        body = ft.Column(
            controls,
            tight=True,
            spacing=8,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self.cancel = ft.TextButton(self.tr("crud_cancel"), on_click=self._cancel)
        super().__init__(
            self.tr("icon_sample_title"),
            body,
            [self.cancel],
            compact=self._compact,
            full_screen=True,
            width=_WIDE_WIDTH,
        )
        self._render()

    def _apply_layout(self, width: float | None = None) -> None:
        super()._apply_layout(width)
        # A steady popup height keeps the tabs in place while the trees differ.
        if not self._compact():
            self.form.height = _WIDE_HEIGHT

    def tr(self, key: str, **values: object) -> str:
        return translate(self.language, key, **values)

    def _row_padding(self) -> ft.Padding:
        # With the tile's own insets, branch rows come out as tall as leaf rows.
        return ft.Padding.symmetric(vertical=6 if self._compact() else 2)

    def _row_height(self) -> int:
        return 48 if self._compact() else 40

    def _fixed(self, key: str, label: str, leading: ft.Control) -> ft.Control:
        row = compact_tree_leaf(
            ft.Row(
                [ft.Text(self.tr(label), size=14, expand=True), *self._check(key == self.selected)],
                spacing=8,
            ),
            data=key,
        )
        row.leading = ft.Container(leading, width=DISPLAY_SIZE)
        return self._leaf(row, key == self.selected)

    def _leaf(self, tile: ft.ListTile, selected: bool) -> ft.Control:
        tile.min_height = self._row_height()
        tile.on_click = self._choose
        tile.selected = selected
        if not selected:
            return tile
        tile.selected_color = ft.Colors.ON_SECONDARY_CONTAINER
        # A local Material surface keeps the native ripple above the highlight.
        return ft.Card(
            content=tile,
            margin=0,
            elevation=0,
            bgcolor=ft.Colors.SECONDARY_CONTAINER,
            shape=ft.RoundedRectangleBorder(radius=6),
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        )

    def _check(self, selected: bool) -> list[ft.Control]:
        return [ft.Icon(ft.Icons.CHECK)] if selected else []

    def _entry(self, identifier: str, selected: bool) -> ft.Row:
        item = self.catalogue.items.get(identifier)
        asset = self.catalogue.samples.get(identifier)
        labels: list[ft.Control] = [
            ft.Text(
                self.catalogue.name(identifier),
                size=14,
                weight=ft.FontWeight.W_600 if ":" not in identifier else None,
                max_lines=2,
                overflow=ft.TextOverflow.ELLIPSIS,
            )
        ]
        if item is not None and not item.active:
            labels.append(ft.Text(self.tr("crud_inactive_label"), size=12))
        return ft.Row(
            [
                *([self.image(asset)] if asset is not None else []),
                ft.Column(labels, spacing=0, tight=True, expand=True),
                *self._check(selected),
            ],
            spacing=8,
        )

    def _tree(self, section: int, matches: list[str], *, searching: bool) -> list[ft.Control]:
        """Rows leading to the matches; entries without an icon only open their branch."""
        visible = {key for identifier in matches for key in _lineage(identifier)}
        children: dict[str, list[str]] = defaultdict(list)
        for key in visible:
            if ":" in key:
                children[key.rsplit(":", 1)[0]].append(key)

        def changed(event: ft.Event[ft.ExpansionTile]) -> None:
            # Search results are always open; keep the browsing layout for later.
            if not searching:
                self.expanded[str(event.control.data)] = event.data is True

        def node(identifier: str) -> ft.Control:
            sample = identifier in self.catalogue.samples
            key = assigned_key(identifier)
            selected = sample and key == self.selected
            row = self._entry(identifier, selected)
            # The Categories screen and category selectors order entries by path.
            branch = sorted(children.get(identifier, ()))
            if not branch:
                leaf = compact_tree_leaf(row, data=key)
                leaf.leading = ft.Container(width=DISPLAY_SIZE)
                return self._leaf(leaf, selected)
            surface = ft.Container(row, padding=self._row_padding())
            title: ft.Control = surface
            if sample:
                # An inked box rather than a button: a button's tap target would make
                # these rows taller than the others.
                surface.data = key
                surface.ink = True
                surface.on_click = self._choose
                surface.border_radius = 6
                surface.bgcolor = ft.Colors.SECONDARY_CONTAINER if selected else None
                title = ft.MergeSemantics(
                    content=ft.Semantics(button=True, selected=selected, content=surface)
                )
            tile = compact_tree_tile(
                ft.ExpansionTile(
                    title=title,
                    data=identifier,
                    expanded=searching or self.expanded.get(identifier, False),
                    on_change=changed,
                    controls=[node(child) for child in branch],
                    maintain_state=True,
                )
            )
            tile.min_tile_height = self._row_height()
            return tile

        return [node(root) for root in _SECTIONS[section] if root in visible]

    def _render(self) -> None:
        query = (self.search.value or "").strip().casefold()
        self.fixed.visible = self.tabs.visible = not query
        self.search.suffix_icon = self.clear if query else None
        samples = {
            section: [key for key in self.catalogue.samples if _section(key) == section]
            for section in (self.kind, 1 - self.kind)
        }
        if not query:
            self.listing.controls = (
                self._tree(self.tab, samples[self.tab], searching=False)
                if samples[self.tab]
                else [ft.Text(self.tr(_EMPTY_LABELS[self.tab]))]
            )
            return
        results: list[ft.Control] = []
        for section, keys in samples.items():
            found = [key for key in keys if self.catalogue.matches(key, query)]
            if found:
                results.append(
                    ft.Text(
                        self.tr(_COUNT_LABELS[section], count=len(found)),
                        size=12,
                        weight=ft.FontWeight.W_600,
                        color=ft.Colors.PRIMARY,
                    )
                )
                results.extend(self._tree(section, found, searching=True))
        self.listing.controls = results or [ft.Text(self.tr("budget_no_matches"))]

    def _search(self, event: ft.Event[ft.TextField]) -> None:
        self._render()
        self.owner.update()

    def _clear(self, event: ft.Event[ft.IconButton]) -> None:
        self.search.value = ""
        self._render()
        self.owner.update()

    def _select_tab(self, event: ft.Event[ft.Tabs]) -> None:
        self.tab = event.control.selected_index
        self._render()
        self.owner.update()

    async def _choose(self, event: ft.Event) -> None:
        # A second tap during the closing animation must not close the picker below.
        if not self.open:
            return
        self.owner.pop_dialog()
        await self.choose(str(event.control.data))

    def _cancel(self, event: ft.Event[ft.TextButton]) -> None:
        if self.open:
            self.owner.pop_dialog()
