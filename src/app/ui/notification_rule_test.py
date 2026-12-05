"""What a rule test shows: a verdict, the current outcome, a preview and the captures.

Presentation only. The rule editor runs the test and owns the form it describes.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

import flet as ft

from app.domain.ledger import Ledger
from app.domain.notification_rules import Pattern, Rule
from app.infrastructure.notification_import import RuleTest
from app.infrastructure.notification_store import Evaluation, Outcome
from app.ui.notification_draft import DraftProblem, draft_lines
from app.ui.operation_summary import EntityIcon, no_entity_icon

Tone = Literal["ok", "warning", "neutral", "bad"]
_TONES: dict[Tone, tuple[ft.ColorValue, ft.ColorValue]] = {
    "ok": (ft.Colors.PRIMARY_CONTAINER, ft.Colors.ON_PRIMARY_CONTAINER),
    "warning": (ft.Colors.TERTIARY_CONTAINER, ft.Colors.ON_TERTIARY_CONTAINER),
    "neutral": (ft.Colors.SURFACE, ft.Colors.ON_SURFACE),
    "bad": (ft.Colors.ERROR_CONTAINER, ft.Colors.ON_ERROR_CONTAINER),
}
_OUTCOMES: dict[Outcome, str] = {
    "pending": "notification_rule_outcome_suggest",
    "ignored": "notification_rule_outcome_ignore",
    "unmatched": "notification_rule_outcome_unmatched",
}


@dataclass(frozen=True)
class TestedForm:
    """The facts of the tested form that its result refers to."""

    rule_id: str
    rule: Rule
    title: str
    body: str
    # When the example was posted, if it is a saved notification.
    posted: int | None
    ledger: Ledger | None
    # Another rule that comes first: its name and the priority that would precede it.
    winner_name: str | None
    winner_priority: int | None
    problems: tuple[DraftProblem, ...]
    # Translation keys of the transaction fields, in form order.
    field_labels: tuple[tuple[str, str], ...]
    entity_icon: EntityIcon = no_entity_icon


def verdict(
    state: str,
    tone: Tone,
    icon: ft.IconData,
    title: str,
    message: str | None = None,
    extra: Sequence[ft.Control] = (),
) -> ft.Container:
    """The one-sentence answer; `data` names the state and tone."""
    background, color = _TONES[tone]
    body: list[ft.Control] = [ft.Text(title, size=15, weight=ft.FontWeight.W_600, color=color)]
    if message is not None:
        body.append(ft.Text(message, size=13, color=color))
    body.extend(extra)
    return ft.Container(
        ft.Row(
            [
                ft.Icon(icon, size=24, color=color),
                ft.Column(body, spacing=4, tight=True, expand=True),
            ],
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.START,
        ),
        data=("verdict", state, tone),
        padding=12,
        border_radius=12,
        bgcolor=background,
        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT) if tone == "neutral" else None,
    )


def result_view(
    translate: Callable[..., str],
    language: str,
    result: RuleTest,
    form: TestedForm,
    *,
    on_move: Callable,
) -> list[ft.Control]:
    """Answer what this rule would do first, then show what that rests on."""
    now = _now(translate, result.previous_evaluation)
    if result.winning_rule_id is None:
        return [_no_match(translate, form), now]
    if result.winning_rule_id != form.rule_id:
        return [_other_rule(translate, result, form, on_move), now]
    if result.evaluation.outcome == "ignored":
        return [
            verdict(
                "ignore",
                "neutral",
                ft.Icons.VISIBILITY_OFF_OUTLINED,
                translate("notification_rule_verdict_ignore"),
                translate("notification_rule_verdict_ignore_help"),
            ),
            now,
        ]
    gaps = bool(form.problems)
    controls: list[ft.Control] = [
        verdict(
            "gaps" if gaps else "suggest",
            "warning" if gaps else "ok",
            ft.Icons.EDIT_NOTE if gaps else ft.Icons.CHECK_CIRCLE_OUTLINE,
            translate("notification_rule_verdict_suggest"),
            translate(
                "notification_rule_verdict_suggest_gaps"
                if gaps
                else "notification_rule_verdict_suggest_ok"
            ),
        ),
        now,
        _preview(translate, language, result.evaluation, form),
    ]
    if result.captures:
        controls.append(_captures(translate, result.captures, form))
    return controls


def _now(translate: Callable[..., str], previous: Evaluation) -> ft.Container:
    """What the saved rules do with the example today."""
    outcome = translate(_OUTCOMES[previous.outcome])
    if previous.rule_name:
        outcome = f"{outcome} · {previous.rule_name}"
    color = ft.Colors.ON_SURFACE_VARIANT
    return ft.Container(
        ft.Row(
            [
                ft.Icon(ft.Icons.HISTORY, size=16, color=color),
                ft.Text(
                    translate("notification_rule_test_now", outcome=outcome),
                    size=12,
                    color=color,
                    expand=True,
                ),
            ],
            spacing=8,
        ),
        data=("now",),
        padding=ft.Padding.symmetric(horizontal=4),
    )


def _no_match(translate: Callable[..., str], form: TestedForm) -> ft.Container:
    color = _TONES["bad"][1]
    lines: list[ft.Control] = []
    checks: tuple[tuple[Pattern | None, str, str], ...] = (
        (form.rule.title, form.title, "title"),
        (form.rule.body, form.body, "text"),
    )
    for pattern, text, part in checks:
        if pattern is None:
            continue
        matches = bool(text) and pattern.match(text) is not None
        lines.append(
            ft.Row(
                [
                    ft.Icon(ft.Icons.CHECK if matches else ft.Icons.CLOSE, size=18, color=color),
                    ft.Text(
                        translate(
                            f"notification_rule_{part}_{'matches' if matches else 'differs'}"
                        ),
                        size=13,
                        color=color,
                        expand=True,
                    ),
                ],
                spacing=8,
            )
        )
    lines.append(ft.Text(translate("notification_rule_verdict_none_hint"), size=13, color=color))
    return verdict(
        "none",
        "bad",
        ft.Icons.CANCEL_OUTLINED,
        translate("notification_rule_verdict_none"),
        extra=lines,
    )


def _other_rule(
    translate: Callable[..., str], result: RuleTest, form: TestedForm, on_move: Callable
) -> ft.Container:
    name = form.winner_name or translate("notification_rule_test_other")
    extra: list[ft.Control] = []
    if result.proposed_matched and form.winner_priority is not None:
        extra.append(
            ft.Row(
                [
                    ft.TextButton(
                        translate("notification_rule_move_priority", n=form.winner_priority),
                        icon=ft.Icons.ARROW_UPWARD,
                        data=form.winner_priority,
                        on_click=on_move,
                        style=ft.ButtonStyle(color=_TONES["warning"][1]),
                    )
                ],
                wrap=True,
            )
        )
    return verdict(
        "other",
        "warning",
        ft.Icons.LOW_PRIORITY,
        translate("notification_rule_verdict_other", name=name),
        translate("notification_rule_verdict_other_also", name=name)
        if result.proposed_matched
        else translate("notification_rule_verdict_other_not"),
        extra,
    )


def _preview(
    translate: Callable[..., str], language: str, evaluation: Evaluation, form: TestedForm
) -> ft.Container:
    """The transaction as the inbox will suggest it, with each problem on its own line."""
    lines = draft_lines(
        translate,
        language,
        evaluation.draft or {},
        form.ledger,
        posted=form.posted,
        problems=[_problem(translate, problem) for problem in form.problems],
        complete=True,
        entity_icon=form.entity_icon,
    )
    heading = ft.Text(
        translate("notification_rule_test_preview"),
        size=12,
        weight=ft.FontWeight.W_600,
        color=ft.Colors.ON_SURFACE_VARIANT,
    )
    return ft.Container(
        ft.Column([heading, *lines], spacing=6, horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
        data=("preview",),
        padding=ft.Padding.symmetric(horizontal=12, vertical=10),
        border_radius=12,
        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
    )


def _problem(translate: Callable[..., str], problem: DraftProblem) -> ft.Container:
    """A value the review form asks for is a to-do; anything else is a rule mistake."""
    color = ft.Colors.ON_SURFACE if problem.asked_at_review else ft.Colors.ERROR
    message = (
        translate("notification_rule_test_required") if problem.asked_at_review else problem.message
    )
    return ft.Container(
        ft.Row(
            [
                ft.Icon(
                    ft.Icons.EDIT_NOTE if problem.asked_at_review else ft.Icons.ERROR_OUTLINE,
                    size=18,
                    color=color,
                ),
                ft.Text(
                    spans=[
                        ft.TextSpan(problem.field, ft.TextStyle(weight=ft.FontWeight.W_700)),
                        ft.TextSpan(f" · {message}"),
                    ],
                    size=12,
                    color=color,
                    expand=True,
                ),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.START,
        ),
        data=("todo" if problem.asked_at_review else "mistake", problem.field),
    )


def _captures(
    translate: Callable[..., str], captures: dict[str, str], form: TestedForm
) -> ft.ExpansionTile:
    """Folded away: the values read from the text and the fields that use them."""
    used: dict[str, list[str]] = {}
    mapping = form.rule.mapping
    for field, label in form.field_labels:
        source = getattr(mapping, field) if mapping is not None else None
        if source is not None and source.captured:
            used.setdefault(source.text, []).append(translate(label))
    ordered = [
        name
        for pattern in (form.rule.title, form.rule.body)
        if pattern is not None
        for name in pattern.capture_names
        if name in captures
    ]
    rows: list[ft.Control] = []
    for name in ordered:
        fields = used.get(name)
        rows.append(
            ft.Container(
                ft.Row(
                    [
                        ft.Container(
                            ft.Text(f"{{{name}}}", size=12, font_family="monospace"),
                            expand=3,
                        ),
                        ft.Text(captures[name], size=13, expand=4),
                        ft.Text(
                            ", ".join(fields)
                            if fields
                            else translate("notification_rule_test_unused"),
                            size=12,
                            italic=not fields,
                            color=ft.Colors.ON_SURFACE_VARIANT,
                            expand=3,
                        ),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.START,
                ),
                data=("capture", name),
                padding=ft.Padding.symmetric(horizontal=4, vertical=3),
            )
        )
    return ft.ExpansionTile(
        title=ft.Text(translate("notification_rule_test_values", count=len(rows)), size=14),
        leading=ft.Icon(ft.Icons.DATA_OBJECT, size=20),
        controls=rows,
        expanded=False,
        tile_padding=ft.Padding.symmetric(horizontal=4),
        data=("captures",),
    )
