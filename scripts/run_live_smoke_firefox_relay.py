from __future__ import annotations

import imaplib
import os
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import firetest.providers.firefox_relay_pool as firefox_relay
import firetest.legacy.register_legacy as legacy
import firetest.providers.readers.zoho_mail_reader as zoho_mail_reader
from firetest.runtime.registration_engine import RegistrationEngine, _capture_stage_output, _extract_stage_failure_reason


def _log(message: str) -> None:
    print(f"[live-smoke-firefox-relay] {message}")


def _relay_warmup_seconds() -> float:
    raw = str(os.getenv("FIREFOX_RELAY_WARMUP_SECONDS", "0") or "0").strip()
    try:
        return max(0.0, float(raw))
    except Exception:
        return 0.0


def _normalize_reason(reason: str, fallback: str = "未知错误") -> str:
    normalized = _extract_stage_failure_reason("", str(reason or fallback))
    return normalized or fallback


def _upload_token_json_with_retry(token_json_path: str) -> tuple[bool, str]:
    max_attempts = max(1, int(os.getenv("CPA_UPLOAD_MAX_ATTEMPTS", "3") or "3"))
    retry_seconds = float(os.getenv("CPA_UPLOAD_RETRY_SECONDS", "2") or "2")
    last_reason = "CPA 上传失败"

    for attempt in range(1, max_attempts + 1):
        with _capture_stage_output() as buffer:
            ok = legacy._upload_token_json(token_json_path)
        if ok:
            return True, ""
        last_reason = _extract_stage_failure_reason(buffer.getvalue(), "CPA 上传失败")
        if attempt < max_attempts:
            time.sleep(retry_seconds)
    return False, last_reason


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


def _ensure_firefox_relay_ready() -> None:
    accounts = firefox_relay.reload_accounts_from_env()
    firefox_relay.ensure_config()
    _log(f"Firefox Relay 账号池就绪: {len(accounts) or 1} 个账号")


def main() -> int:
    os.environ.setdefault("MAIL_READER_PROVIDER", "zoho")
    os.environ.setdefault("MAIL_READER_DEBUG", "1")
    os.environ.setdefault("REGISTRATION_DEBUG_LOGS", "1")
    os.environ.setdefault("COMPACT_LOGS", "0")

    zoho_email = str(os.getenv("ZOHO_EMAIL", "") or "").strip()
    zoho_auth_code = str(os.getenv("ZOHO_AUTH_CODE", "") or "").strip()
    if not zoho_email or not zoho_auth_code:
        _log("缺少 ZOHO_EMAIL / ZOHO_AUTH_CODE，无法执行 Firefox Relay smoke")
        return 10

    try:
        _ensure_firefox_relay_ready()
    except Exception as error:
        _log(f"Firefox Relay 配置无效: {error}")
        return 13

    try:
        _preflight_zoho_imap("firefox-relay-smoke@mozmail.com")
        _log("Zoho IMAP 预检成功")
    except Exception as error:
        _log(f"Zoho IMAP 预检失败: {error}")
        return 11

    created_email = ""
    output_file = Path(tempfile.gettempdir()) / f"firetest-live-smoke-firefox-relay-{os.getpid()}.txt"
    output_file.unlink(missing_ok=True)
    try:
        try:
            created_email = str(firefox_relay.create_address() or "").strip().lower()
        except Exception as error:
            _log(f"Firefox Relay 地址创建失败: {error}")
            return 14
        if not created_email:
            _log("Firefox Relay 地址创建失败: 返回空地址")
            return 14

        _log(
            "Firefox Relay 地址创建成功: "
            f"email={created_email} account={firefox_relay.get_active_account_name() or '-'}"
        )
        warmup_seconds = _relay_warmup_seconds()
        if warmup_seconds > 0:
            _log(f"Firefox Relay 地址预热中: {created_email} wait={warmup_seconds:.1f}s")
            time.sleep(warmup_seconds)

        engine = RegistrationEngine(
            idx=1,
            total=1,
            proxy=str(os.getenv("PROXY", "") or "").strip() or None,
            output_file=str(output_file),
            mailbox_email=created_email,
            provider="firefox_relay",
        )
        _log("开始执行 Firefox Relay 单账号 smoke")
        result = engine.run()
        if not result.success:
            _log(f"Firefox Relay smoke 失败: {result.error_message or '未知错误'}")
            return 12

        upload_ok, upload_reason = _upload_token_json_with_retry(result.token_json_path)
        if not upload_ok:
            _log(f"❌CPA 上传失败: {_normalize_reason(upload_reason, 'CPA 上传失败')}")
            return 15

        _log("✅CPA 上传成功")
        _log(
            "Firefox Relay smoke 成功: "
            f"email={result.email or created_email} oauth_ok={result.oauth_ok} token_json={result.token_json_path or '-'}"
        )
        return 0
    finally:
        output_file.unlink(missing_ok=True)
        if created_email:
            try:
                firefox_relay.delete_address(created_email)
                _log(f"Firefox Relay 地址已删除: {created_email}")
            except Exception as error:
                _log(f"Firefox Relay 地址删除失败: {error}")


if __name__ == "__main__":
    raise SystemExit(main())
