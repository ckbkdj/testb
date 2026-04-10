from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from firetest.paths import PROJECT_ROOT
from firetest.storage.duck_registry import (
    DEFAULT_DUCK_USE_LIST_FILE,
    DEFAULT_PRODUCER_STATE_FILE,
    load_producer_state,
)
from firetest.storage.email_queue import email_count

QUEUE_FILE = PROJECT_ROOT / os.getenv("QUEUE_FILE", "email.txt")
SUPERVISOR_POLL_SECONDS = float(os.getenv("SUPERVISOR_POLL_SECONDS", "2"))
PRODUCER_STATE_FILE = Path(os.getenv("PRODUCER_STATE_FILE", str(DEFAULT_PRODUCER_STATE_FILE)))
DUCK_USE_LIST_FILE = Path(os.getenv("DUCK_USE_LIST_FILE", str(DEFAULT_DUCK_USE_LIST_FILE)))
PRODUCER_MODULE = "firetest.orchestration.email_pool_producer"
CONSUMER_MODULE = "firetest.orchestration.email_queue_consumer"


def _spawn(module_name: str) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-m", module_name], cwd=str(PROJECT_ROOT))


def _producer_is_done(producer_state_file: Path = PRODUCER_STATE_FILE) -> bool:
    state = load_producer_state(state_file=producer_state_file)
    return str(state.get("active_source") or "").strip().lower() == "done"


def sync_used_duck_addresses_to_git(
    use_list_file: Path = DUCK_USE_LIST_FILE,
    cwd: Path = PROJECT_ROOT,
) -> bool:
    status = subprocess.run(
        ["git", "status", "--short", "--", str(use_list_file)],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )
    if status.returncode != 0:
        print(f"[duck-use-list] git status failed: {status.stderr.strip() or status.stdout.strip()}")
        return False
    if not status.stdout.strip():
        return False

    add_result = subprocess.run(
        ["git", "add", str(use_list_file)],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )
    if add_result.returncode != 0:
        print(f"[duck-use-list] git add failed: {add_result.stderr.strip() or add_result.stdout.strip()}")
        return False

    commit_result = subprocess.run(
        ["git", "commit", "-m", "chore: update duck use list"],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )
    if commit_result.returncode != 0:
        print(f"[duck-use-list] git commit failed: {commit_result.stderr.strip() or commit_result.stdout.strip()}")
        return False

    push_result = subprocess.run(
        ["git", "push"],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )
    if push_result.returncode != 0:
        print(f"[duck-use-list] git push failed: {push_result.stderr.strip() or push_result.stdout.strip()}")
        return False
    return True


def run_supervisor_cycle(
    producer_proc,
    consumer_proc,
    queue_file: Path = QUEUE_FILE,
    producer_state_file: Path = PRODUCER_STATE_FILE,
    spawner=_spawn,
):
    producer_done = _producer_is_done(producer_state_file=producer_state_file)
    if not producer_done and (producer_proc is None or producer_proc.poll() is not None):
        if producer_proc is not None:
            print("[调度] 当前生产者已退出。")
        producer_proc = spawner(PRODUCER_MODULE)

    queue_size = email_count(queue_file=queue_file)
    consumer_exited = consumer_proc is not None and consumer_proc.poll() is not None

    if consumer_exited and queue_size == 0:
        print("[调度] Email 池已空，消费者已退出。")
        consumer_proc = None
    elif consumer_exited:
        consumer_proc = None

    if consumer_proc is None and queue_size > 0:
        print("[调度] 当前 Email 池内数量 >0, 启动消费者。")
        consumer_proc = spawner(CONSUMER_MODULE)

    should_stop = producer_done and queue_size == 0 and consumer_proc is None
    return producer_proc, consumer_proc, should_stop


def _terminate_process(process) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()


def main() -> None:
    producer_proc = None
    consumer_proc = None
    stopping = {"value": False}
    synced = {"value": False}

    def _handle_signal(signum, frame):
        del signum, frame
        stopping["value"] = True

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    try:
        while not stopping["value"]:
            producer_proc, consumer_proc, should_stop = run_supervisor_cycle(
                producer_proc,
                consumer_proc,
                queue_file=QUEUE_FILE,
                producer_state_file=PRODUCER_STATE_FILE,
            )
            if should_stop:
                sync_used_duck_addresses_to_git(use_list_file=DUCK_USE_LIST_FILE, cwd=PROJECT_ROOT)
                synced["value"] = True
                return
            time.sleep(SUPERVISOR_POLL_SECONDS)
    finally:
        _terminate_process(consumer_proc)
        _terminate_process(producer_proc)
        if not synced["value"]:
            sync_used_duck_addresses_to_git(use_list_file=DUCK_USE_LIST_FILE, cwd=PROJECT_ROOT)


sync_duck_use_list = sync_used_duck_addresses_to_git
supervise_iteration = run_supervisor_cycle


if __name__ == "__main__":
    main()
