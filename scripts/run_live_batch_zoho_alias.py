from __future__ import annotations

import imaplib
import math
import os
import secrets
import string
import sys
import tempfile
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import firetest.legacy.register_legacy as legacy
import firetest.providers.readers.zoho_mail_reader as zoho_mail_reader
from firetest.runtime.registration_engine import RegistrationEngine, _capture_stage_output, _extract_stage_failure_reason

DEFAULT_TARGET_SUCCESS_COUNT = 200
DEFAULT_MAX_BATCH_WORKERS = 2
DEFAULT_BATCH_PROGRESS_HEARTBEAT_SECONDS = 30.0


@dataclass
class _AccountOutcome:
    idx: int
    email: str
    success: bool
    reason: str = ""


def _log(message: str) -> None:
    with legacy._print_lock:
        print(f"[live-batch-zoho-alias] {message}")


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


def _default_max_total_attempts(target_success_count: int) -> int:
    target = max(1, int(target_success_count or 0))
    return max(target, int(math.ceil(target * 1.3)))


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


def _batch_progress_heartbeat_seconds() -> float:
    raw = str(
        os.getenv(
            "BATCH_PROGRESS_HEARTBEAT_SECONDS",
            str(DEFAULT_BATCH_PROGRESS_HEARTBEAT_SECONDS),
        )
        or str(DEFAULT_BATCH_PROGRESS_HEARTBEAT_SECONDS)
    ).strip()
    try:
        return max(1.0, float(raw))
    except Exception:
        return DEFAULT_BATCH_PROGRESS_HEARTBEAT_SECONDS


def _run_single_alias_account(
    *,
    idx: int,
    total: int,
    proxy: str | None,
    output_file: str,
    base_email: str,
) -> _AccountOutcome:
    alias_email = _build_zoho_alias(base_email)
    _log(f"[{idx}/{total}] 生成别名并开始注册: {alias_email}")

    # ⚠️ 这里必须直接复用当前 RegistrationEngine / ProtocolRegistrar 的 step0 修复链路。
    # 不要在 Zoho Alias batch 里另写一套注册入口，否则很容易把 authorize/continue 的 403 问题重新带回来。
    engine = RegistrationEngine(
        idx=idx,
        total=total,
        proxy=proxy,
        output_file=output_file,
        mailbox_email=alias_email,
        provider="zoho_alias",
    )
    result = engine.run()
    active_email = str(result.email or alias_email).strip().lower()
    tag = active_email.split("@", 1)[0]

    if not result.success:
        return _AccountOutcome(
            idx=idx,
            email=active_email,
            success=False,
            reason=_normalize_reason(result.error_message, "注册失败"),
        )

    upload_ok, upload_reason = _upload_token_json_with_retry(result.token_json_path)
    if upload_ok:
        with legacy._print_lock:
            print(f"[{tag}]    ✅CPA 上传成功")
        return _AccountOutcome(idx=idx, email=active_email, success=True)

    normalized_reason = _normalize_reason(upload_reason, "CPA 上传失败")
    with legacy._print_lock:
        print(f"[{tag}]    ❌CPA 上传失败:{normalized_reason}")
    return _AccountOutcome(idx=idx, email=active_email, success=False, reason=normalized_reason)


def _print_progress(*, succeeded: int, failed: int, attempts_started: int, max_total_attempts: int) -> None:
    _log(
        f"当前进度 -> 已成功：{succeeded}  已失败：{failed}  已启动：{attempts_started}/{max_total_attempts}"
    )


def _print_realtime_progress(
    *,
    succeeded: int,
    failed: int,
    attempts_started: int,
    max_total_attempts: int,
    in_progress: int,
) -> None:
    _log(
        f"[实时进度] 已成功：{succeeded}  已失败：{failed}  "
        f"已启动：{attempts_started}/{max_total_attempts}  进行中：{in_progress}"
    )


def main() -> int:
    os.environ.setdefault("MAIL_READER_PROVIDER", "zoho")
    os.environ.setdefault("MAIL_READER_DEBUG", "1")
    os.environ.setdefault("REGISTRATION_DEBUG_LOGS", "1")
    os.environ.setdefault("COMPACT_LOGS", "1")

    zoho_email = str(os.getenv("ZOHO_EMAIL", "") or "").strip()
    zoho_auth_code = str(os.getenv("ZOHO_AUTH_CODE", "") or "").strip()
    if not zoho_email or not zoho_auth_code:
        _log("缺少 ZOHO_EMAIL / ZOHO_AUTH_CODE，无法执行 Zoho Alias direct batch")
        return 10

    target_success_count = max(1, int(os.getenv("TARGET_SUCCESS_COUNT", str(DEFAULT_TARGET_SUCCESS_COUNT)) or str(DEFAULT_TARGET_SUCCESS_COUNT)))
    max_total_attempts = max(
        target_success_count,
        int(os.getenv("MAX_TOTAL_ATTEMPTS", str(_default_max_total_attempts(target_success_count))) or str(_default_max_total_attempts(target_success_count))),
    )
    max_batch_workers = max(1, int(os.getenv("MAX_BATCH_WORKERS", str(DEFAULT_MAX_BATCH_WORKERS)) or str(DEFAULT_MAX_BATCH_WORKERS)))
    heartbeat_seconds = _batch_progress_heartbeat_seconds()
    proxy = str(os.getenv("PROXY", "") or "").strip() or None

    _log(
        "开始执行 Zoho Alias direct batch: "
        f"目标成功数: {target_success_count} 最大尝试数: {max_total_attempts} 并发: {max_batch_workers}"
    )

    probe_alias = _build_zoho_alias(zoho_email)
    try:
        _preflight_zoho_imap(probe_alias)
        _log("Zoho IMAP 预检成功")
    except Exception as error:
        _log(f"Zoho IMAP 预检失败: {error}")
        return 11

    output_file = Path(tempfile.gettempdir()) / f"firetest-live-batch-zoho-alias-{os.getpid()}.txt"
    output_file.unlink(missing_ok=True)

    attempts_started = 0
    succeeded = 0
    failed = 0
    futures: dict[Future[_AccountOutcome], int] = {}
    next_heartbeat_at = time.monotonic() + heartbeat_seconds

    try:
        with ThreadPoolExecutor(max_workers=max_batch_workers) as executor:
            while (attempts_started < max_total_attempts and succeeded < target_success_count) or futures:
                while (
                    attempts_started < max_total_attempts
                    and succeeded < target_success_count
                    and len(futures) < max_batch_workers
                ):
                    idx = attempts_started + 1
                    future = executor.submit(
                        _run_single_alias_account,
                        idx=idx,
                        total=max_total_attempts,
                        proxy=proxy,
                        output_file=str(output_file),
                        base_email=zoho_email,
                    )
                    futures[future] = idx
                    attempts_started += 1

                if not futures:
                    break

                timeout_seconds = max(0.0, next_heartbeat_at - time.monotonic())
                done, _ = wait(
                    tuple(futures.keys()),
                    timeout=timeout_seconds,
                    return_when=FIRST_COMPLETED,
                )
                if not done:
                    _print_realtime_progress(
                        succeeded=succeeded,
                        failed=failed,
                        attempts_started=attempts_started,
                        max_total_attempts=max_total_attempts,
                        in_progress=len(futures),
                    )
                    next_heartbeat_at = time.monotonic() + heartbeat_seconds
                    continue
                for future in done:
                    idx = futures.pop(future)
                    try:
                        outcome = future.result()
                    except Exception as error:
                        failed += 1
                        _log(f"[{idx}/{max_total_attempts}] 执行异常: {_normalize_reason(str(error), '执行异常')}")
                    else:
                        if outcome.success:
                            succeeded += 1
                        else:
                            failed += 1
                            _log(f"[{idx}/{max_total_attempts}] 失败: {outcome.reason}")
                    _print_progress(
                        succeeded=succeeded,
                        failed=failed,
                        attempts_started=attempts_started,
                        max_total_attempts=max_total_attempts,
                    )
                    next_heartbeat_at = time.monotonic() + heartbeat_seconds

        if succeeded >= target_success_count:
            _log(
                "Zoho Alias direct batch 已完成: "
                f"已成功：{succeeded}  已失败：{failed}  已启动：{attempts_started}/{max_total_attempts}"
            )
            return 0

        _log(
            "Zoho Alias direct batch 未达标: "
            f"目标成功数={target_success_count} 已成功={succeeded} 已失败={failed} 已启动={attempts_started}/{max_total_attempts}"
        )
        return 12
    finally:
        output_file.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
