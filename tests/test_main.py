import tempfile
import unittest
from pathlib import Path
from unittest import mock

from firetest.storage.duck_registry import mark_duck_exhausted
from firetest.orchestration.process_supervisor import supervise_iteration, sync_duck_use_list
from firetest.storage.email_queue import append_email


class FakeProcess:
    def __init__(self, poll_result=None):
        self._poll_result = poll_result

    def poll(self):
        return self._poll_result


class MainSupervisorTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.temp_dir.name)
        self.queue_file = self.base / "email.txt"
        self.state_file = self.base / "producer_state.json"
        self.use_list_file = self.base / "duck_use_list.txt"
        self.spawned = []

    def tearDown(self):
        self.temp_dir.cleanup()

    def _spawn(self, script_name: str):
        self.spawned.append(script_name)
        return FakeProcess(poll_result=None)

    def test_restart_exited_producer(self):
        producer = FakeProcess(poll_result=1)
        consumer = None

        producer, consumer, should_stop = supervise_iteration(
            producer,
            consumer,
            queue_file=self.queue_file,
            producer_state_file=self.state_file,
            spawner=self._spawn,
        )

        self.assertEqual(self.spawned, ["firetest.orchestration.email_pool_producer"])
        self.assertIsNone(consumer)
        self.assertFalse(should_stop)

    def test_start_consumer_when_queue_has_email_and_consumer_is_idle(self):
        append_email("gap-regulate-haunt@mozmail.com", queue_file=self.queue_file)
        producer = FakeProcess(poll_result=None)
        consumer = None

        producer, consumer, should_stop = supervise_iteration(
            producer,
            consumer,
            queue_file=self.queue_file,
            producer_state_file=self.state_file,
            spawner=self._spawn,
        )

        self.assertEqual(self.spawned, ["firetest.orchestration.email_queue_consumer"])
        self.assertIsNotNone(consumer)
        self.assertFalse(should_stop)

    def test_do_not_restart_producer_when_state_is_done_and_queue_is_empty(self):
        mark_duck_exhausted("all_duck_tokens_repeated", state_file=self.state_file)
        producer = FakeProcess(poll_result=0)
        consumer = None

        producer, consumer, should_stop = supervise_iteration(
            producer,
            consumer,
            queue_file=self.queue_file,
            producer_state_file=self.state_file,
            spawner=self._spawn,
        )

        self.assertEqual(self.spawned, [])
        self.assertIsNone(consumer)
        self.assertTrue(should_stop)

    def test_stop_supervisor_when_done_and_queue_drained(self):
        mark_duck_exhausted("all_duck_tokens_repeated", state_file=self.state_file)
        producer = FakeProcess(poll_result=0)
        consumer = FakeProcess(poll_result=0)

        producer, consumer, should_stop = supervise_iteration(
            producer,
            consumer,
            queue_file=self.queue_file,
            producer_state_file=self.state_file,
            spawner=self._spawn,
        )

        self.assertTrue(should_stop)
        self.assertEqual(self.spawned, [])
        self.assertIsNone(consumer)

    @mock.patch("firetest.orchestration.process_supervisor.subprocess.run")
    def test_sync_duck_use_list_runs_git_commands_only_when_file_changed(self, run_mock):
        run_mock.side_effect = [
            mock.Mock(returncode=0, stdout=" M duck_use_list.txt\n", stderr=""),
            mock.Mock(returncode=0, stdout="", stderr=""),
            mock.Mock(returncode=0, stdout="[branch] chore: update duck use list", stderr=""),
            mock.Mock(returncode=0, stdout="", stderr=""),
        ]

        changed = sync_duck_use_list(use_list_file=self.use_list_file, cwd=self.base)

        self.assertTrue(changed)
        self.assertEqual(run_mock.call_args_list[0].args[0][:3], ["git", "status", "--short"])
        self.assertEqual(run_mock.call_args_list[1].args[0], ["git", "add", str(self.use_list_file)])
        self.assertEqual(run_mock.call_args_list[2].args[0], ["git", "commit", "-m", "chore: update duck use list"])
        self.assertEqual(run_mock.call_args_list[3].args[0], ["git", "push"])

    @mock.patch("firetest.orchestration.process_supervisor.subprocess.run")
    def test_sync_duck_use_list_skips_git_when_no_changes(self, run_mock):
        run_mock.return_value = mock.Mock(returncode=0, stdout="", stderr="")

        changed = sync_duck_use_list(use_list_file=self.use_list_file, cwd=self.base)

        self.assertFalse(changed)
        run_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
