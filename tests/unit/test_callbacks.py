"""Unit tests guaranteeing every Telegram callback_data stays ASCII and <= 64 bytes."""

from __future__ import annotations

import pytest

from app.bot.callbacks import (
    MAX_CALLBACK_BYTES,
    cb_copy,
    cb_custom_extend,
    cb_extend,
    cb_extend_base_prompt,
    cb_home,
    cb_list,
    cb_noop,
    cb_pause_confirm,
    cb_pause_prompt,
    cb_resume,
    cb_snooze,
    cb_undo_confirm,
    cb_undo_prompt,
    cb_view,
    parse_callback,
)


def test_callback_round_trips_and_max_length() -> None:
    big = 9_999_999_999  # 10-digit IDs
    cases = [
        cb_extend(big, big, big, "c"),
        cb_extend(big, big, big, "t"),
        cb_extend(big, big, big, "o"),
        cb_extend_base_prompt(big, big, big),
        cb_custom_extend(big, big),
        cb_undo_prompt(big),
        cb_undo_confirm(big),
        cb_snooze(big, 30),
        cb_copy(big),
        cb_view(big),
        cb_pause_prompt(big, big),
        cb_pause_confirm(big, big),
        cb_resume(big, big),
        cb_list("ex3", 99999),
        cb_noop(),
        cb_home(),
    ]
    for payload in cases:
        assert payload.isascii()
        assert len(payload.encode("utf-8")) <= MAX_CALLBACK_BYTES
        parsed = parse_callback(payload)
        assert parsed.action != "invalid"


def test_invalid_callbacks_rejected() -> None:
    for bad in [None, "", "x" * 65, "ex:0:1:1:c", "ex:1:1:1:z", "ls:bad:1", "sn:1:0", "sn:1:31"]:
        assert parse_callback(bad).action == "invalid"
    with pytest.raises(ValueError):
        cb_extend(1, 1, 1, "bad")
    with pytest.raises(ValueError):
        cb_list("unknown", 1)
