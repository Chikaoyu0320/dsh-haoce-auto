"""Offline regression tests. No credentials or live services are needed."""
import json
import queue
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from datetime import datetime
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "python"), str(ROOT / "gui")]
import app
import exam_client as client
import exam_runner as exam
import runner
import session_store as store


class SafetyTests(unittest.TestCase):
    def test_status_only_reads(self):
        for phase in ("before", "open", "after", "unknown"):
            cli = Mock()
            cli.exam_select.return_value = {"userPaper": {"roomUserPaperId": 1}}
            cli.answer_list.return_value = []
            with patch.object(exam, "_exam_time_state", return_value=(phase, 1, 1, "")):
                result = exam.do_status(cli, {"roomId": 1})
            cli.exam_start.assert_not_called()
            self.assertFalse(result["canSubmit"])
            self.assertEqual(cli.answer_list.call_count, int(phase == "open"))

    def test_time_boundaries(self):
        info = {"startTime":"2001-01-01 10:00:00", "endTime":"2001-01-01 11:00:00"}
        for h, phase in [(9, "before"), (10, "open"), (11, "after")]:
            self.assertEqual(exam._exam_time_state(info, datetime(2001,1,1,h))[0], phase)
        self.assertEqual(exam._exam_time_state({})[0], "unknown")

    def test_unconfirmed_submit(self):
        cli = Mock()
        cli.exam_select.return_value = {}
        result = exam.do_submit(cli, {"roomId":1, "allowSubmit":True})
        self.assertTrue(result["blocked"])
        cli.submit.assert_not_called()
        cli.exam_start.assert_not_called()

    def test_record_completeness(self):
        row = {"index":0, "content":"sample"}
        for rows in [[row, {}], [row, row], [], [row, {"index":1}]]:
            self.assertFalse(exam.record_summary(rows, 2)["allAnswered"])
        self.assertTrue(exam.record_summary([row, dict(row, index=1)], 2)["allAnswered"])

    def test_write_is_not_replayed(self):
        cli = client.ExamClient("demo", "demo", use_cache=False)
        cli.s = Mock()
        cli.s.post.side_effect = client.requests.Timeout()
        with self.assertRaises(client.OutcomeUnknown):
            cli.post("/mock")
        self.assertEqual(cli.s.post.call_count, 1)

    def test_programming_error_not_retried(self):
        cli = client.ExamClient("demo", "demo", use_cache=False)
        cli.s = Mock()
        cli.s.get.side_effect = TypeError()
        with self.assertRaises(TypeError):
            cli.get("/mock")
        self.assertEqual(cli.s.get.call_count, 1)

    def test_invalid_list_is_not_empty(self):
        cli = client.ExamClient("demo", "demo", use_cache=False)
        cli.get = Mock(return_value={"code": 500})
        with self.assertRaises(client.ExamError):
            cli.answer_list(1)

    def test_cache_lock_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp)/"cache.json")
            Path(path).write_text('{"demo":{"phone":"demo"}}')
            with patch.object(store, "_file_lock", return_value=None), self.assertWarns(RuntimeWarning):
                self.assertFalse(store.forget_accounts(path, ["demo"]))
            self.assertIn("demo", json.loads(Path(path).read_text()))

    def test_cache_bad_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp)/"cache.json")
            for data in ["{", "null", "[]"]:
                Path(path).write_text(data)
                with self.assertWarns(RuntimeWarning):
                    self.assertFalse(store.forget_accounts(path, ["demo"]))
                self.assertEqual(Path(path).read_text(), data)

    def test_cache_shared_by_gui_and_client(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "PY_DIR", tmp):
            path = Path(tmp)/"exam_session.json"
            with patch.object(client, "SESSION_FILE", str(path)):
                for account in ["demo", "other"]:
                    client.ExamClient(account, "test")._save_cache("sample")
                self.assertTrue(app.App._drop_token_cache(None, ["demo"]))
                self.assertEqual([x["phone"] for x in json.loads(path.read_text()).values()], ["other"])

    def test_gui_protocol(self):
        result = '{"ok":true,"action":"status"}'
        framed = "@@EXAM_RESULT@@\n" + result
        self.assertTrue(app.parse_exam_output(framed, "status", 0)["ok"])
        for data in [result, framed+"\n{", ""]:
            self.assertFalse(app.parse_exam_output(data, "status", 0)["ok"])
        self.assertFalse(app.parse_exam_output(framed, "status", 1)["ok"])

    def test_recovery_excludes_writes_and_internal_failures(self):
        obj = app.App.__new__(app.App)
        obj.q = queue.Queue()
        stop = Mock()
        stop.wait.return_value = stop.is_set.return_value = False
        with patch.object(app, "run_runner") as run:
            for action, network in [("submit",True), ("status",False), ("start",True)]:
                obj._recover_reads([{"phone":"demo"}], [{"action":action}],
                    [{"action":action,"phone":"demo","result":{"ok":False,"networkError":network}}], stop)
            run.assert_not_called()

    def test_old_guard_cannot_restart(self):
        obj = app.App.__new__(app.App)
        obj.q = queue.Queue()
        obj.guard_on = True
        old = obj.guard_stop_evt = threading.Event()
        def restart(*_):
            old.set()
            obj.guard_stop_evt = threading.Event()
        obj._guard_once = Mock(side_effect=restart)
        obj._guard_loop([{"phone":"demo"}], old)
        obj._guard_once.assert_called_once()
        self.assertTrue(obj.q.empty())

    def test_summary(self):
        for a,b,expected in [(0,0,"empty"), (1,0,"success"), (0,1,"failed"), (1,1,"partial")]:
            self.assertEqual(runner.summarize_outcome(a,b), expected)

    @unittest.skipUnless(sys.platform == "win32", "Windows GUI launcher")
    def test_real_subprocess_without_credentials(self):
        with patch.object(app, "find_python", return_value=sys.executable):
            result = app.run_runner({"action": "offline_invalid_action"}, timeout=10)
        self.assertFalse(result["ok"])
        self.assertEqual(result["action"], "offline_invalid_action")

    def test_concurrent_cache_updates(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp)/"cache.json")
            code = ("import session_store,sys; "
                    "ok=session_store.update_sessions(sys.argv[1], "
                    "lambda data:data.update({sys.argv[2]:{}})); sys.exit(int(not ok))")
            children = [subprocess.Popen([sys.executable, "-B", "-c", code, path, key],
                                         cwd=ROOT/"python") for key in ("first","second")]
            self.assertEqual([p.wait(timeout=15) for p in children], [0,0])
            self.assertEqual(set(json.loads(Path(path).read_text())), {"first","second"})

    def test_unknown_guard_does_not_write(self):
        obj = app.App.__new__(app.App)
        obj.acct_exams = {}
        obj.q = queue.Queue()
        for phase in ("unknown", "open", "before"):
            with patch.object(app, "run_runner", return_value={"ok":True,"phase":phase}) as run:
                obj._guard_once({"phone":"demo","roomId":1,"_auto_start":True}, threading.Event())
                self.assertEqual(run.call_count, 1)
                self.assertEqual(run.call_args.args[0]["action"], "status")
