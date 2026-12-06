from app.ui.notification_text import compact_notification_text


def test_compact_notification_text_drops_blank_lines() -> None:
    assert (
        compact_notification_text("Reference 729\n\nSum 299 EUR\n") == "Reference 729\nSum 299 EUR"
    )
    assert compact_notification_text("  Example Bank online  ") == "Example Bank online"
    assert compact_notification_text(" Example Bank online \n\n Purchase done ") == (
        "Example Bank online\nPurchase done"
    )


def test_compact_notification_text_handles_empty_input() -> None:
    assert compact_notification_text(None) == ""
    assert compact_notification_text("") == ""
    assert compact_notification_text("\n\n  \n") == ""
