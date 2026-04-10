import io
import os
import re
import sys
import threading
import time
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import dataclass
from typing import Optional

import firetest.legacy.register_legacy as legacy
from firetest.support.compact_console import (
    append_debug_log,
    capture_current_thread_output,
    compact_console_contract_active,
)

from .mailbox_services import build_mailbox_service, get_provider_candidates


_KNOWN_ERROR_CODES = frozenset({
    "registration_disallowed",
    "unsupported_email",
    "user_already_exists",
})

_FAILURE_REASON_MARKERS = (
    "❌",
    "失败",
    "错误",
    "exception",
    "traceback",
    "timeout",
    "超时",
    "未能",
    "未获取",
    "missing",
)
_DIAGNOSTIC_REASON_MARKERS = (
    "warning_banner",
    "add-phone",
    "session endpoint",
    "未能直接获取 token",
    "回退 fresh login",
    "回退浏览器辅助登录",
    "未获得 login_session",
    "login_session: ❌",
    "login_session: n",
    "浏览器兜底失败",
    "browser bootstrap failed",
)
_GENERIC_FAILURE_FRAGMENTS = (
    "oauth token 获取失败",
    "oauth 授权失败",
    "注册失败",
    "获取失败",
    "未知错误",
    "重试次数耗尽",
)
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
EMAIL_OTP_RESEND_INTERVAL_SECONDS = max(
    1,
    int(os.getenv("EMAIL_OTP_RESEND_INTERVAL_SECONDS", "15") or "15"),
)
REGISTRATION_EMAIL_OTP_TIMEOUT_SECONDS = max(
    1,
    int(os.getenv("REGISTRATION_EMAIL_OTP_TIMEOUT_SECONDS", "120") or "120"),
)

# ⚠️ 勿随意移除此锁。
# GitHub Actions live batch 实测中，多个独立消费者若同时执行
# 1) Playwright sentinel 预取
# 2) ProtocolRegistrar.step0_init_oauth_session()
# 会把 auth.openai.com 同时打进 Cloudflare challenge，随后在
# /api/accounts/authorize/continue 统一返回 403（Just a moment...）。
#
# 这里串行化的只是“最脆弱的入口阶段”，不是共用 session：
# - 每个消费者依然会独立创建 ChatGPTRegister / ProtocolRegistrar / HTTP session
# - 只是不允许多个消费者同时撞步骤0入口
# 后续注册、收码、OAuth 保持各自独立执行。
_REGISTRATION_STEP0_GATE = threading.Lock()


def _wait_for_registration_otp_with_resend(
    *,
    otp_fetcher,
    resend_otp,
    total_timeout_seconds: int = REGISTRATION_EMAIL_OTP_TIMEOUT_SECONDS,
    resend_interval_seconds: int = EMAIL_OTP_RESEND_INTERVAL_SECONDS,
) -> str | None:
    deadline = time.time() + max(1, int(total_timeout_seconds or REGISTRATION_EMAIL_OTP_TIMEOUT_SECONDS))
    resend_interval = max(1, int(resend_interval_seconds or EMAIL_OTP_RESEND_INTERVAL_SECONDS))

    while time.time() < deadline:
        remaining = max(1, int(deadline - time.time()))
        fetch_timeout = min(resend_interval, remaining)
        code = otp_fetcher(fetch_timeout)
        if code:
            return code
        remaining_after_fetch = max(0, int(deadline - time.time()))
        if remaining_after_fetch <= 0:
            break
        print(f"[注册OTP] {fetch_timeout}s 未到件，重发验证码...")
        resend_otp()

    return None


def _extract_error_code(message: str) -> str:
    msg = str(message or "").lower()
    for code in _KNOWN_ERROR_CODES:
        if code in msg:
            return code
    return ""


def _sanitize_log_line(line: str) -> str:
    text = _ANSI_ESCAPE_RE.sub("", str(line or "")).strip()
    if not text:
        return ""
    if text.startswith("进度:"):
        return ""
    if set(text) <= {"=", "#", "-", " "}:
        return ""
    return text


def _is_reason_candidate(line: str) -> bool:
    lowered = line.lower()
    return any(marker in lowered for marker in _FAILURE_REASON_MARKERS) or any(
        marker in lowered for marker in _DIAGNOSTIC_REASON_MARKERS
    )


def _score_reason_candidate(line: str) -> int:
    lowered = line.lower()
    score = 0
    if any(marker in lowered for marker in _FAILURE_REASON_MARKERS):
        score += 40
    if any(marker in lowered for marker in _DIAGNOSTIC_REASON_MARKERS):
        score += 25
    if ":" in line or "：" in line:
        score += 8
    if re.search(r"\b\d{3}\b", line):
        score += 5
    if "http" in lowered or "https" in lowered:
        score += 4
    if "邮箱提交失败" in line:
        score += 60
    if "authorize/continue" in lowered:
        score += 20
    if "oauth2/auth 后 login_session" in lowered:
        score -= 35
    if any(fragment in lowered for fragment in _GENERIC_FAILURE_FRAGMENTS):
        score -= 20
    if "重试次数耗尽" in lowered:
        score -= 10
    score += min(len(line), 120) // 24
    return score


def _extract_stage_failure_reason(output: str, fallback: str = "") -> str:
    candidates: list[str] = []
    for raw_line in str(output or "").splitlines():
        line = _sanitize_log_line(raw_line)
        if not line:
            continue
        if _is_reason_candidate(line):
            candidates.append(line)

    if candidates:
        chosen = max(
            enumerate(candidates),
            key=lambda item: (_score_reason_candidate(item[1]), item[0]),
        )[1]
    else:
        chosen = _sanitize_log_line(fallback)
    chosen = chosen or str(fallback or "").strip() or "未知错误"
    chosen = re.sub(r"^(?:\[[^\]]+\]\s*)+", "", chosen).strip()
    chosen = re.sub(r"^[❌⚠️]+\s*", "", chosen).strip()
    chosen = re.sub(
        r"^(?:注册失败|获取失败|login_session 未获取|OAuth Token 获取失败|Oauth token 获取失败|CPA 上传失败)\s*:\s*",
        "",
        chosen,
        flags=re.IGNORECASE,
    ).strip()
    return chosen or "未知错误"


def _env_flag(name: str, default: bool = False) -> bool:
    raw = str(os.getenv(name, "") or "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "y", "on"}


@contextmanager
def _serialized_registration_step0():
    with _REGISTRATION_STEP0_GATE:
        yield


@contextmanager
def _capture_stage_output():
    buffer = io.StringIO()
    compact_logs = _env_flag(
        "COMPACT_LOGS",
        default=bool(str(os.getenv("GITHUB_ACTIONS", "")).strip() or str(os.getenv("CI", "")).strip()),
    )

    if compact_logs and compact_console_contract_active():
        try:
            with capture_current_thread_output(buffer):
                yield buffer
        finally:
            append_debug_log(buffer.getvalue())
        return

    if compact_logs:
        try:
            with redirect_stdout(buffer), redirect_stderr(buffer):
                yield buffer
        finally:
            append_debug_log(buffer.getvalue())
        return

    class _Tee(io.TextIOBase):
        def __init__(self, primary, secondary):
            self._primary = primary
            self._secondary = secondary

        def write(self, data):
            self._secondary.write(data)
            return self._primary.write(data)

        def flush(self):
            self._secondary.flush()
            self._primary.flush()

    tee_stdout = _Tee(buffer, sys.stdout)
    tee_stderr = _Tee(buffer, sys.stderr)
    try:
        with redirect_stdout(tee_stdout), redirect_stderr(tee_stderr):
            yield buffer
    finally:
        append_debug_log(buffer.getvalue())


def _print_stage_status(tag: str, stage: str, ok: bool, success_text: str, failure_text: str, reason: str = "") -> None:
    del stage
    prefix = f"[{tag}]    " if tag else ""
    if ok:
        message = f"{prefix}✅{success_text}"
    else:
        detail = f":{reason}" if reason else ""
        message = f"{prefix}❌{failure_text}{detail}"
    with legacy._print_lock:
        print(message)


class LoginSessionAcquisitionError(Exception):
    """注册阶段在获取 login_session 时失败。"""


@dataclass
class RegistrationResult:
    idx: int
    success: bool
    provider: str
    email: str = ""
    email_password: str = ""
    chatgpt_password: str = ""
    oauth_ok: bool = False
    error_message: str = ""
    error_code: str = ""
    token_json_path: str = ""


def _token_json_path(email: str) -> str:
    base_dir = os.path.dirname(os.path.abspath(legacy.__file__))
    token_dir = legacy.TOKEN_JSON_DIR
    if not os.path.isabs(token_dir):
        token_dir = os.path.join(base_dir, token_dir)
    return os.path.join(token_dir, f"{email}.json")


class RegistrationEngine:
    """Single-account registration engine using protocol_keygen (codex oauth loop)."""

    def __init__(
        self,
        idx: int,
        total: int,
        proxy: Optional[str],
        output_file: str,
        mailbox_email: str = "",
        provider: Optional[str] = None,
    ):
        self.idx = idx
        self.total = total
        self.proxy = proxy
        self.output_file = output_file
        self.mailbox_email = str(mailbox_email or "").strip().lower()
        self.provider = str(provider or "").strip().lower() or None

    def _append_result(self, mailbox, chatgpt_password: str, oauth_ok: bool) -> None:
        with legacy._file_lock:
            with open(self.output_file, "a", encoding="utf-8") as out:
                line = f"{mailbox.email}----{chatgpt_password}"
                if mailbox.password:
                    line += f"----{mailbox.password}"
                line += f"----oauth={'ok' if oauth_ok else 'fail'}\n"
                out.write(line)

    def _create_mailbox_with_fallback(self, register_client, provider: str):
        candidates = get_provider_candidates(provider)
        last_error = None

        for index, candidate in enumerate(candidates):
            mailbox_service = build_mailbox_service(register_client, candidate)
            try:
                with _capture_stage_output():
                    mailbox = mailbox_service.create_mailbox()
                return mailbox_service, mailbox, candidate
            except Exception as error:
                last_error = error
                if index >= len(candidates) - 1:
                    raise

        if last_error:
            raise last_error
        raise RuntimeError("未找到可用邮箱服务")

    def run(self) -> RegistrationResult:
        provider = self.provider or legacy.MAIL_PROVIDER
        _email_on_failure = ""
        account_tag = (self.mailbox_email.split("@", 1)[0] if self.mailbox_email else "") or str(self.idx)
        stage_outcomes: dict[str, Optional[bool]] = {
            "login_session": None,
            "registration": None,
            "oauth": None,
        }
        debug_trace_enabled = bool(str(os.getenv("DEBUG_LOG_FILE", "") or "").strip()) or _env_flag(
            "REGISTRATION_DEBUG_LOGS",
            default=False,
        )

        def _stage_status(
            stage_key: str,
            stage_name: str,
            ok: bool,
            success_text: str,
            failure_text: str,
            reason: str = "",
        ) -> None:
            if stage_outcomes[stage_key] is not None:
                return
            stage_outcomes[stage_key] = bool(ok)
            _print_stage_status(account_tag, stage_name, ok, success_text, failure_text, reason)

        def _registrar_has_login_session(registrar_obj) -> bool:
            cookies = getattr(getattr(registrar_obj, "session", None), "cookies", None)
            if cookies is None:
                return False
            try:
                return "login_session" in cookies
            except Exception:
                return bool(getattr(cookies, "get", lambda *_args, **_kwargs: None)("login_session"))

        def _debug_trace(topic: str, message: str, *, capture: bool = False) -> None:
            if not debug_trace_enabled:
                return
            line = f"[{account_tag}] [{topic}] {message}"
            if capture or compact_console_contract_active():
                with legacy._print_lock:
                    print(line)
                return
            append_debug_log(line)

        try:
            register_client = legacy.ChatGPTRegister(proxy=self.proxy, tag=f"{self.idx}")
            if provider == "firefox_relay" and self.mailbox_email:
                register_client._preset_firefox_relay_address = self.mailbox_email
            elif provider == "duckmail" and self.mailbox_email:
                register_client._preset_duck_address = self.mailbox_email
            elif provider == "zoho_alias" and self.mailbox_email:
                register_client._preset_zoho_alias_address = self.mailbox_email
            mailbox_service, mailbox, effective_provider = self._create_mailbox_with_fallback(
                register_client, provider
            )
            _email_on_failure = mailbox.email
            register_client.tag = mailbox.email.split("@")[0]
            account_tag = register_client.tag or str(self.idx)

            chatgpt_password = legacy._generate_password()
            name = legacy._random_name()
            birthdate = legacy._random_birthdate()

            # ===== 使用 protocol_keygen 的纯 HTTP 注册流程 =====
            from firetest.auth.protocol_keygen import (
                ProtocolRegistrar, perform_codex_oauth_login_http,
                save_account, PROXY, COMMON_HEADERS,
            )
            try:
                from firetest.browser.sentinel_browser import get_all_sentinel_tokens, set_browser_log_prefix
            except ImportError:
                from firetest.browser.sentinel_browser import get_all_sentinel_tokens

                def set_browser_log_prefix(prefix: str = "") -> None:
                    del prefix

            registration_otp_fetcher = lambda timeout: mailbox_service.wait_for_verification_code(timeout, stage="register")
            oauth_otp_fetcher = lambda timeout: mailbox_service.wait_for_verification_code(timeout, stage="oauth")
            login_session_output = io.StringIO()
            login_session_acquired = False
            try:
                with _serialized_registration_step0():
                    with _capture_stage_output() as login_session_output:
                        _debug_trace("步骤0调试", "开始执行敏感入口：sentinel 预取 + step0 OAuth 会话初始化", capture=True)
                        set_browser_log_prefix(f"[{account_tag}] ")
                        try:
                            # 步骤0 只预取后续真正稳定复用的 flow。
                            # username_password_create 交给步骤2现场 fresh HTTP 生成，
                            # 避免再把注册步骤改回“浏览器预取 token + fallback”链路。
                            browser_tokens = get_all_sentinel_tokens(
                                flows=[
                                    "authorize_continue",
                                    "email_otp_validate",
                                    "password_verify",
                                    "oauth_create_account",
                                ],
                                proxy=PROXY if PROXY else None,
                                user_agent=COMMON_HEADERS.get("user-agent", ""),
                            )
                        finally:
                            set_browser_log_prefix("")
                        registrar = ProtocolRegistrar(browser_tokens=browser_tokens, tag=account_tag)

                        try:
                            login_session_ok = registrar.step0_init_oauth_session(mailbox.email)
                            login_session_acquired = _registrar_has_login_session(registrar)
                        except Exception as error:
                            raise LoginSessionAcquisitionError(str(error)) from error
                        _debug_trace(
                            "步骤0调试",
                            f"步骤0完成: login_session_ok={bool(login_session_ok)} "
                            f"login_session_acquired={bool(login_session_acquired)}",
                            capture=True,
                        )
            except LoginSessionAcquisitionError as error:
                reason = _extract_stage_failure_reason(login_session_output.getvalue(), str(error))
                _stage_status("login_session", "login_session", False, "login_session 已获取", "login_session 未获取", reason)
                _stage_status("registration", "仅注册", False, "注册成功", "注册失败", reason)
                _stage_status("oauth", "Oauth获取token", False, "Oauth token 获取成功", "Oauth token 获取失败", "注册未成功")
                return RegistrationResult(
                    idx=self.idx,
                    success=False,
                    provider=effective_provider if 'effective_provider' in locals() else provider,
                    email=_email_on_failure,
                    error_message=reason,
                    error_code=_extract_error_code(reason),
                )
            except Exception as error:
                reason = _extract_stage_failure_reason(login_session_output.getvalue(), str(error))
                _stage_status("login_session", "login_session", False, "login_session 已获取", "login_session 未获取", reason)
                _stage_status("registration", "仅注册", False, "注册成功", "注册失败", reason)
                _stage_status("oauth", "Oauth获取token", False, "Oauth token 获取成功", "Oauth token 获取失败", "注册未成功")
                return RegistrationResult(
                    idx=self.idx,
                    success=False,
                    provider=effective_provider if 'effective_provider' in locals() else provider,
                    email=_email_on_failure,
                    error_message=reason,
                    error_code=_extract_error_code(reason),
                )

            if login_session_acquired:
                _stage_status("login_session", "login_session", True, "login_session 已获取", "login_session 未获取")

            if not login_session_ok:
                fallback_reason = "邮箱提交失败" if login_session_acquired else "未获得 login_session"
                reason = _extract_stage_failure_reason(login_session_output.getvalue(), fallback_reason)
                if not login_session_acquired:
                    _stage_status("login_session", "login_session", False, "login_session 已获取", "login_session 未获取", reason)
                _stage_status("registration", "仅注册", False, "注册成功", "注册失败", reason)
                _stage_status("oauth", "Oauth获取token", False, "Oauth token 获取成功", "Oauth token 获取失败", "注册未成功")
                return RegistrationResult(
                    idx=self.idx,
                    success=False,
                    provider=effective_provider if 'effective_provider' in locals() else provider,
                    email=_email_on_failure,
                    error_message=reason,
                    error_code=_extract_error_code(reason),
                )

            _stage_status("login_session", "login_session", True, "login_session 已获取", "login_session 未获取")

            registration_output = io.StringIO()
            try:
                with _capture_stage_output() as registration_output:
                    time.sleep(1)

                    _debug_trace("注册调试", "开始步骤2: 提交注册用户名密码", capture=True)
                    register_ok = registrar.step2_register_user(mailbox.email, chatgpt_password)
                    if not register_ok:
                        _debug_trace("注册调试", "步骤2结果: step2_register_user -> False", capture=True)
                        raise Exception("步骤2 注册用户失败")
                    _debug_trace("注册调试", "步骤2完成: step2_register_user -> True", capture=True)

                    time.sleep(1)

                    _debug_trace("注册调试", "开始步骤3: 发送注册验证码", capture=True)
                    registrar.step3_send_otp()
                    _debug_trace("注册调试", "步骤3完成: 已触发验证码发送，开始等待注册验证码邮件", capture=True)

                    otp_code = _wait_for_registration_otp_with_resend(
                        otp_fetcher=registration_otp_fetcher,
                        resend_otp=registrar.step3_send_otp,
                        total_timeout_seconds=REGISTRATION_EMAIL_OTP_TIMEOUT_SECONDS,
                        resend_interval_seconds=EMAIL_OTP_RESEND_INTERVAL_SECONDS,
                    )
                    if not otp_code:
                        _debug_trace("注册调试", "步骤3结果: 注册验证码等待超时/无邮件", capture=True)
                        raise Exception("步骤3 未能获取注册验证码")
                    _debug_trace("注册调试", "步骤3等待结果: 已收到 6 位注册验证码", capture=True)

                    _debug_trace("注册调试", "开始步骤4: 校验注册验证码", capture=True)
                    otp_ok = registrar.step4_validate_otp(otp_code)
                    if not otp_ok:
                        _debug_trace("注册调试", "步骤4结果: step4_validate_otp -> False", capture=True)
                        raise Exception("步骤4 验证邮箱 OTP 失败")
                    _debug_trace("注册调试", "步骤4完成: step4_validate_otp -> True", capture=True)

                    time.sleep(1)

                    first_name, last_name = name.split(" ", 1) if " " in name else (name, "Smith")
                    _debug_trace("注册调试", "开始步骤5: 提交姓名与生日创建账号", capture=True)
                    create_ok = registrar.step5_create_account(first_name, last_name, birthdate)
                    if not create_ok:
                        _debug_trace("注册调试", "步骤5结果: step5_create_account -> False", capture=True)
                        raise Exception("步骤5 创建账号失败")
                    _debug_trace("注册调试", "步骤5完成: step5_create_account -> True", capture=True)

                    save_account(mailbox.email, chatgpt_password)
            except Exception as error:
                reason = _extract_stage_failure_reason(registration_output.getvalue(), str(error))
                _debug_trace("注册调试", f"注册阶段失败摘要: {reason}")
                _stage_status("registration", "仅注册", False, "注册成功", "注册失败", reason)
                _stage_status("oauth", "Oauth获取token", False, "Oauth token 获取成功", "Oauth token 获取失败", "注册未成功")
                return RegistrationResult(
                    idx=self.idx,
                    success=False,
                    provider=effective_provider if 'effective_provider' in locals() else provider,
                    email=_email_on_failure,
                    error_message=reason,
                    error_code=_extract_error_code(reason),
                )

            _stage_status("registration", "仅注册", True, "注册成功", "注册失败")

            oauth_ok = True
            if legacy.ENABLE_OAUTH:
                try:
                    oauth_logs: list[str] = []
                    tokens = None
                    for oauth_attempt in range(2):
                        oauth_output = io.StringIO()
                        with _capture_stage_output() as oauth_output:
                            _debug_trace("Oauth调试", f"开始第 {oauth_attempt + 1}/2 次 OAuth token 获取尝试", capture=True)
                            if oauth_attempt == 0:
                                time.sleep(5)
                            else:
                                with legacy._print_lock:
                                    print(f"[{account_tag}] [Oauth获取token] ⚠️首次失败，重试一次...")
                                time.sleep(3)
                            tokens = perform_codex_oauth_login_http(
                                mailbox.email, chatgpt_password,
                                registrar_session=registrar.session,
                                cf_token=mailbox.token,
                                otp_fetcher=oauth_otp_fetcher,
                                provider=effective_provider,
                                tag=account_tag,
                            )
                        oauth_logs.append(oauth_output.getvalue())
                        if tokens and tokens.get("access_token"):
                            _debug_trace("Oauth调试", f"第 {oauth_attempt + 1}/2 次尝试成功: 已拿到 access_token")
                            break
                        attempt_reason = _extract_stage_failure_reason(oauth_output.getvalue(), "OAuth Token 获取失败")
                        _debug_trace("Oauth调试", f"第 {oauth_attempt + 1}/2 次尝试未拿到 token: {attempt_reason}")
                    oauth_ok = bool(tokens and tokens.get("access_token"))
                except Exception as error:
                    combined_output = "\n".join(log for log in oauth_logs if log)
                    reason = _extract_stage_failure_reason(combined_output, str(error))
                    _debug_trace("Oauth调试", f"OAuth 阶段异常摘要: {reason}")
                    _stage_status("oauth", "Oauth获取token", False, "Oauth token 获取成功", "Oauth token 获取失败", reason)
                    if legacy.OAUTH_REQUIRED:
                        return RegistrationResult(
                            idx=self.idx,
                            success=False,
                            provider=effective_provider,
                            email=mailbox.email,
                            email_password=mailbox.password,
                            error_message=f"OAuth Token 获取失败: {reason}",
                            error_code=_extract_error_code(reason),
                            token_json_path=_token_json_path(mailbox.email),
                        )
                    oauth_ok = False
                else:
                    if oauth_ok:
                        legacy._save_codex_tokens(mailbox.email, tokens)
                        _stage_status("oauth", "Oauth获取token", True, "Oauth token 获取成功", "Oauth token 获取失败")
                    else:
                        combined_output = "\n".join(log for log in oauth_logs if log)
                        reason = _extract_stage_failure_reason(combined_output, "OAuth Token 获取失败")
                        _debug_trace("Oauth调试", f"OAuth 阶段失败摘要: {reason}")
                        _stage_status("oauth", "Oauth获取token", False, "Oauth token 获取成功", "Oauth token 获取失败", reason)
                        if legacy.OAUTH_REQUIRED:
                            return RegistrationResult(
                                idx=self.idx,
                                success=False,
                                provider=effective_provider,
                                email=mailbox.email,
                                email_password=mailbox.password,
                                error_message=f"OAuth Token 获取失败: {reason}",
                                error_code=_extract_error_code(reason),
                                token_json_path=_token_json_path(mailbox.email),
                            )

            self._append_result(mailbox, chatgpt_password, oauth_ok)

            return RegistrationResult(
                idx=self.idx,
                success=True,
                provider=effective_provider,
                email=mailbox.email,
                email_password=mailbox.password,
                chatgpt_password=chatgpt_password,
                oauth_ok=oauth_ok,
                token_json_path=_token_json_path(mailbox.email),
            )
        except Exception as error:
            reason = _extract_stage_failure_reason("", str(error))
            if stage_outcomes["login_session"] is None:
                _stage_status("login_session", "login_session", False, "login_session 已获取", "login_session 未获取", reason)
            if stage_outcomes["registration"] is None:
                _stage_status("registration", "仅注册", False, "注册成功", "注册失败", reason)
            if stage_outcomes["oauth"] is None:
                oauth_reason = "注册未成功" if stage_outcomes["registration"] is not True else reason
                _stage_status("oauth", "Oauth获取token", False, "Oauth token 获取成功", "Oauth token 获取失败", oauth_reason)
            return RegistrationResult(
                idx=self.idx,
                success=False,
                provider=provider,
                email=_email_on_failure,
                error_message=reason,
                error_code=_extract_error_code(reason),
            )
