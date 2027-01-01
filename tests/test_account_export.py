"""One ZIP file with every report of an account (api/account_export.py).

What is held here: the file has the signed-in account's own runs and only
the files on the list, one bad run does not spoil it, its folder names are
safe on every system, and an account gets one download at a time, also after
one that was broken off. The last needs a real connection to break, so those
tests run the app on a loopback port.
"""
from __future__ import annotations

import io
import json
import os
import random
import shutil
import socket
import threading
import time
import tracemalloc
import unittest
import zipfile
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
import uvicorn
from fastapi.testclient import TestClient

from academic_agent.run_spec import RunSpec
from api import access, account_export, accounts, runs
from api.main import app

PASSWORD = "a sufficiently long password"
REPORT = "# A report\r\n\r\nWith a line ending of its own.\r\n"
FILES = ["report.md", "scores.json", "sources.json"]


class ExportCase(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.outputs = Path(self._tmp.name) / "outputs"
        self.outputs.mkdir()
        env = patch.dict("os.environ", {"ACCOUNTS_DB": str(Path(self._tmp.name) / "accounts.sqlite3")})
        env.start()
        self.addCleanup(env.stop)
        for name in ("ACCOUNTS_SIGNUP", "ACCOUNTS_ADMIN_EMAILS", "OPERATOR_CONTACT"):
            os.environ.pop(name, None)
        root = patch.object(runs, "DEFAULT_OUTPUT_ROOT", self.outputs)
        root.start()
        self.addCleanup(root.stop)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.headers, self.owner = self.sign_up("alice@example.com")
        self.addCleanup(lambda: self.assertEqual(account_export._exporting, set()))

    def sign_up(self, email):
        response = self.client.post("/api/auth/register", json={"email": email, "password": PASSWORD})
        self.assertEqual(response.status_code, 201, response.text)
        token = response.json()["token"]
        return {"Authorization": f"Bearer {token}"}, accounts.session_user(token).owner

    def run_dir(self, number, topic="A topic", *, owner=None, day="20260101", status=None, report=REPORT,
                scores='{"total": 7}'):
        directory = self.outputs / f"{day}T000000Z-{number:010x}"
        directory.mkdir()
        (directory / ".owner").write_text(owner or self.owner, encoding="utf-8")
        record = {"topic": topic, "output_language": "English", "done": True, **(status or {})}
        (directory / "status.json").write_text(json.dumps(record), encoding="utf-8")
        for name, text in (("commercialization_report.md", report), ("commercialization_scores.json", scores),
                           ("validated_sources.json", '{"academic": []}')):
            if text is not None:
                (directory / name).write_bytes(text.encode("utf-8"))
        return directory

    def export(self, headers=None):
        response = self.client.get("/api/auth/export", headers=headers or self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return self.opened(response.content)

    def opened(self, content):
        archive = zipfile.ZipFile(io.BytesIO(content))
        self.assertIsNone(archive.testzip())
        self.assertTrue(content[-22:].startswith(b"PK\x05\x06"))
        return archive, json.loads(archive.read("index.json"))

    @staticmethod
    def names(archive, *folders):
        return sorted(archive.namelist()) == sorted(
            ["index.json", *(f"{folder}/{name}" for folder in folders for name in FILES)])


class ContentTests(ExportCase):
    def test_each_account_gets_only_its_own_runs(self):
        bob, bob_owner = self.sign_up("bob@example.com")
        self.run_dir(1, "Of Alice")
        self.run_dir(2, "Of Bob", owner=bob_owner)
        self.run_dir(3, "Of a code holder", owner="code:somebody")
        ownerless = self.run_dir(4, "Of nobody")
        (ownerless / ".owner").unlink()
        for headers, topic, folder in ((self.headers, "Of Alice", "2026-01-01-Of-Alice"),
                                       (bob, "Of Bob", "2026-01-01-Of-Bob")):
            archive, index = self.export(headers)
            self.assertTrue(self.names(archive, folder), archive.namelist())
            self.assertEqual([run["topic"] for run in index["runs"]], [topic])

    def test_an_administrator_gets_their_own_runs_and_not_everyones(self):
        self.run_dir(1, "Of Alice")
        with patch.dict("os.environ", {"ACCOUNTS_ADMIN_EMAILS": "root@example.com",
                                       "ACCOUNTS_INVITE_CODE": "invite-code-1"}):
            token = self.client.post("/api/auth/register", json={
                "email": "root@example.com", "password": PASSWORD, "invite": "invite-code-1"}).json()["token"]
            headers = {"Authorization": f"Bearer {token}"}
            self.assertTrue(self.client.get("/api/auth/me", headers=headers).json()["admin"])
            _, index = self.export(headers)
        self.assertEqual(index["runs"], [])

    def test_the_file_has_exactly_the_files_on_the_list(self):
        run = self.run_dir(1)
        for name in ("run.log", "steps.jsonl", "error.log", "terminal-draft.json", "keys.json", ".env", "paper.pdf",
                     "reviewer_notes.md", "claim_grounding.json", "retrieval_diagnostics.json", "daily_charge.json"):
            (run / name).write_text("PRIVATE", encoding="utf-8")
        (run / "checkpoints").mkdir()
        (run / "checkpoints" / "report.md").write_text("PRIVATE", encoding="utf-8")
        archive, index = self.export()
        self.assertTrue(self.names(archive, "2026-01-01-A-topic"), archive.namelist())
        self.assertFalse([name for name in archive.namelist() if b"PRIVATE" in archive.read(name)])
        self.assertEqual(index["runs"], [{
            "topic": "A topic", "date": "2026-01-01", "language": "English", "state": "completed",
            "folder": "2026-01-01-A-topic", "files": FILES}])
        # A run's id is the permission to read it, and this file may be passed on.
        self.assertNotIn(run.name, archive.read("index.json").decode())

    def test_the_markdown_is_the_pages_own_download(self):
        older = "Thought: I now know the final answer.\n\n# Report on a cell\r\n\r\nText.\n"
        for number, (report, topic) in enumerate([(REPORT, "first"), (older, "second")], start=1):
            run = self.run_dir(number, topic, report=report)
            download = self.client.get(f"/api/runs/{run.name}/report")
            archive, _ = self.export()
            self.assertEqual(archive.read(f"2026-01-01-{topic}/report.md"), download.content)
            for artifact in ("scores", "sources"):
                self.assertEqual(archive.read(f"2026-01-01-{topic}/{artifact}.json"),
                                 self.client.get(f"/api/runs/{run.name}/{artifact}").content)

    def test_an_account_without_runs_gets_an_empty_index(self):
        response = self.client.get("/api/auth/export", headers=self.headers)
        self.assertEqual(response.headers["Content-Type"], "application/zip")
        self.assertRegex(response.headers["Content-Disposition"],
                         r'^attachment; filename="assessments-\d{4}-\d\d-\d\d\.zip"$')
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        archive, index = self.opened(response.content)
        self.assertEqual((archive.namelist(), index["runs"]), (["index.json"], []))

    def test_a_run_still_going_is_left_out_and_named(self):
        going = self.run_dir(1, "Going", status={"done": False})
        self.run_dir(2, "Finished")
        handle = runs._Handle(run_id=going.name, topic="Going", proc=runs._PendingProcess())
        with patch.dict(runs._registry, {going.name: handle}):
            archive, index = self.export()
        self.assertTrue(self.names(archive, "2026-01-01-Finished"), archive.namelist())
        self.assertEqual(index["runs"][0], {"topic": "Going", "date": "2026-01-01", "language": "English",
                                            "state": "running", "folder": None, "left_out": "still_running"})

    def test_damaged_runs_are_left_out_and_named_and_the_rest_is_there(self):
        self.run_dir(1, "Scores cut off", scores='{"total": ')
        self.run_dir(2, "No report", report=None)
        self.run_dir(3, "Empty report", report=" \n")
        (self.run_dir(4, "Status unreadable") / "status.json").write_text("{", encoding="utf-8")
        too_large = self.run_dir(5, "Too large")
        with (too_large / "commercialization_report.md").open("wb") as file:
            file.truncate(account_export.MAX_FILE_BYTES + 1)
        folder = self.run_dir(6, "A folder in place of the report", report=None)
        (folder / "commercialization_report.md").mkdir()
        self.run_dir(7, "Sound")
        with self.assertLogs("api.account_export", "WARNING"):
            archive, index = self.export()
        self.assertTrue(self.names(archive, "2026-01-01-Sound"), archive.namelist())
        self.assertEqual([run.get("left_out") for run in index["runs"]], ["damaged"] * 6 + [None])
        self.assertEqual([run["topic"] for run in index["runs"][:3]], ["Scores cut off", "No report", "Empty report"])

    def test_a_link_in_place_of_a_file_is_not_followed(self):
        outside = Path(self._tmp.name) / "outside.json"
        outside.write_text('{"secret": "PRIVATE"}', encoding="utf-8")
        for number, name in enumerate(("commercialization_report.md", "commercialization_scores.json",
                                       "validated_sources.json"), start=1):
            link = self.run_dir(number, name) / name
            link.unlink()
            try:
                link.symlink_to(outside)
            except OSError as exc:
                self.skipTest(f"This system does not let us make a link: {exc}")
        self.run_dir(4, "Sound")
        with self.assertLogs("api.account_export", "WARNING"):
            archive, index = self.export()
        self.assertTrue(self.names(archive, "2026-01-01-Sound"), archive.namelist())
        self.assertEqual([run.get("left_out") for run in index["runs"]], ["damaged"] * 3 + [None])
        self.assertFalse([name for name in archive.namelist() if b"PRIVATE" in archive.read(name)])

    def test_a_link_in_place_of_a_runs_folder_is_not_followed(self):
        run = self.run_dir(1, "PRIVATE")
        outside = Path(self._tmp.name) / "outside"
        run.rename(outside)
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(outside), str(run))
        else:
            run.symlink_to(outside, target_is_directory=True)
        self.run_dir(2, "Sound")
        with self.assertLogs("api.account_export", "WARNING"):
            archive, index = self.export()
        self.assertTrue(self.names(archive, "2026-01-01-Sound"), archive.namelist())
        self.assertEqual(index["runs"][0], {"topic": "", "date": "2026-01-01", "language": "", "state": "unknown",
                                            "folder": None, "left_out": "damaged"})

    def test_a_run_of_an_unknown_language_is_in_the_file_without_one(self):
        run = self.run_dir(1, status={"output_language": None})
        RunSpec(topic="A topic").save(run)
        archive, index = self.export()
        self.assertTrue(self.names(archive, "2026-01-01-A-topic"), archive.namelist())
        self.assertEqual(index["runs"][0]["language"], "")
        self.assertEqual(archive.read("2026-01-01-A-topic/report.md").decode(), REPORT)

    def test_a_failed_run_is_named_and_has_a_folder_only_with_a_report(self):
        self.run_dir(1, "Stopped early", status={"done": False, "error": "x"}, report=None, scores=None)
        self.run_dir(2, "Stopped after the report", status={"done": False, "error": "x"}, scores=None)
        archive, index = self.export()
        self.assertEqual([(run["state"], run["folder"], run.get("left_out")) for run in index["runs"]],
                         [("failed", None, "no_report"), ("failed", "2026-01-01-Stopped-after-the-report", None)])
        self.assertEqual(index["runs"][1]["files"], ["report.md", "sources.json"])
        self.assertEqual(index["runs"][1]["missing"], ["scores.json"])
        self.assertNotIn("2026-01-01-Stopped-after-the-report/scores.json", archive.namelist())

    def test_a_run_whose_owner_cannot_be_read_is_counted_and_not_named(self):
        self.run_dir(1, "Mine")
        broken = self.run_dir(2, "Somebody's secret topic")
        (broken / ".owner").write_text("", encoding="utf-8")
        with self.assertLogs("api.account_export", "WARNING"):
            archive, index = self.export()
        self.assertEqual([run["topic"] for run in index["runs"]], ["Mine"])
        self.assertEqual(index["runs_on_this_server_with_unreadable_owner"], 1)
        self.assertNotIn("secret", archive.read("index.json").decode())

    def test_only_an_account_can_ask(self):
        self.assertEqual(self.client.get("/api/auth/export").status_code, 401)
        with patch.object(access, "ACCESS_CODE", "code-1"):
            by_code = self.client.get("/api/auth/export", headers={"X-Access-Code": "code-1"})
        self.assertEqual(by_code.status_code, 404)

    def test_history_that_cannot_be_listed_is_said_before_anything_is_sent(self):
        with patch.object(runs, "run_directories", side_effect=OSError("gone")), self.assertLogs("api.main", "ERROR"):
            response = self.client.get("/api/auth/export", headers=self.headers)
        self.assertEqual((response.status_code, response.headers["X-Error-Code"]), (503, "export_unavailable"))


class FolderNameTests(ExportCase):
    def test_folders_of_awkward_topics(self):
        topics = {
            "a/b\\c: d?": "a-b-c-d",
            "../../etc/passwd": "etc-passwd",
            "..": "assessment",
            "固态电池的硫化物电解质": "固态电池的硫化物电解质",
            "字" * 300: "字" * 60,
            "x" * 300: "x" * 60,
            "CON": "CON",
            "ends with dots...": "ends-with-dots",
            "line\nbreak\x00\u202etxt.exe": "line-break-txt-exe",
            "ठोस अवस्था": "ठोस-अवस्था",
            "\U00020000" * 100: "\U00020000" * 45,
        }
        for number, topic in enumerate(topics):
            self.run_dir(number, topic)
        archive, index = self.export()
        folders = [run["folder"] for run in index["runs"]]
        self.assertEqual(folders, [f"2026-01-01-{name}" for name in topics.values()])
        self.assertEqual([run["topic"] for run in index["runs"]], list(topics))
        self.assertTrue(self.names(archive, *folders), archive.namelist())
        for folder in folders:
            self.assertLessEqual(len(folder.encode("utf-8")), 255)
            self.assertNotRegex(folder, r'[<>:"/\\|?*\x00-\x1f]|[. ]$')
        # As a system that unpacks it sees them, not only as names.
        target = Path(self._tmp.name) / "unpacked"
        archive.extractall(target)
        self.assertEqual(sorted(path.name for path in target.iterdir()), sorted([*folders, "index.json"]))

    def test_the_same_topic_gets_a_folder_for_each_run(self):
        for number, topic in enumerate(["Same topic", "Same topic", "same TOPIC", "Same topic 2"]):
            self.run_dir(number, topic)
        self.run_dir(9, "Same topic", day="20260102")
        archive, index = self.export()
        folders = [run["folder"] for run in index["runs"]]
        self.assertEqual(folders, ["2026-01-01-Same-topic", "2026-01-01-Same-topic-2", "2026-01-01-same-TOPIC-3",
                                   "2026-01-01-Same-topic-2-2", "2026-01-02-Same-topic"])
        self.assertEqual(len({folder.casefold() for folder in folders}), 5)
        self.assertTrue(self.names(archive, *folders))


class WhileItIsMadeTests(ExportCase):
    """What happens to a download between its first and its last byte."""

    def started(self):
        owned = account_export.owned_runs(self.owner)
        token = self.headers["Authorization"].split()[1]
        parts = account_export.archive(self.owner, owned, datetime.now(UTC),
                                       lambda: accounts.session_user(token) is not None)
        return parts, next(parts)

    def test_a_run_deleted_meanwhile_is_left_out_and_the_file_is_whole(self):
        self.run_dir(1, "First")
        second = self.run_dir(2, "Second")
        self.run_dir(3, "Third")
        parts, first = self.started()
        runs.delete_run(second.name)
        archive, index = self.opened(first + b"".join(parts))
        self.assertTrue(self.names(archive, "2026-01-01-First", "2026-01-01-Third"), archive.namelist())
        self.assertEqual(index["runs"][1]["left_out"], "deleted")

    def test_a_run_deleted_while_it_is_read_is_not_half_there(self):
        self.run_dir(1, "First")
        second = self.run_dir(2, "Second")
        parts, first = self.started()
        reading = account_export._run_files

        def deleted_after_reading(run_id, state):
            files = reading(run_id, state)[:1]
            shutil.rmtree(second)
            return files

        with patch.object(account_export, "_run_files", deleted_after_reading):
            archive, index = self.opened(first + b"".join(parts))
        self.assertTrue(self.names(archive, "2026-01-01-First"), archive.namelist())
        self.assertEqual(index["runs"][1]["left_out"], "deleted")

    def test_the_account_deleted_meanwhile_stops_the_file_at_the_next_run(self):
        for number in range(3):
            self.run_dir(number, f"Run {number}")
        parts, first = self.started()
        gone = self.client.post("/api/auth/delete-account", headers=self.headers, json={"password": PASSWORD})
        self.assertEqual((gone.status_code, gone.json()["runs"]), (200, 3))
        with patch.object(account_export, "_collect", side_effect=AssertionError("another run was read")):
            with self.assertRaises(account_export.SignedOut):
                next(parts)
        with self.assertRaises(zipfile.BadZipFile):
            zipfile.ZipFile(io.BytesIO(first))

    def test_a_session_that_ends_during_the_last_run_gets_no_index(self):
        self.run_dir(1)
        parts, _ = self.started()
        self.assertEqual(self.client.post("/api/auth/logout", headers=self.headers).status_code, 204)
        with self.assertRaises(account_export.SignedOut):
            next(parts)

    def test_memory_does_not_grow_with_the_number_of_runs(self):
        noise = random.Random(1324)
        # Text that does not compress, so the file is about as large as what goes in.
        report = "# Report\n" + "".join(chr(noise.randrange(0x4E00, 0x9000)) for _ in range(40_000))

        for number in range(200):
            self.run_dir(number, report=report)
        owned = account_export.owned_runs(self.owner)

        def peak(count):
            sent = 0
            some = account_export.Owned(owned.run_ids[:count], 0)
            tracemalloc.start()
            try:
                for part in account_export.archive(self.owner, some, datetime.now(UTC), lambda: True):
                    sent += len(part)
                return tracemalloc.get_traced_memory()[1], sent
            finally:
                tracemalloc.stop()

        # Once before measuring: Python's table of interned names, which every
        # new path goes into, is enlarged once by several megabytes.
        peak(200)
        few, few_sent = peak(10)
        many, many_sent = peak(200)
        self.assertGreater(many_sent, 15 * few_sent)
        self.assertLess(many - few, many_sent / 10, (few, many, many_sent))


@contextmanager
def _served():
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()   # so that a request made before the server runs waits for it
    server = uvicorn.Server(uvicorn.Config(app, log_level="critical", lifespan="off"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(15)
        listener.close()


class OneAtATimeTests(ExportCase):
    def setUp(self):
        super().setUp()
        self.release = threading.Event()
        self.held = threading.Semaphore(0)
        self.addCleanup(self.release.set)

    def hold(self):
        """Every download stops at its second run until `release` is set."""
        reading = account_export._collect

        def held(run_id, owner, entry):
            if run_id.endswith("1"):
                self.held.release()
                assert self.release.wait(30)
            return reading(run_id, owner, entry)

        return patch.object(account_export, "_collect", held)

    def ask(self, base, headers):
        return httpx.get(f"{base}/api/auth/export", headers=headers, timeout=30)

    def ask_until_there_is_a_place(self, base, headers):
        deadline = time.monotonic() + 20
        while (response := self.ask(base, headers)).status_code == 409 and time.monotonic() < deadline:
            time.sleep(0.05)
        return response

    def test_a_second_request_is_refused_and_works_after_the_first_was_broken_off(self):
        for number in range(2):
            self.run_dir(number, f"Run {number}")
        with self.hold(), _served() as base:
            with httpx.stream("GET", f"{base}/api/auth/export", headers=self.headers, timeout=30) as first:
                self.assertTrue(next(first.iter_raw()).startswith(b"PK"))   # sent before the second run is read
                self.assertTrue(self.held.acquire(timeout=20))
                second = self.ask(base, self.headers)
                self.assertEqual((second.status_code, second.headers["X-Error-Code"]), (409, "export_running"))
                self.assertIn("already running", second.json()["detail"])
            # Left with the file half read.
            self.release.set()
            response = self.ask_until_there_is_a_place(base, self.headers)
            self.assertEqual(response.status_code, 200, response.text)
            archive, _ = self.opened(response.content)
            self.assertTrue(self.names(archive, "2026-01-01-Run-0", "2026-01-01-Run-1"))
            self.assertEqual(self.ask_until_there_is_a_place(base, self.headers).status_code, 200)

    def test_other_accounts_share_a_small_number_of_places(self):
        bob, bob_owner = self.sign_up("bob@example.com")
        self.run_dir(0)
        self.run_dir(1)
        with self.hold(), patch.object(account_export, "MAX_EXPORTS", 1), _served() as base:
            with httpx.stream("GET", f"{base}/api/auth/export", headers=self.headers, timeout=30) as first:
                self.assertTrue(self.held.acquire(timeout=20))
                refused = self.ask(base, bob)
                self.assertEqual((refused.status_code, refused.headers["X-Error-Code"]), (503, "export_busy"))
                self.assertEqual(refused.headers["Retry-After"], "60")
                self.release.set()
                self.opened(b"".join(first.iter_raw()))
            deadline = time.monotonic() + 20
            while account_export._exporting and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(self.ask(base, bob).status_code, 200)

    def cut_off(self, base):
        """What arrives of a download whose connection the server cuts."""
        got = []
        with httpx.stream("GET", f"{base}/api/auth/export", headers=self.headers, timeout=30) as response:
            self.assertEqual(response.status_code, 200)
            with self.assertRaises(httpx.RemoteProtocolError):
                got.extend(response.iter_raw())
        return b"".join(got)

    def test_a_session_that_ends_meanwhile_cuts_the_connection(self):
        for number in range(3):
            self.run_dir(number)
        with self.hold(), _served() as base:
            def sign_out():
                if self.held.acquire(timeout=20):
                    self.client.post("/api/auth/logout", headers=self.headers)
                self.release.set()

            thread = threading.Thread(target=sign_out)
            thread.start()
            broken = self.cut_off(base)
            thread.join()
            self.assertTrue(broken.startswith(b"PK"))
            self.assertEqual(self.ask(base, self.headers).status_code, 401)

    def test_a_file_that_fails_before_its_first_byte_gives_the_place_back(self):
        self.run_dir(0)
        with _served() as base:
            with patch.object(account_export, "folder_name", side_effect=RuntimeError("broken")):
                self.assertEqual(self.cut_off(base), b"")
            self.assertEqual(self.ask(base, self.headers).status_code, 200)

    def test_a_reader_who_stops_reading_does_not_keep_the_place(self):
        # More than the buffers between the server and the reader can take.
        for number in range(4):
            self.run_dir(number, report="# Report\n" + random.Random(number).randbytes(6_000_000).hex())
        with _served() as base:
            host, port = base.removeprefix("http://").split(":")
            with patch.object(account_export, "MAX_SECONDS", 3), socket.socket() as reader:
                reader.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
                reader.connect((host, int(port)))
                reader.sendall(f"GET /api/auth/export HTTP/1.1\r\nHost: {host}\r\n"
                               f"Authorization: {self.headers['Authorization']}\r\n\r\n".encode())
                self.assertTrue(reader.recv(100).startswith(b"HTTP/1.1 200"))
                self.assertEqual(self.ask(base, self.headers).status_code, 409)
                deadline = time.monotonic() + 20
                while account_export._exporting and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertEqual(account_export._exporting, set())
            # The first reader never read on; its place is free all the same.
            self.assertEqual(self.ask(base, self.headers).status_code, 200)

    def test_a_download_out_of_time_gives_its_place_back_and_is_no_zip_file(self):
        self.run_dir(0)
        self.run_dir(1)
        with self.hold(), patch.object(account_export, "MAX_SECONDS", 0.5), _served() as base:
            def let_go():
                # Count the time limit from when the download is really held.
                if self.held.acquire(timeout=20):
                    time.sleep(account_export.MAX_SECONDS + 0.5)
                self.release.set()

            threading.Thread(target=let_go).start()
            broken = self.cut_off(base)
            self.assertTrue(broken.startswith(b"PK"))
            # What the page looks for before it saves the file.
            self.assertFalse(broken[-22:].startswith(b"PK\x05\x06"))
            with self.assertRaises(zipfile.BadZipFile):
                zipfile.ZipFile(io.BytesIO(broken))
        self.assertEqual(account_export._exporting, set())


if __name__ == "__main__":
    unittest.main()
