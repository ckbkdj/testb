from __future__ import annotations

import imaplib
import os
import secrets
import string
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from firetest.runtime.registration_engine import RegistrationEngine
import firetest.providers.readers.zoho_mail_reader as zoho_mail_reader


def _log(message: str) -> None:
    print(f"[live-smoke-zoho-alias] {message}")


def _random_suffix(length: int = 7) -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(max(1, int(length or 7))))


def _build_zoho_alias(base_email: str) -> str:
    normalized = str(base_email or "").strip().lower()
    if "@" not in normalized:
        raise ValueError("ZOHO_EMAIL 格式无效")
    local_part, domain = normalized.split("@", 1)
    alias_root = local_part.split("+", 1)[0].strip()
    if not alias_root or not domain.strip():
        raise ValueError("ZOHO_EMAIL 格式无效")
    return f"{alias_root}+{_random_suffix()}@{domain.strip()}"


def _preflight_zoho_imap(target_email: str) -> None:
    config = zoho_mail_reader.load_config(require_target_to=False)
    _log(
        "准备连接 Zoho IMAP: "
        f"server={config.imap_server} port={config.imap_port} folder={config.folder} target={target_email}"
    )
    with imaplib.IMAP4_SSL(config.imap_server, config.imap_port) as client:
        login_status, _ = client.login(config.email, config.auth_code)
        if login_status != "OK":
            raise RuntimeError("Zoho IMAP 登录失败")
        _log("Zoho IMAP 登录成功")
        select_status, _ = client.select(config.folder)
        if select_status != "OK":
            raise RuntimeError(f"Zoho IMAP 选择邮箱文件夹失败: {config.folder}")
        _log(f"Zoho IMAP 邮箱文件夹选择成功: {config.folder}")


def main() -> int:
    os.environ.setdefault("MAIL_READER_PROVIDER", "zoho")
    os.environ.setdefault("MAIL_READER_DEBUG", "1")
    os.environ.setdefault("REGISTRATION_DEBUG_LOGS", "1")
    os.environ.setdefault("COMPACT_LOGS", "0")

    zoho_email = str(os.getenv("ZOHO_EMAIL", "") or "").strip()
    zoho_auth_code = str(os.getenv("ZOHO_AUTH_CODE", "") or "").strip()
    if not zoho_email or not zoho_auth_code:
        _log("缺少 ZOHO_EMAIL / ZOHO_AUTH_CODE，无法执行 Zoho Alias smoke")
        return 10

    alias_email = _build_zoho_alias(zoho_email)
    _log(f"别名邮箱生成成功: {alias_email}")

    try:
        _preflight_zoho_imap(alias_email)
        _log("Zoho IMAP 预检成功")
    except Exception as error:
        _log(f"Zoho IMAP 预检失败: {error}")
        return 11

    output_file = Path(tempfile.gettempdir()) / f"firetest-live-smoke-zoho-alias-{os.getpid()}.txt"
    output_file.unlink(missing_ok=True)
    try:
        engine = RegistrationEngine(
            idx=1,
            total=1,
            proxy=str(os.getenv("PROXY", "") or "").strip() or None,
            output_file=str(output_file),
            mailbox_email=alias_email,
            provider="zoho_alias",
        )
        _log("开始执行 Zoho Alias 单账号 smoke")
        result = engine.run()
        if result.success:
            _log(
                "Zoho Alias smoke 成功: "
                f"email={result.email} oauth_ok={result.oauth_ok} token_json={result.token_json_path or '-'}"
            )
            return 0
        _log(f"Zoho Alias smoke 失败: {result.error_message or '未知错误'}")
        return 12
    finally:
        output_file.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
