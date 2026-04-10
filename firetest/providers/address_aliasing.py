from __future__ import annotations

import json
import os
import secrets
import string

GMAIL_DOMAINS = {"gmail.com", "googlemail.com"}


def random_alias_suffix(length: int = 7) -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(max(1, int(length or 7))))


def _normalize_base_email(base_email: str) -> str:
    normalized = str(base_email or "").strip().lower()
    if "@" not in normalized:
        raise ValueError(f"邮箱格式无效: {base_email}")
    local_part, domain = normalized.split("@", 1)
    if not local_part.strip() or not domain.strip():
        raise ValueError(f"邮箱格式无效: {base_email}")
    return normalized


def load_tag_email_list(raw: str | None = None, *, env_name: str = "TAG_EMAIL_LIST") -> list[str]:
    source = str(raw if raw is not None else os.getenv(env_name, "")).strip()
    if not source:
        raise ValueError(f"缺少 {env_name} 配置")

    try:
        payload = json.loads(source)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{env_name} 必须是 JSON 数组字符串") from exc

    if not isinstance(payload, list) or not payload:
        raise ValueError(f"{env_name} 必须是非空 JSON 数组")

    normalized_emails: list[str] = []
    for item in payload:
        normalized_emails.append(_normalize_base_email(str(item)))
    return normalized_emails


def select_base_email(base_emails: list[str], attempt_index: int) -> str:
    if not base_emails:
        raise ValueError("base_emails 不能为空")
    normalized_attempt = max(1, int(attempt_index or 1))
    return base_emails[(normalized_attempt - 1) % len(base_emails)]


def _build_alias_root(local_part: str, domain: str) -> str:
    alias_root = local_part.split("+", 1)[0].strip()
    if domain not in GMAIL_DOMAINS or "." in alias_root or len(alias_root) < 2:
        return alias_root

    split_at = max(1, min(len(alias_root) - 1, (len(alias_root) + 1) // 2))
    return f"{alias_root[:split_at]}.{alias_root[split_at:]}"


def build_tag_alias(base_email: str, *, tag: str = "", suffix_length: int = 7) -> str:
    normalized = _normalize_base_email(base_email)
    local_part, domain = normalized.split("@", 1)
    alias_root = _build_alias_root(local_part, domain)
    suffix = str(tag or "").strip().lower() or random_alias_suffix(suffix_length)
    if not suffix:
        raise ValueError("tag 不能为空")
    return f"{alias_root}+{suffix}@{domain}"
