from app.ui.notification_text import compact_notification_text


def test_compact_notification_text_drops_blank_lines() -> None:
    assert compact_notification_text("Dovidka 729\n\nSuma 299 UAH\n") == "Dovidka 729\nSuma 299 UAH"
    assert compact_notification_text("  UKRSIB online  ") == "UKRSIB online"
    assert compact_notification_text(" UKRSIB online \n\n Purchase done ") == (
        "UKRSIB online\nPurchase done"
    )


def test_compact_notification_text_handles_empty_input() -> None:
    assert compact_notification_text(None) == ""
    assert compact_notification_text("") == ""
    assert compact_notification_text("\n\n  \n") == ""
