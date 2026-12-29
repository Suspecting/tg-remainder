"""Strictly <=64-byte ASCII callback_data encoder/decoder for Telegram inline buttons."""

from __future__ import annotations

from dataclasses import dataclass

MAX_CALLBACK_BYTES = 64

_VALID_EXT_MODES = frozenset({"c", "t", "o"})
_VALID_FILTERS = frozenset({"ex3", "exp", "tod", "all"})


@dataclass(frozen=True, slots=True)
class ParsedCallback:
    action: str
    args: tuple[str, ...] = ()


def _check_len(data: str) -> str:
    encoded = data.encode("utf-8")
    if not data.isascii():
        raise ValueError(f"Callback data must be ASCII: {data!r}")
    if len(encoded) > MAX_CALLBACK_BYTES:
        raise ValueError(
            f"Callback data exceeds Telegram 64-byte limit ({len(encoded)} bytes): {data!r}"
        )
    return data


def cb_extend(sub_id: int, plan_id: int, version: int, mode: str = "c") -> str:
    if mode not in _VALID_EXT_MODES:
        raise ValueError(f"Invalid extend mode: {mode!r}")
    return _check_len(f"ex:{sub_id}:{plan_id}:{version}:{mode}")


def cb_extend_base_prompt(sub_id: int, plan_id: int, version: int) -> str:
    return _check_len(f"eb:{sub_id}:{plan_id}:{version}")


def cb_custom_extend(sub_id: int, version: int) -> str:
    return _check_len(f"cm:{sub_id}:{version}")


def cb_undo_prompt(payment_id: int) -> str:
    return _check_len(f"un:{payment_id}")


def cb_undo_confirm(payment_id: int) -> str:
    return _check_len(f"uc:{payment_id}")


def cb_snooze(sub_id: int, days: int) -> str:
    return _check_len(f"sn:{sub_id}:{days}")


def cb_copy(sub_id: int) -> str:
    return _check_len(f"cp:{sub_id}")


def cb_view(sub_id: int) -> str:
    return _check_len(f"vw:{sub_id}")


def cb_pause_prompt(sub_id: int, version: int) -> str:
    return _check_len(f"pa:{sub_id}:{version}")


def cb_pause_confirm(sub_id: int, version: int) -> str:
    return _check_len(f"pc:{sub_id}:{version}")


def cb_resume(sub_id: int, version: int) -> str:
    return _check_len(f"rs:{sub_id}:{version}")


def cb_list(filter_key: str, page: int) -> str:
    if filter_key not in _VALID_FILTERS:
        raise ValueError(f"Invalid list filter: {filter_key!r}")
    return _check_len(f"ls:{filter_key}:{max(1, page)}")


def cb_noop() -> str:
    return "noop"


def cb_home() -> str:
    return "home"


def parse_callback(raw: str | None) -> ParsedCallback:
    """Parse and validate incoming Telegram callback_data."""
    if not raw or not raw.isascii() or len(raw.encode("utf-8")) > MAX_CALLBACK_BYTES:
        return ParsedCallback(action="invalid")
    if raw == "noop":
        return ParsedCallback(action="noop")
    if raw == "home":
        return ParsedCallback(action="home")
    parts = raw.split(":")
    action = parts[0]
    args = tuple(parts[1:])

    def _is_pos_int(val: str) -> bool:
        return val.isdigit() and int(val) > 0

    valid = (
        (
            action == "ex"
            and len(args) == 4
            and all(_is_pos_int(a) for a in args[:3])
            and args[3] in _VALID_EXT_MODES
        )
        or (action == "eb" and len(args) == 3 and all(_is_pos_int(a) for a in args))
        or (
            action in {"cm", "pa", "pc", "rs"}
            and len(args) == 2
            and all(_is_pos_int(a) for a in args)
        )
        or (action in {"un", "uc", "cp", "vw"} and len(args) == 1 and _is_pos_int(args[0]))
        or (
            action == "sn"
            and len(args) == 2
            and _is_pos_int(args[0])
            and args[1].isdigit()
            and 1 <= int(args[1]) <= 30
        )
        or (
            action == "ls"
            and len(args) == 2
            and args[0] in _VALID_FILTERS
            and _is_pos_int(args[1])
        )
    )
    if not valid:
        return ParsedCallback(action="invalid")
    return ParsedCallback(action=action, args=args)
