from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

import requests
from firetest.paths import PROJECT_ROOT

ENV_FILE = PROJECT_ROOT / ".env"
DEFAULT_API_URL = "https://relay.firefox.com/api/v1/relayaddresses/"


class FirefoxRelayError(RuntimeError):
    pass


class FirefoxRelayPausedError(FirefoxRelayError):
    pass


class FirefoxRelayAuthError(FirefoxRelayError):
    pass


class FirefoxRelayRateLimitedError(FirefoxRelayError):
    pass


@dataclass(frozen=True)
class RelayAccount:
    name: str
    session_id: str
    csrf_token: str


def load_env_file(path: Path = ENV_FILE) -> None:
    if not path.exists():
        return

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


load_env_file()

OUTPUT_FILE = os.getenv("FIREFOX_RELAY_OUTPUT_FILE", "firetest.providers.firefox_relay_pool.txt")
API_URL = os.getenv("FIREFOX_RELAY_API_URL", DEFAULT_API_URL).strip() or DEFAULT_API_URL

_STATE_LOCK = Lock()
_PRINT_LOCK = Lock()
_ACCOUNTS: list[RelayAccount] = []
_ACTIVE_ACCOUNT_INDEX = 0


def _scheduler_log(message: str) -> None:
    with _PRINT_LOCK:
        print(message)


def _headers_for(account: RelayAccount) -> dict[str, str]:
    return {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:146.0) Gecko/20100101 Firefox/146.0",
        "Referer": "https://relay.firefox.com/accounts/profile/",
        "Origin": "https://relay.firefox.com",
        "Content-Type": "application/json",
        "x-csrftoken": account.csrf_token,
        "Cookie": f"sessionid={account.session_id}; csrftoken={account.csrf_token}",
    }


def _build_account(item: dict, index: int) -> RelayAccount:
    session_id = str(item.get("session_id") or "").strip()
    csrf_token = str(item.get("csrf_token") or "").strip()
    name = str(item.get("name") or f"relay-{index + 1}").strip() or f"relay-{index + 1}"
    if not session_id or not csrf_token:
        raise RuntimeError(f"Firefox Relay 账号[{index + 1}] 缺少 session_id 或 csrf_token")
    return RelayAccount(name=name, session_id=session_id, csrf_token=csrf_token)


def _load_accounts_from_env() -> list[RelayAccount]:
    raw_accounts = str(os.getenv("FIREFOX_RELAY_ACCOUNTS_JSON", "") or "").strip()
    if raw_accounts:
        try:
            parsed = json.loads(raw_accounts)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"FIREFOX_RELAY_ACCOUNTS_JSON 不是合法 JSON: {exc}") from exc
        if not isinstance(parsed, list) or not parsed:
            raise RuntimeError("FIREFOX_RELAY_ACCOUNTS_JSON 必须是非空数组")
        return [_build_account(item, index) for index, item in enumerate(parsed)]

    session_id = str(os.getenv("FIREFOX_RELAY_SESSION_ID", "") or "").strip()
    csrf_token = str(os.getenv("FIREFOX_RELAY_CSRF_TOKEN", "") or "").strip()
    if not session_id or not csrf_token:
        return []
    return [RelayAccount(name="relay-1", session_id=session_id, csrf_token=csrf_token)]


def reload_accounts_from_env() -> list[RelayAccount]:
    accounts = _load_accounts_from_env()
    with _STATE_LOCK:
        global _ACCOUNTS, _ACTIVE_ACCOUNT_INDEX
        _ACCOUNTS = list(accounts)
        _ACTIVE_ACCOUNT_INDEX = 0
    return list(accounts)


def _accounts_snapshot() -> tuple[list[RelayAccount], int]:
    with _STATE_LOCK:
        return list(_ACCOUNTS), _ACTIVE_ACCOUNT_INDEX


def get_accounts() -> list[RelayAccount]:
    accounts, _active_index = _accounts_snapshot()
    return accounts


def get_active_account_index() -> int:
    _accounts, active_index = _accounts_snapshot()
    return active_index


def get_active_account_name() -> str:
    accounts, active_index = _accounts_snapshot()
    if not accounts:
        return ""
    return accounts[active_index].name


def ensure_config() -> None:
    accounts = get_accounts()
    if accounts:
        return
    raise RuntimeError(
        "缺少环境变量：FIREFOX_RELAY_ACCOUNTS_JSON 或 FIREFOX_RELAY_SESSION_ID/FIREFOX_RELAY_CSRF_TOKEN，请检查 .env 文件"
    )


def _account_by_index(account_index: int | None = None) -> tuple[int, RelayAccount]:
    accounts, active_index = _accounts_snapshot()
    if not accounts:
        raise RuntimeError(
            "缺少环境变量：FIREFOX_RELAY_ACCOUNTS_JSON 或 FIREFOX_RELAY_SESSION_ID/FIREFOX_RELAY_CSRF_TOKEN，请检查 .env 文件"
        )
    index = active_index if account_index is None else int(account_index)
    if index < 0 or index >= len(accounts):
        raise IndexError(f"Firefox Relay 账号索引越界: {index}")
    return index, accounts[index]


def _advance_to_next_account(current_index: int) -> tuple[int, RelayAccount] | None:
    with _STATE_LOCK:
        global _ACTIVE_ACCOUNT_INDEX
        next_index = current_index + 1
        if next_index >= len(_ACCOUNTS):
            return None
        _ACTIVE_ACCOUNT_INDEX = next_index
        return next_index, _ACCOUNTS[next_index]


def _switch_to_next_account(current_index: int, reason: str) -> tuple[int, RelayAccount] | None:
    _current_index, current_account = _account_by_index(current_index)
    next_account = _advance_to_next_account(current_index)
    if next_account is None:
        return None
    _next_index, next_account_obj = next_account
    _scheduler_log(
        f"[调度] Firefox Relay 切换账号: {current_account.name} -> {next_account_obj.name}（{reason}）"
    )
    return next_account


def _ordered_accounts(preferred_index: int | None = None) -> list[tuple[int, RelayAccount]]:
    accounts, active_index = _accounts_snapshot()
    if not accounts:
        return []
    first_index = active_index if preferred_index is None else int(preferred_index)
    ordered_indices = [first_index] + [index for index in range(len(accounts)) if index != first_index]
    return [(index, accounts[index]) for index in ordered_indices]


def _get_list_for_account(account_index: int) -> list[dict]:
    _index, account = _account_by_index(account_index)
    try:
        response = requests.get(API_URL, headers=_headers_for(account), timeout=10)
    except Exception:
        return []
    if response.status_code != 200:
        return []
    try:
        data = response.json()
    except Exception:
        return []
    return data if isinstance(data, list) else []


def sync_from_server() -> list[dict]:
    lst = get_list()
    emails = [item["full_address"] for item in lst if "full_address" in item]
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(emails) + ("\n" if emails else ""))
    return lst


def get_list() -> list[dict]:
    return list_addresses()


def list_addresses(account_index: int | None = None) -> list[dict]:
    index, _account = _account_by_index(account_index)
    return _get_list_for_account(index)


def _looks_like_auth_failure(status_code: int, data: dict) -> bool:
    if status_code not in {401, 403}:
        return False
    error_code = str(data.get("error_code") or "").strip().lower()
    if error_code in {"free_tier_limit", "account_is_paused"}:
        return False
    return True


def create_address() -> str | None:
    ensure_config()

    while True:
        index, account = _account_by_index()
        try:
            response = requests.post(API_URL, headers=_headers_for(account), json={"enabled": True}, timeout=10)
            data = response.json()
        except Exception as exc:
            raise RuntimeError(f"Firefox Relay 创建失败: {exc}") from exc

        error_code = str(data.get("error_code") or "").strip().lower()
        if error_code == "free_tier_limit":
            next_account = _switch_to_next_account(index, "当前账号已限频")
            if next_account is None:
                _scheduler_log("[调度] Firefox Relay 全部账号均已限频")
                error = FirefoxRelayRateLimitedError("全部账号均已限频")
                setattr(error, "already_logged", True)
                raise error
            continue
        if error_code == "account_is_paused":
            next_account = _switch_to_next_account(index, "当前账号已暂停")
            detail = str(data.get("detail") or "Your account is on pause.").strip()
            if next_account is None:
                raise FirefoxRelayPausedError(detail)
            continue
        if _looks_like_auth_failure(response.status_code, data):
            next_account = _switch_to_next_account(index, "当前账号认证失效")
            detail = str(data.get("detail") or f"HTTP {response.status_code}").strip()
            if next_account is None:
                raise FirefoxRelayAuthError(detail)
            continue

        address = str(data.get("full_address") or "").strip().lower()
        if not address:
            raise RuntimeError(f"Firefox Relay 创建返回异常: {data}")
        return address


def find_address(full_address: str, account_index: int | None = None) -> tuple[int, dict] | None:
    normalized = str(full_address or "").strip().lower()
    if not normalized:
        return None
    for index, _account in _ordered_accounts(account_index):
        for item in _get_list_for_account(index):
            current = str(item.get("full_address") or "").strip().lower()
            if current == normalized:
                return index, item
    return None


def delete_one(rid: str, account_index: int | None = None) -> None:
    if not rid:
        return
    _index, account = _account_by_index(account_index)
    try:
        requests.delete(f"{API_URL}{rid}/", headers=_headers_for(account), timeout=8)
    except Exception:
        pass


def delete_address(full_address: str, account_index: int | None = None) -> bool:
    matched = find_address(full_address, account_index=account_index)
    if not matched:
        return False
    matched_index, item = matched
    relay_id = item.get("id")
    if not relay_id:
        return False
    _index, account = _account_by_index(matched_index)
    requests.delete(f"{API_URL}{relay_id}/", headers=_headers_for(account), timeout=8)
    return True


def create_one() -> str:
    try:
        address = create_address()
        if address is None:
            sync_from_server()
            print("❌ 已达到免费上限 5 个")
            return "limit"
        print(f"🆕 生成成功：{address}")
        return "ok"
    except Exception as e:
        print(f"❌ 请求失败：{str(e)}")
        return "fail"


def clear_all() -> None:
    print("\n==== 清空所有马甲 ====")
    lst = get_list()
    if not lst:
        print("ℹ️ 暂无马甲")
        return
    for item in lst:
        rid = item.get("id")
        if rid:
            delete_one(rid)
            print(f"🗑️ 已删除 ID：{rid}")
            time.sleep(0.5)
    sync_from_server()
    print("==== 清空完成 ====\n")


def auto_create() -> None:
    print("\n==== 自动生成马甲（上限5个）====")
    while True:
        res = create_one()
        if res == "limit":
            break
        time.sleep(1)
    sync_from_server()
    print("✅ 已同步最新列表到本地文件")


def show_and_sync() -> None:
    lst = sync_from_server()
    print("\n==================== 马甲邮箱列表 ====================")
    if not lst:
        print("ℹ️ 暂无马甲")
    else:
        for idx, item in enumerate(lst, 1):
            aid = item.get("id", "")
            full = item.get("full_address", "")
            print(f"[{idx}] ID:{aid:8} | {full}")
    print("======================================================")
    print("✅ 本地文件已与服务器完全同步")
    print("======================================================\n")


def main() -> None:
    try:
        ensure_config()
    except RuntimeError as exc:
        print(f"❌ {exc}")
        return

    print("============================================================")
    print(" Firefox Relay 最终完美版（生成/删除/查看 都同步服务器）")
    print(" 1 自动生成马甲（完成后自动同步文件）")
    print(" 2 清空所有马甲（完成后自动同步文件）")
    print(" 3 查看列表 + 同步文件")
    print(" 4 退出")
    print("============================================================")
    while True:
        choice = input("\n选择：").strip()
        if choice == "1":
            auto_create()
        elif choice == "2":
            clear_all()
        elif choice == "3":
            show_and_sync()
        elif choice == "4":
            print("👋 退出")
            break
        else:
            print("无效输入")


reload_accounts_from_env()


if __name__ == "__main__":
    main()
