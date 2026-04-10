from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from firetest.paths import PROJECT_ROOT

DEFAULT_DUCK_USE_LIST_FILE = PROJECT_ROOT / "duck_use_list.txt"
DEFAULT_PRODUCER_STATE_FILE = PROJECT_ROOT / "producer_state.json"


def _timestamp() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def list_used_duck_emails(use_list_file: Path = DEFAULT_DUCK_USE_LIST_FILE) -> list[str]:
    path = Path(use_list_file)
    if not path.exists():
        return []
    return sorted(
        {
            line.strip().lower()
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        }
    )


def is_used_duck_email(email: str, use_list_file: Path = DEFAULT_DUCK_USE_LIST_FILE) -> bool:
    normalized = str(email or "").strip().lower()
    return bool(normalized and normalized in set(list_used_duck_emails(use_list_file=use_list_file)))


def add_used_duck_email(email: str, use_list_file: Path = DEFAULT_DUCK_USE_LIST_FILE) -> bool:
    normalized = str(email or "").strip().lower()
    if not normalized or not normalized.endswith("@duck.com"):
        return False

    existing = list_used_duck_emails(use_list_file=use_list_file)
    if normalized in existing:
        return False

    updated = sorted(existing + [normalized])
    path = Path(use_list_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(updated) + "\n", encoding="utf-8")
    return True


def load_producer_state(state_file: Path = DEFAULT_PRODUCER_STATE_FILE) -> dict:
    path = Path(state_file)
    if not path.exists():
        return {
            "active_source": "duck",
            "relay_exhausted": True,
            "duck_exhausted": False,
            "producer_exit_reason": "",
            "updated_at": _timestamp(),
        }

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        data = {}

    if not isinstance(data, dict):
        data = {}

    default = {
        "active_source": "duck",
        "relay_exhausted": True,
        "duck_exhausted": False,
        "producer_exit_reason": "",
        "updated_at": _timestamp(),
    }
    default.update(data)
    if str(default.get("active_source") or "").strip().lower() == "relay":
        default["active_source"] = "duck"
        default["relay_exhausted"] = True
    return default


def save_producer_state(state: dict, state_file: Path = DEFAULT_PRODUCER_STATE_FILE) -> dict:
    payload = dict(load_producer_state(state_file=state_file))
    payload.update(dict(state or {}))
    payload["updated_at"] = _timestamp()

    path = Path(state_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return payload


def mark_relay_exhausted(state_file: Path = DEFAULT_PRODUCER_STATE_FILE) -> dict:
    return save_producer_state(
        {
            "active_source": "duck",
            "relay_exhausted": True,
            "producer_exit_reason": "relay_exhausted",
        },
        state_file=state_file,
    )


def mark_duck_exhausted(reason: str, state_file: Path = DEFAULT_PRODUCER_STATE_FILE) -> dict:
    return save_producer_state(
        {
            "active_source": "done",
            "duck_exhausted": True,
            "producer_exit_reason": str(reason or "duck_exhausted"),
        },
        state_file=state_file,
    )
