"""An account's own address gets a signed request when one of its runs ends (api/webhooks.py).

The receiver here is a real TLS server on this machine with a certificate for
the address's name. Only the look-up and the last step of connecting are
replaced: what the code asks to connect to is recorded, and the connection
goes to that server. Nothing is sent to the internet.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import socket
import ssl
import threading
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import anyio
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from academic_agent.run_presence import working_on
from api import account_backup, account_keys, accounts, main, runs, webhooks
from tests.test_run_notices import EMAIL, PASSWORD, _Case

HOST = "hooks.example.com"
SECRET_PATH = "/in/capability-3f9a?token=77"
ADDRESS = f"https://{HOST}{SECRET_PATH}"
PUBLIC_IP = "93.184.216.34"
OTHER_PUBLIC_IP = "1.1.1.1"
NEW_PASSWORD = "another sufficiently long password"
_OK = b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"


def _certificate(name: str, folder: Path) -> Path:
    """A self-signed certificate for `name`, with its key, in one file."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256()))
    path = folder / f"{name}.pem"
    path.write_bytes(
        certificate.public_bytes(serialization.Encoding.PEM)
        + key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()))
    return path


class _Receiver:
    """A TLS server that keeps each request it gets and answers with `self.answer`.

    `answer` is the bytes to send, or a function that is given the connection.
    """

    def __init__(self, certificate: Path):
        self.answer = _OK
        self.requests: list[tuple[str, dict[str, str], bytes]] = []
        self._context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._context.load_cert_chain(certificate)
        self._socket = socket.create_server(("127.0.0.1", 0))
        self.port = self._socket.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self):
        self._socket.close()

    def _serve(self):
        while True:
            try:
                connection, _ = self._socket.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(connection,), daemon=True).start()

    @staticmethod
    def _more(tls) -> bytes:
        data = tls.recv(65536)
        if not data:
            raise ConnectionError("the client hung up")
        return data

    def _handle(self, connection):
        try:
            with self._context.wrap_socket(connection, server_side=True) as tls:
                received = b""
                while b"\r\n\r\n" not in received:
                    received += self._more(tls)
                head, _, body = received.partition(b"\r\n\r\n")
                first, *lines = head.decode("ascii").split("\r\n")
                headers = {name.lower(): value for name, value in (line.split(": ", 1) for line in lines)}
                while len(body) < int(headers["content-length"]):
                    body += self._more(tls)
                self.requests.append((first, headers, body))
                if callable(self.answer):
                    self.answer(tls)
                else:
                    tls.sendall(self.answer)
        except OSError:     # a client that refuses the certificate, or hangs up
            pass


class _WebhookCase(_Case):
    """Webhooks on, one signed-up account with a verified address, and a receiver."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._certificates = TemporaryDirectory()
        cls.addClassCleanup(cls._certificates.cleanup)
        folder = Path(cls._certificates.name)
        cls.certificate = _certificate(HOST, folder)
        cls.other_certificate = _certificate("other.example.com", folder)

    def setUp(self):
        super().setUp()
        os.environ["ACCOUNT_WEBHOOKS"] = "1"        # undone with the rest of the environment
        account_keys._forget_secret()
        self.addCleanup(account_keys._forget_secret)
        self.names = {HOST: [PUBLIC_IP]}
        self.looked_up: list[str] = []
        self.connected: list[tuple[str, int]] = []
        self.receiver = self._receiver(self.certificate)
        trusted = ssl.create_default_context(cafile=str(self.certificate))
        trusted.load_verify_locations(str(self.other_certificate))

        def look_up(host):
            self.looked_up.append(host)
            return list(self.names.get(host, []))

        connect = anyio.connect_tcp

        async def connect_here(remote_host, remote_port, **options):
            self.connected.append((remote_host, remote_port))
            return await connect("127.0.0.1", self.receiver.port, **options)

        for patcher in (patch.object(webhooks, "_look_up", look_up), patch.object(anyio, "connect_tcp", connect_here),
                        patch.object(webhooks, "_tls", lambda: trusted)):
            patcher.start()
            self.addCleanup(patcher.stop)
        token, self.owner = self._signup(notify=False)
        self.auth = self._bearer(token)
        self.user = accounts.session_user(token)
        self._verify()

    def _receiver(self, certificate) -> _Receiver:
        receiver = _Receiver(certificate)
        self.addCleanup(receiver.close)
        return receiver

    def _verify(self, verified_at=1):
        with accounts._database() as db, db:
            db.execute("UPDATE users SET verified_at = ? WHERE id = ?", (verified_at, self.user.id))

    def _put(self, address=ADDRESS, password=PASSWORD, headers=None):
        return self.client.put("/api/auth/webhook", json={"address": address, "password": password},
                               headers=headers or self.auth)

    def _save(self, address=ADDRESS, *, hours_ago=1) -> str:
        """Save an address as of some time ago, so that the runs made here ended after it."""
        answer = self._put(address)
        self.assertEqual(answer.status_code, 200, answer.text)
        with accounts._database() as db, db:
            db.execute("UPDATE account_webhooks SET created_at = created_at - ? WHERE user_id = ?",
                       (hours_ago * 3600, self.user.id))
        return answer.json()["secret"]

    def _status(self) -> dict:
        answer = self.client.get("/api/auth/webhook", headers=self.auth)
        self.assertEqual(answer.status_code, 200, answer.text)
        return answer.json()

    def _round(self, **later):
        asyncio.run(webhooks.send_round(now=datetime.now(UTC) + timedelta(**later)))

    def _decision(self, run_id) -> str | None:
        path = self.outputs / run_id / ".webhook"
        return json.loads(path.read_text(encoding="utf-8"))["outcome"] if path.exists() else None


class RouteTests(_WebhookCase):
    def test_the_secret_is_shown_once_and_a_second_address_replaces_both(self):
        self.assertEqual(self._status(), {"address": None, "last_tried_at": None, "last_result": None,
                                          "last_status": None})
        answer = self._put()
        self.assertEqual(answer.status_code, 200, answer.text)
        self.assertEqual(answer.headers["cache-control"], "no-store")
        self.assertEqual(answer.json()["address"], ADDRESS)
        secret = answer.json()["secret"]
        self.assertTrue(secret.startswith("whsec_"))
        self.assertEqual(len(base64.b64decode(secret.removeprefix("whsec_"), validate=True)), 32)
        self.assertEqual(self._status()["address"], ADDRESS)
        self.assertNotIn(secret, self.client.get("/api/auth/webhook", headers=self.auth).text)

        second = self._put(f"https://{HOST}/second").json()
        self.assertNotEqual(second["secret"], secret)
        self.assertEqual(self._status()["address"], f"https://{HOST}/second")
        with accounts._database() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM account_webhooks").fetchone()[0], 1)

        for _ in range(2):
            self.assertEqual(self.client.delete("/api/auth/webhook", headers=self.auth).status_code, 204)
        self.assertIsNone(self._status()["address"])

    def test_off_unless_turned_on_and_read_when_needed(self):
        run_id = self._run(self.owner)
        self._save()
        for setting in ({"ACCOUNT_WEBHOOKS": ""}, {"ACCOUNT_WEBHOOKS": "0"}, {"PUBLIC_URL": ""}):
            with self.subTest(setting=setting), patch.dict("os.environ", setting):
                self.assertEqual(self._put().status_code, 404)
                self.assertEqual(self.client.get("/api/auth/webhook", headers=self.auth).status_code, 404)
                self.assertEqual(self.client.delete("/api/auth/webhook", headers=self.auth).status_code, 404)
                self._round()
                self.assertIsNone(self._decision(run_id))
        self.assertEqual(self.receiver.requests, [])
        self._round()
        self.assertEqual(self._decision(run_id), "sent")

    def test_only_a_signed_in_session_with_the_password_and_a_verified_email_may_save(self):
        self.assertEqual(self.client.put("/api/auth/webhook", json={"address": ADDRESS, "password": PASSWORD})
                         .status_code, 401)
        wrong = self._put(password="not the password at all")
        self.assertEqual((wrong.status_code, wrong.headers["x-error-code"]), (401, "invalid_credentials"))
        self._verify(None)
        unverified = self._put()
        self.assertEqual((unverified.status_code, unverified.headers["x-error-code"]), (403, "email_unverified"))
        self.assertEqual(self.looked_up, [], "no name is looked up for a request that is refused anyway")
        self.assertIsNone(webhooks.load(self.user))

    def test_an_access_token_may_call_none_of_the_routes(self):
        with patch.dict("os.environ", {"ACCOUNT_TOKENS": "1"}):
            account_keys.save(self.user, provider="deepseek", model="deepseek-chat", llm_api_key="fixture-llm-key",
                              search="tavily", search_api_key="fixture-search-key")
            made = self.client.post("/api/auth/tokens", headers=self.auth,
                                    json={"name": "program", "permission": "run", "password": PASSWORD})
            self.assertEqual(made.status_code, 201, made.text)
            token = self._bearer(made.json()["token"])
            for answer in (self._put(headers=token), self.client.get("/api/auth/webhook", headers=token),
                           self.client.delete("/api/auth/webhook", headers=token)):
                self.assertEqual((answer.status_code, answer.headers["x-error-code"]), (403, "token_not_allowed"))

    def test_an_account_that_changed_during_the_look_up_saves_nothing(self):
        confirmed = accounts.confirm_password(self.user, PASSWORD)
        for change, undo in (
            ("UPDATE users SET password_hash = 'x' WHERE id = ?", ("password_hash", confirmed)),
            ("UPDATE users SET email = 'new@example.com' WHERE id = ?", ("email", EMAIL)),
            ("UPDATE users SET disabled = 1 WHERE id = ?", ("disabled", 0)),
            ("UPDATE users SET verified_at = NULL WHERE id = ?", ("verified_at", 1)),
        ):
            with self.subTest(change=change):
                with accounts._database() as db, db:
                    db.execute(change, (self.user.id,))
                with self.assertRaises(accounts.AccountError) as refused:
                    webhooks.save(self.user, ADDRESS, confirmed_password_hash=confirmed)
                self.assertEqual(refused.exception.code, "invalid_credentials")
                with accounts._database() as db, db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM account_webhooks").fetchone()[0], 0)
                    db.execute(f"UPDATE users SET {undo[0]} = ? WHERE id = ?", (undo[1], self.user.id))


class RequestTests(_WebhookCase):
    def test_a_receiver_can_check_the_request_from_the_secret_alone(self):
        secret = self._save()
        ended = datetime(2026, 12, 31, 8, 0, 0, tzinfo=UTC)
        run_id = self._run(self.owner, topic="Perovskite solar cells", started=ended - timedelta(minutes=15),
                           ended=ended)
        with accounts._database() as db, db:
            db.execute("UPDATE account_webhooks SET created_at = ?", (int(ended.timestamp()) - 60,))
        before = int(time.time())
        asyncio.run(webhooks.send_round(now=ended + timedelta(seconds=20)))
        (first, headers, body), = self.receiver.requests

        self.assertEqual(first, f"POST {SECRET_PATH} HTTP/1.1")
        self.assertEqual(headers["host"], HOST)
        self.assertEqual(headers["content-type"], "application/json")
        # The receiver's side of Standard Webhooks, written out.
        self.assertEqual(headers["webhook-id"], run_id)
        self.assertTrue(before <= int(headers["webhook-timestamp"]) <= int(time.time()))
        signed = headers["webhook-id"].encode() + b"." + headers["webhook-timestamp"].encode() + b"." + body
        expected = hmac.new(base64.b64decode(secret[len("whsec_"):]), signed, hashlib.sha256).digest()
        self.assertEqual(headers["webhook-signature"], "v1," + base64.b64encode(expected).decode())
        self.assertEqual(json.loads(body), {
            "type": "assessment.ended", "timestamp": "2026-12-31T08:00:00Z",
            "data": {"run_id": run_id, "state": "completed",
                     "result_url": f"https://aca.example.com/api/runs/{run_id}/result"}})

        status = self._status()
        self.assertEqual((status["last_result"], status["last_status"]), ("received", 200))
        self.assertGreaterEqual(datetime.fromisoformat(status["last_tried_at"]).timestamp(), before)
        self._round()
        self.assertEqual(len(self.receiver.requests), 1, "told once")

    def test_every_way_a_run_ends_is_told_and_a_going_run_is_not(self):
        self._save()
        ended = {self._run(self.owner, state=state): state for state in ("completed", "failed", "cancelled", "timeout")}
        going = self._run(self.owner, state="running", terminal=False)
        self._run(None)
        worker = runs._Handle(run_id=going, topic="", proc=runs._PendingProcess())
        with patch.dict(runs._registry, {going: worker}):
            self._round()
        told = {json.loads(body)["data"]["run_id"]: json.loads(body)["data"]["state"]
                for _, _, body in self.receiver.requests}
        self.assertEqual(told, ended)
        self.assertIsNone(self._decision(going))
        self._end(going)
        self._round()
        self.assertEqual(self._decision(going), "sent")

    def test_a_run_stopped_by_a_restart_is_told_as_failed(self):
        self._save()
        run_id = self._run(self.owner, state="running", terminal=False)
        with working_on(self.outputs / run_id):
            pass
        restarted = datetime.now(UTC) + timedelta(seconds=2)
        with patch.object(runs, "_SERVER_STARTED_AT", restarted):
            self._round(seconds=5)
            self._round(seconds=40)
        (_, _, body), = self.receiver.requests
        self.assertEqual(json.loads(body)["data"]["state"], "failed")
        self.assertEqual(json.loads(body)["timestamp"], restarted.strftime("%Y-%m-%dT%H:%M:%SZ"))

    def test_a_run_whose_worker_was_killed_is_told_as_failed(self):
        """It leaves no record of its end, and no restart follows that would explain it."""
        self._save()
        run_id = self._run(self.owner, state="running", terminal=False, started=datetime.now(UTC) + timedelta(seconds=1))
        before = datetime.now(UTC).replace(microsecond=0)
        self._round()
        self._round()
        (_, _, body), = self.receiver.requests
        sent = json.loads(body)
        self.assertEqual((sent["data"]["run_id"], sent["data"]["state"]), (run_id, "failed"))
        self.assertGreaterEqual(datetime.fromisoformat(sent["timestamp"]), before)

    def test_a_redirect_is_a_failed_try_and_is_not_followed(self):
        self._save()
        run_id = self._run(self.owner)
        self.receiver.answer = (b"HTTP/1.1 307 Temporary Redirect\r\nLocation: https://elsewhere.example.com/\r\n"
                                b"Content-Length: 0\r\n\r\n")
        self._round()
        self.assertEqual(len(self.receiver.requests), 1)
        self.assertEqual(self.looked_up, [HOST, HOST], "saved and sent, and the other name never looked up")
        self.assertEqual(self._decision(run_id), "waiting")
        self.assertEqual((self._status()["last_result"], self._status()["last_status"]), ("not_accepted", 307))

    def test_a_server_that_answers_one_byte_at_a_time_runs_out_of_time(self):
        self._save()
        run_id = self._run(self.owner)
        stop = threading.Event()
        self.addCleanup(stop.set)

        def drip(tls):
            for byte in _OK * 100:
                if stop.wait(0.05):
                    return
                tls.sendall(bytes([byte]) if byte != 10 else b"X")      # never the end of the headers

        self.receiver.answer = drip
        with patch.object(webhooks, "TRY_SECONDS", 1):
            began = time.monotonic()
            self._round()
            self.assertLess(time.monotonic() - began, 8)
        self.assertEqual(len(self.receiver.requests), 1)
        self.assertEqual(self._status()["last_result"], "timed_out")
        self.assertEqual(self._decision(run_id), "waiting")

    def test_the_body_of_an_answer_is_not_waited_for(self):
        self._save()
        run_id = self._run(self.owner)
        stop = threading.Event()
        self.addCleanup(stop.set)

        def endless(tls):
            tls.sendall(b"HTTP/1.1 202 Accepted\r\nContent-Length: 1000000\r\n\r\n")
            stop.wait(30)

        self.receiver.answer = endless
        self._round()
        self.assertEqual(self._decision(run_id), "sent")
        self.assertEqual(self._status()["last_status"], 202)

    def test_a_certificate_for_another_name_is_refused(self):
        self._save()
        run_id = self._run(self.owner)
        self.receiver = self._receiver(self.other_certificate)
        self._round()
        self.assertEqual(self.connected, [(PUBLIC_IP, 443)])
        self.assertEqual(self.receiver.requests, [])
        self.assertEqual((self._status()["last_result"], self._decision(run_id)), ("no_connection", "waiting"))


class TlsSettingsTests(_Case):
    def test_certificates_are_checked_in_use(self):
        """The other tests replace the context, to trust their own server."""
        context = webhooks._tls()
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)


class AddressTests(_WebhookCase):
    SHAPES = (f"http://{HOST}/", f"https://{HOST}:8443/", f"https://user@{HOST}/", f"https://user:pw@{HOST}/",
              "https://", HOST, "", "https://[::1]/", "https://[64:ff9b::a00:1]/", f"ftp://{HOST}/",
              f"https://{HOST}/{'a' * 500}", "https://a b/", f"https://{HOST}/\ud800",
              "https://xn--/", "https://xn--a.example.com/")
    INTERNAL = ("127.0.0.1", "10.0.0.1", "169.254.169.254", "100.64.0.1", "224.0.0.1")

    def _assert_refused(self, address, *never):
        # Written out, because the client's own encoder refuses half a character.
        answer = self.client.put("/api/auth/webhook", content=json.dumps({"address": address, "password": PASSWORD}),
                                 headers={**self.auth, "Content-Type": "application/json"})
        self.assertEqual((answer.status_code, answer.headers.get("x-error-code")), (422, "webhook_address_refused"),
                         f"{address}: {answer.text}")
        for ip in never:
            self.assertNotIn(ip, answer.text)
        self.assertIsNone(webhooks.load(self.user))

    def test_what_may_not_be_saved(self):
        for address in self.SHAPES:
            with self.subTest(address=address[:60]):
                self._assert_refused(address)
        for found in (*([ip] for ip in self.INTERNAL), [PUBLIC_IP, "10.0.0.1"], ["10.0.0.1", PUBLIC_IP], []):
            with self.subTest(found=found):
                self.names[HOST] = found
                self._assert_refused(ADDRESS, *found)
        self.assertEqual(self.connected, [])

    def test_the_same_is_refused_before_a_try(self):
        """An address that was fine when it was saved, or that got into the database another way."""
        for address, found in (*((shape, [PUBLIC_IP]) for shape in self.SHAPES if shape.isprintable()),
                               *((ADDRESS, [ip]) for ip in self.INTERNAL),
                               (ADDRESS, [PUBLIC_IP, "10.0.0.1"]), (ADDRESS, [])):
            with self.subTest(address=address[:60], found=found):
                self.names[HOST] = [PUBLIC_IP]
                self._save()
                with accounts._database() as db, db:
                    db.execute("UPDATE account_webhooks SET address = ?", (address,))
                self.names[HOST] = found
                run_id = self._run(self.owner)
                self._round()
                self.assertEqual(self._decision(run_id), "waiting")
                self.assertEqual(self._status()["last_result"], "address_refused")
                (self.outputs / run_id / ".webhook").write_text("{}", encoding="utf-8")
        self.assertEqual(self.connected, [])
        self.assertEqual(self.receiver.requests, [])

    def test_the_longest_address_and_the_named_port_are_allowed(self):
        longest = f"https://{HOST}:443/"
        longest += "a" * (500 - len(longest))
        self.assertEqual(self._put(longest).status_code, 200)
        self.assertEqual(self._put(longest + "a").status_code, 422)

    def test_the_request_goes_to_the_checked_address_whatever_the_name_leads_to_next(self):
        self._save()
        self._run(self.owner)
        answers = iter([[OTHER_PUBLIC_IP], ["127.0.0.1"], ["127.0.0.1"]])
        with patch.object(webhooks, "_look_up", lambda host: next(answers)):
            self._round()
        self.assertEqual(self.connected, [(OTHER_PUBLIC_IP, 443)], "an IP address, so there is no second look-up")
        self.assertEqual(len(self.receiver.requests), 1)
        self.assertEqual(self.receiver.requests[0][1]["host"], HOST)


class LookUpTests(_Case):
    def test_only_ipv4_is_asked_for(self):
        found = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in (PUBLIC_IP, PUBLIC_IP, "10.0.0.1")]
        with patch.object(webhooks.socket, "getaddrinfo", return_value=found) as asked:
            self.assertEqual(webhooks._look_up(HOST), [PUBLIC_IP, "10.0.0.1"])
        asked.assert_called_once_with(HOST, 443, socket.AF_INET, socket.SOCK_STREAM)
        with patch.object(webhooks.socket, "getaddrinfo", side_effect=socket.gaierror("no such name")):
            self.assertEqual(webhooks._look_up(HOST), [])

    def test_a_number_written_another_way_is_still_an_internal_address(self):
        """No look-up leaves the machine for these: the system reads them as 127.0.0.1."""
        for written in ("127.0.0.1", "127.1", "2130706433"):
            with self.subTest(written=written), self.assertRaises(webhooks.AddressRefused):
                asyncio.run(webhooks.check_address(accounts.User(1, EMAIL), f"https://{written}/"))


class TryTests(_WebhookCase):
    def test_three_tries_at_their_times_and_no_fourth(self):
        self._save()
        run_id = self._run(self.owner)
        self.receiver.answer = b"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 0\r\n\r\n"
        # When the round runs, and how many requests there are after it.
        for seconds, requests in ((0, 1), (59, 1), (75, 2), (75 + 599, 2), (75 + 615, 3), (7200, 3)):
            self._round(seconds=seconds)
            self.assertEqual(len(self.receiver.requests), requests, f"after {seconds} s")
        self.assertEqual(self._decision(run_id), "failed")
        self.assertEqual({headers["webhook-id"] for _, headers, _ in self.receiver.requests}, {run_id})
        self.assertEqual(len({body for _, _, body in self.receiver.requests}), 1)
        self.assertEqual((self._status()["last_result"], self._status()["last_status"]), ("not_accepted", 500))

    def test_a_restart_between_tries_goes_on_counting(self):
        secret = self._save()
        run_id = self._run(self.owner)
        self.receiver.answer = b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n"
        for number, seconds in enumerate((0, 90, 900, 2000, 4000), start=1):
            account_keys._forget_secret()           # what a restart forgets
            with patch.object(runs, "_SERVER_STARTED_AT", datetime.now(UTC) + timedelta(seconds=seconds)):
                self._round(seconds=seconds)
            self.assertEqual(len(self.receiver.requests), min(number, 3))
        self.assertEqual(self._decision(run_id), "failed")
        _, headers, body = self.receiver.requests[-1]
        signed = f"{run_id}.{headers['webhook-timestamp']}.".encode() + body
        digest = hmac.new(base64.b64decode(secret[6:]), signed, hashlib.sha256).digest()
        self.assertEqual(headers["webhook-signature"], "v1," + base64.b64encode(digest).decode())

    def test_a_server_that_stops_during_a_try_has_used_it(self):
        self._save()
        run_id = self._run(self.owner)

        async def stopped(*_):
            raise asyncio.CancelledError

        for seconds in (0, 90, 900):
            with patch.object(webhooks, "_post", stopped), self.assertRaises(asyncio.CancelledError):
                self._round(seconds=seconds)
            self.assertEqual(self._decision(run_id), "waiting")
        self._round(seconds=5000)
        self.assertEqual(self._decision(run_id), "failed")
        self.assertEqual(self.receiver.requests, [])

    def test_an_address_removed_or_replaced_between_tries_ends_them(self):
        for change in ("removed", "replaced"):
            with self.subTest(change=change):
                self._save()
                run_id = self._run(self.owner)
                self.receiver.answer = b"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 0\r\n\r\n"
                self.receiver.requests.clear()
                self._round()
                self.assertEqual(len(self.receiver.requests), 1)
                self.receiver.answer = _OK
                if change == "removed":
                    self.client.delete("/api/auth/webhook", headers=self.auth)
                else:
                    self._save(f"https://{HOST}/new")       # even one that says it was there before the run ended
                self._round(seconds=90)
                self.assertEqual(len(self.receiver.requests), 1)
                self.assertEqual(self._decision(run_id), "no_address")

    def test_an_address_removed_during_the_round_is_not_called(self):
        """The round finds its runs first; each address is read again just before its request."""
        self._save()
        run_id = self._run(self.owner)
        find = webhooks._candidates

        def found_then_removed(now):
            found = find(now)
            webhooks.remove(self.user)
            return found

        with patch.object(webhooks, "_candidates", found_then_removed):
            self._round()
        self.assertEqual((self.receiver.requests, self._decision(run_id)), ([], "no_address"))

    def test_old_runs_are_marked_and_not_told(self):
        before = self._run(self.owner)
        self._round()
        self.assertEqual(self._decision(before), "no_address")
        between = self._run(self.owner)             # ended before the address, and no round has seen it
        self.assertEqual(self._put().status_code, 200)
        self._round()
        self.assertEqual(self._decision(between), "no_address")
        self._save(hours_ago=72)
        now = datetime.now(UTC)
        long_ago = self._run(self.owner, started=now - timedelta(hours=26), ended=now - timedelta(hours=25))
        self._round()
        self.assertEqual(self._decision(long_ago), "stale")
        self.assertEqual(self.receiver.requests, [])
        self._round()
        self.assertEqual(self.receiver.requests, [])

    def test_nothing_is_sent_when_the_try_cannot_be_counted(self):
        self._save()
        self._run(self.owner)
        with patch.object(webhooks.os, "replace", side_effect=OSError("disk full")), \
                self.assertLogs("api.webhooks", level="WARNING"):
            self._round()
        self.assertEqual(self.receiver.requests, [])
        self._round()
        self.assertEqual(len(self.receiver.requests), 1)

    def test_a_secret_that_cannot_be_opened_sends_nothing(self):
        self._save()
        run_id = self._run(self.owner)
        with patch.dict("os.environ", {"ACCOUNT_KEYS_SECRET": "another sealing secret"}), \
                self.assertLogs("api.webhooks", level="WARNING"):
            self._round()
        self.assertEqual((self.receiver.requests, self._decision(run_id)), ([], "no_secret"))


class RemovalTests(_WebhookCase):
    """The address goes wherever the account's access tokens go."""

    def _change_email(self):
        _, _, token = accounts.request_email_change(self.user, "new@example.com", PASSWORD,
                                                       now=time.time() + 3600)
        accounts.confirm_email_change(token)

    def _reset_by_link(self):
        _, token = accounts.issue_password_reset(EMAIL)
        accounts.redeem_reset_link(token, NEW_PASSWORD)

    def _restore(self):
        copy = Path(self._tmp.name) / "copy.sqlite3"
        account_backup.backup(copy)
        account_backup.restore(copy)

    def _assert_removed_by(self, event):
        self._save()
        self.assertIsNotNone(webhooks.load(self.user))
        event()
        self.assertIsNone(webhooks.load(self.user))

    def test_changing_the_password(self):
        self._assert_removed_by(lambda: accounts.change_password(self.user, PASSWORD, NEW_PASSWORD))

    def test_resetting_the_password_with_a_link(self):
        self._assert_removed_by(self._reset_by_link)

    def test_the_operator_resetting_the_password(self):
        self._assert_removed_by(lambda: accounts.reset_password(EMAIL, NEW_PASSWORD))

    def test_changing_the_email_address(self):
        self._assert_removed_by(self._change_email)

    def test_disabling_the_account(self):
        self._assert_removed_by(lambda: accounts.set_disabled(EMAIL, True))

    def test_deleting_the_account(self):
        self._assert_removed_by(lambda: accounts.delete_account(self.user, PASSWORD))

    def test_restoring_a_backup(self):
        self._assert_removed_by(self._restore)


class SecrecyTests(_WebhookCase):
    def test_a_failed_try_is_logged_where_the_operator_sees_it(self):
        """Nothing sets up logging for the service, so a line below a warning is not shown."""
        self._save()
        run_id = self._run(self.owner)
        self.receiver.answer = b"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 0\r\n\r\n"
        with self.assertLogs("api.webhooks", level="WARNING") as logged:
            self._round()
        self.assertEqual([record.getMessage() for record in logged.records],
                         [f"Webhook of account {self.user.id} for {run_id}, try 1: not_accepted (500)"])

    def test_the_secret_and_the_path_stay_out_of_the_logs_and_the_secret_out_of_the_database(self):
        records: list[str] = []
        handler = logging.Handler(level=logging.DEBUG)
        handler.emit = lambda record: records.append(handler.format(record))
        root = logging.getLogger()
        level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.setLevel, level)
        self.addCleanup(root.removeHandler, handler)

        secret = self._save()
        run_id = self._run(self.owner)
        self._round()
        self.names[HOST] = ["10.0.0.1"]
        refused = self._run(self.owner)
        self._round()
        self.assertEqual((self._decision(run_id), self._decision(refused)), ("sent", "waiting"))

        logged = "\n".join(records)
        own = [line for line in records if line.startswith("Webhook of account")]
        self.assertEqual(own, [f"Webhook of account {self.user.id} for {run_id}, try 1: received (200)",
                               f"Webhook of account {self.user.id} for {refused}, try 1: address_refused"])
        key = base64.b64decode(secret[6:])
        for private in (secret, secret[6:], repr(key)[2:-1], "capability-3f9a", "token=77"):
            self.assertNotIn(private, logged)
        with closing(accounts.sqlite3.connect(os.environ["ACCOUNTS_DB"])) as db:
            db.execute("PRAGMA wal_checkpoint")
        stored = b"".join(path.read_bytes() for path in Path(self._tmp.name).glob("accounts.sqlite3*")
                          if not path.name.endswith(account_keys.SECRET_SUFFIX))
        self.assertIn(HOST.encode(), stored)
        for private in (secret.encode(), secret[6:].encode(), key, key.hex().encode()):
            self.assertNotIn(private, stored)


class LoopTests(_WebhookCase):
    def _watch_the_loop(self, seconds=20.0) -> int:
        """Run the maintenance loop with nothing else to do until it has checked for late runs ten times."""
        checks = []

        async def until_checked():
            loop = asyncio.create_task(main._reaper())
            deadline = time.monotonic() + seconds
            while len(checks) < 10 and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            loop.cancel()
            await asyncio.gather(loop, return_exceptions=True)
            await main._stop_webhook_round()

        idle = {"prune_old": main.papers, "_prune_receipts": main, "prune": main.auxiliary_usage,
                "run_schedule": main.account_backup, "prune_expired_runs": runs}
        patchers = [patch.object(module, name, lambda **_: []) for name, module in idle.items()]
        patchers += [patch.object(runs, "reap_timeouts", lambda: checks.append(1)),
                     patch.object(main, "_REAP_INTERVAL_SECONDS", 0), patch.object(main, "_maintenance_checks", {}),
                     patch.object(main, "_maintenance_timings", {}), patch.object(main, "_webhook_round", None)]
        for patcher in patchers:
            patcher.start()
        try:
            asyncio.run(until_checked())
        finally:
            for patcher in patchers:
                patcher.stop()
        return len(checks)

    def test_a_slow_receiver_does_not_delay_the_check_for_late_runs(self):
        self._save()
        for _ in range(8):
            self._run(self.owner)
        release = threading.Event()
        self.addCleanup(release.set)
        self.receiver.answer = lambda tls: release.wait(30)
        rounds = []
        send = webhooks.send_round

        async def counted():
            rounds.append(1)
            await send()

        with patch.object(webhooks, "send_round", counted):
            self.assertGreaterEqual(self._watch_the_loop(), 10)
        self.assertEqual(len(rounds), 1, "no second round while one is going")

    def test_a_look_up_that_hangs_does_not_delay_it_either(self):
        """It cannot be interrupted, so it may not hold a thread the maintenance stages need."""
        self._save()
        for _ in range(webhooks.MAX_AT_ONCE):
            self._run(self.owner)
        release = threading.Event()
        self.addCleanup(release.set)
        held = []

        def hang(_host):
            held.append(threading.current_thread().name)
            release.wait(30)
            return []

        with patch.object(webhooks, "_look_up", hang):
            self.assertGreaterEqual(self._watch_the_loop(), 10)
        self.assertTrue(held)
        self.assertTrue(all(name.startswith("webhook-lookup") for name in held), held)

    def test_the_service_stops_the_round_when_it_shuts_down(self):
        stopped = []

        async def endless():
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                stopped.append(1)
                raise

        async def start_and_stop():
            async with main._lifespan(main.app):
                main._start_webhook_round()
                await asyncio.sleep(0.01)

        with patch.object(webhooks, "send_round", endless), patch.object(runs, "shutdown_all"):
            asyncio.run(start_and_stop())
        self.assertEqual(stopped, [1])
        self.assertIsNone(main._webhook_round)

    def test_slow_look_ups_while_saving_are_one_for_each_account_and_cost_no_try(self):
        self._save()
        run_id = self._run(self.owner)
        release = threading.Event()
        self.addCleanup(release.set)

        def slow(host):
            if host == "slow.example.com":
                release.wait(30)
            return [PUBLIC_IP]

        with patch.object(webhooks, "_look_up", slow):
            with patch.object(webhooks, "TRY_SECONDS", 0.2):
                first, second = self._put("https://slow.example.com/"), self._put()
            self._round()
            self.assertEqual((first.status_code, first.headers["x-error-code"]), (422, "webhook_address_refused"))
            self.assertEqual((second.status_code, second.headers["x-error-code"]), (429, "rate_limited"))
            self.assertEqual(self._decision(run_id), "sent")
            release.set()
            deadline = time.monotonic() + 10
            while webhooks._saving and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(self._put().status_code, 200)

    def test_a_round_sends_to_five_at_once(self):
        """Every request is held until five are in, so a slow disk cannot make them miss each other."""
        self._save()
        sent = [self._run(self.owner) for _ in range(12)]
        most = []

        async def held_round():
            five, sixth, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
            going = 0

            async def post(*_):
                nonlocal going
                going += 1
                most.append(going)
                if going == 5:
                    five.set()
                elif going > 5:
                    sixth.set()
                await release.wait()
                going -= 1
                return 200

            with patch.object(webhooks, "_post", post):
                sending = asyncio.create_task(webhooks.send_round())
                try:
                    async with asyncio.timeout(60):
                        await five.wait()
                    # The rest wait for a place now. One that should not have it gets a moment to show up.
                    with self.assertRaises(TimeoutError, msg="a sixth request started"):
                        await asyncio.wait_for(sixth.wait(), 0.5)
                finally:
                    release.set()
                    await asyncio.wait_for(sending, 60)

        with patch.object(webhooks, "TRY_SECONDS", 300):     # a held request is not to time out by itself
            asyncio.run(held_round())
        self.assertEqual(max(most), 5)
        self.assertEqual({self._decision(run_id) for run_id in sent}, {"sent"})

    def test_one_runs_fault_does_not_cost_the_others_their_request(self):
        self._save()
        good, bad = self._run(self.owner), self._run(self.owner)
        end_of = webhooks._end_of

        def broken(run_id, now):
            if run_id == bad:
                raise RuntimeError("damaged")
            return end_of(run_id, now)

        with patch.object(webhooks, "_end_of", broken), self.assertLogs("api.webhooks", level="ERROR"):
            self._round()
        self.assertEqual(self._decision(good), "sent")
