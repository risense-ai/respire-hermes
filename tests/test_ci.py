"""Provider tests with a scoped RPC fixture and all external calls denied."""
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
ENTRY_ID = "cccccccc-cccc-cccc-cccc-cccccccccccc"
PARENT_ID = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
SCOPE = {"account_id": "fixture-account", "instance_id": "fixture-runtime", "generation": 3}


def audit(event, args):
    if event.startswith("socket.") or event in ("subprocess.Popen", "os.system", "os.exec", "os.posix_spawn"):
        raise AssertionError(f"Unexpected external action: {event}")


class Provider(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.calls = []
        self.records = {PARENT_ID: {"id": PARENT_ID, "title": "Parent", "content": "Parent body"}}
        self.mode = "ok"
        self.receipt = None
        spec = importlib.util.spec_from_file_location("hermes_ci_provider", ROOT / "__init__.py")
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.original_send = self.mod.Runtime._send
        fixture = patch.object(self.mod.Runtime, "_send", side_effect=self.rpc)
        fixture.start()
        self.addCleanup(fixture.stop)
        # Fixture credentials stay in memory and never touch the user's Runtime root.
        env = patch.dict(os.environ, {"RSRS_DATA_DIR": str(self.home), "RSRS_RPC_TOKEN": "fixture-bearer"})
        env.start()
        self.addCleanup(env.stop)
        self.provider = self.mod.RespireMemoryProvider()
        self.provider._hermes_home = str(self.home)

    def rpc(self, base, path, method="GET", body=None, timeout=None, **kwargs):
        assert base.startswith("http://127.0.0.1:")
        if path == "/v1/health":
            return {**SCOPE, "status": "ready", "capabilities": None if self.mode == "wrong_identity" else ["openapi.v1"],
                    "workspace_mode": "readonly" if self.mode == "readonly" else "normal"}
        labels = {"/v1/memories/recall": "recall", "/v1/memories/candidates": "candidates",
                  "/v1/memories": "remember", "/v1/diary": "diary"}
        label = labels.get(path, path.removeprefix("/v1/"))
        if path.startswith("/v1/memories/receipts/"):
            label = "receipt"
        elif path.startswith("/v1/memories/resolve?"):
            label = "resolve"
        elif path.startswith("/v1/memories/") and method == "GET":
            label = "chain" if path.endswith("/chain") else "show"
        elif path.startswith("/v1/diary?date="):
            label = "diary-read"
        self.calls.append(label)
        if path == "/v1/memories/recall":
            assert body["query"] and body["top_k"] > 0 and "expected_scope" not in body
            if self.mode == "dead":
                raise self.mod.RuntimeErrorResponse("transport_error", "offline")
            memory = dict(self.records[PARENT_ID])
            if self.mode == "wrong_identity":
                memory["id"] = "invalid"
            return {"hits": [] if self.mode == "miss" else [{"memory": memory, "score": 0.9}]}
        if path.startswith("/v1/memories/resolve?"):
            from urllib.parse import parse_qs, urlsplit
            prefix = parse_qs(urlsplit(path).query)["prefix"][0]
            matches = [key for key in self.records if key.startswith(prefix)]
            if len(matches) != 1:
                raise self.mod.RuntimeErrorResponse("http_error", "ambiguous or missing", 409)
            return {"id": matches[0]}
        if path.startswith("/v1/memories/receipts/"):
            assert path.endswith(self.receipt["operation_id"])
            return self.receipt
        if path.startswith("/v1/memories/") and method == "GET":
            if path.endswith("/chain"):
                return {"ancestors": [], "descendants": [], "entry": self.records[PARENT_ID]}
            return self.records[path.rsplit("/", 1)[-1]]
        if path == "/v1/memories/candidates":
            assert body["content"] and "expected_scope" not in body and timeout == 90000
            if self.mode == "index_pending":
                raise self.mod.RuntimeErrorResponse("http_error", "index_pending", 503)
            return {"merge": [{"entry": {"id": ENTRY_ID}}] if ENTRY_ID in self.records else [], "parent": []}
        if path == "/v1/memories" and method == "POST":
            assert body["expected_scope"] == SCOPE
            assert body["operation_id"] == body["idempotency_key"]
            self.records[ENTRY_ID] = {"id": ENTRY_ID, "title": body["title"],
                                      "content": body["content"] if self.mode != "mismatch" else "a different body",
                                      "importance": body["importance"], "operation_id": body["operation_id"]}
            self.receipt = {"operation_id": body["operation_id"], "idempotency_key": body["idempotency_key"],
                            "outcome": "committed", "memory_id": ENTRY_ID, "committed_at": "2026-12-12T00:00:00Z"}
            if self.mode == "lost":
                raise self.mod.RuntimeErrorResponse("timeout", "response lost")
            if self.mode == "lost_5xx":
                raise self.mod.RuntimeErrorResponse("http_error", "bad gateway", 502)
            return self.records[ENTRY_ID]
        if path == "/v1/diary" and method == "POST":
            assert body["expected_scope"] == SCOPE
            self.diary = {"id": "diary-fixture", "date": body["date"], "content": body["content"]}
            return self.diary
        if path.startswith("/v1/diary?date="):
            return {"entries": [self.diary]}
        if path == "/v1/status/light":
            return {"memory_count": len(self.records), "diary_count": 0, "indexed_count": len(self.records), "space_id": "fixture"}
        raise AssertionError(f"Unexpected Runtime route: {method} {path}")

    def test_prefetch_injects_body(self):
        self.assertIn("Parent body", self.provider.prefetch("ordinary positive control"))
        self.assertEqual(self.calls, ["recall", "show"])

    def test_prefetch_deadline_covers_discovery_recall_resolve_and_body(self):
        for resolve_seconds in (2.0, 3.0):
            with self.subTest(resolve_seconds=resolve_seconds):
                clock = [100.0]
                sent = []

                def send(base, path, method="GET", body=None, timeout=None, **kwargs):
                    sent.append((path, timeout))
                    response = self.rpc(base, path, method, body, timeout, **kwargs)
                    if path == "/v1/health":
                        clock[0] += 1.0
                    elif path == "/v1/memories/recall":
                        response["hits"][0]["memory"]["id"] = PARENT_ID[:8]
                        clock[0] += 3.0
                    elif path.startswith("/v1/memories/resolve?"):
                        clock[0] += resolve_seconds
                    return response

                with patch.object(self.mod.time, "monotonic", side_effect=lambda: clock[0]), \
                        patch.object(self.mod.Runtime, "_send", self.original_send), \
                        patch.object(self.mod.RuntimeClient, "_send", side_effect=send):
                    text = self.provider.prefetch("ordinary positive control")
                self.assertEqual([timeout for _, timeout in sent[:3]], [7000, 6000, 3000])
                if resolve_seconds == 2.0:
                    self.assertIn("Parent body", text)
                    self.assertEqual(sent[3], ("/v1/memories/" + PARENT_ID, 1000))
                else:
                    self.assertIsNone(text)
                    self.assertEqual(len(sent), 3)

    def test_prefetch_status_counts_without_memory_content(self):
        with patch.object(self.mod, "publish_status") as publish:
            self.assertIn("Parent body", self.provider.prefetch("ordinary positive control", session_id="private"))
            publish.assert_called_once_with("private", "🧠 Respire · Recalled 1 · Read 1 bodies")
            self.provider._cfg["show_status"] = False
            self.provider.prefetch("ordinary positive control", session_id="private")
            self.assertEqual(publish.call_count, 1)

    def test_notice_scope_and_save_receipt(self):
        from types import SimpleNamespace

        source = dict(chat_type="dm", is_bot=False, shared_session=False, parent_chat_id=None,
                      thread_id=None, delivered_via_upstream_relay=False, detached_route=None)
        self.assertTrue(self.mod._private_status_source(SimpleNamespace(**source)))
        for name, value in (("chat_type", "group"), ("thread_id", "thread"), ("shared_session", True)):
            self.assertFalse(self.mod._private_status_source(SimpleNamespace(**(source | {name: value}))))
        self.assertEqual(
            self.mod.store_status("Saved Title (cccccccc). Read-back: verified. Runtime result: ok."),
            "Saved 1 · Read-back verified",
        )
        self.assertEqual(
            self.mod.store_status("Saved Title (cccccccc). Read-back: unavailable. Runtime result: ok."),
            "Write acknowledged · Read-back unconfirmed",
        )
        self.assertEqual(self.mod.store_status("Write result unknown."), "Save outcome unknown")

    def test_no_match_and_failed_rpc_have_distinct_outcomes(self):
        for mode, outcome in (("miss", "miss"), ("dead", "failed"), ("wrong_identity", "failed")):
            self.mode = mode
            self.assertIsNone(self.provider.prefetch("ordinary query"))
            event = json.loads((self.home / "respire" / "plugin.log").read_text().splitlines()[-1])
            self.assertEqual(event["out"], outcome)

    def test_credentials_disabled_and_nomem_send_no_requests(self):
        value = "synthetic" + "qv7xk2mwje"
        for query in ("Bearer " + value, "api_key = " + value):
            self.assertEqual(self.provider.prefetch(query), self.mod.SECRET_SKIP)
        self.assertIsNone(self.provider.prefetch("/nomem ordinary query"))
        self.provider._cfg["enabled"] = False
        self.assertIsNone(self.provider.prefetch("ordinary query"))
        self.assertEqual(self.provider.system_prompt_block(), "")
        self.assertEqual(self.calls, [])
        self.assertNotIn(value, (self.home / "respire" / "plugin.log").read_text())

    def explicit(self, fact, turn="turn-1", session="session"):
        return self.provider.explicit_store(fact, str(self.home), session, turn)

    def test_explicit_write_reviews_parent_and_reads_back_once(self):
        q = "remember: [parent=" + PARENT_ID + "] Verified durable fact"
        receipt = self.explicit(q)
        self.assertIn("Read-back: verified", receipt)
        self.assertEqual(self.explicit(q), receipt)
        self.assertEqual(self.calls, ["candidates", "show", "remember", "show"])
        self.assertIn("Already stored and read back", self.explicit(q, session="another-session"))
        self.assertEqual(self.calls.count("remember"), 1)

    def test_explicit_without_parent_does_not_write(self):
        self.assertIn("reviewed parent is required", self.explicit("remember: factual memory request"))
        self.assertEqual(self.calls, ["candidates"])

    def test_parallel_sessions_review_same_fact_without_duplicate(self):
        q = "remember: [parent=" + PARENT_ID + "] Verified durable fact"
        with ThreadPoolExecutor(max_workers=2) as workers:
            outcomes = list(workers.map(lambda session: self.explicit(q, session=session), ("one", "two")))
        self.assertEqual(self.calls.count("remember"), 1)
        self.assertEqual(sum("Read-back: verified" in out for out in outcomes), 1)
        self.assertEqual(sum("Already stored and read back" in out for out in outcomes), 1)

    def test_index_pending_prevents_a_write(self):
        self.mode = "index_pending"
        result = self.explicit("remember: [parent=" + PARENT_ID + "] Fact")
        self.assertIn("Runtime write review failed", result)
        self.assertNotIn("remember", self.calls)

    def test_expired_hook_deadline_does_not_open_a_connection(self):
        with patch.object(self.mod.Runtime, "_send", self.original_send):
            runtime = self.mod.Runtime(deadline=0)
            with self.assertRaises(self.mod.RuntimeErrorResponse) as error:
                runtime.connect()
            self.assertEqual(error.exception.code, "timeout")
            runtime = self.mod.Runtime()
            with self.assertRaises(self.mod.RuntimeErrorResponse) as error:
                runtime._send("http://127.0.0.1:15169", "/v1/memories/" + PARENT_ID)
            self.assertEqual(error.exception.code, "auth_required")
            with patch.object(self.mod._runtime.http.client, "HTTPConnection") as wire:
                runtime.token = "fixture-bearer"
                response = wire.return_value.getresponse.return_value
                response.status = 200
                response.isclosed.side_effect = [False, True]
                response.read1.return_value = json.dumps(self.records[PARENT_ID]).encode()
                entry = runtime._send("http://127.0.0.1:15169", "/v1/memories/" + PARENT_ID)
                self.assertEqual(entry["id"], PARENT_ID)
                headers = wire.return_value.request.call_args.kwargs["headers"]
                self.assertEqual(headers["Authorization"], "Bearer fixture-bearer")

    def test_owner_handshake_and_query_log_without_bearer(self):
        directory = self.home / "runtime" / (".owner-credentials-" + SCOPE["instance_id"])
        directory.mkdir(parents=True, mode=0o700)
        (directory / "secret").write_bytes(bytes(range(48)))
        (directory / "secret").chmod(0o600)
        lease = {"access_token": "fixture-owner-lease", "token_type": "Bearer",
                 "expires_in": 60, "scopes": ["query-log:read"]}
        health = {**SCOPE, "status": "ready", "workspace_mode": "normal",
                  "capabilities": ["auth.handshake.v1"]}
        replies = iter((health, lease, health, lease, {"entries": []}))
        with patch.object(self.mod.Runtime, "_send", self.original_send), \
                patch.object(self.mod._runtime.http.client, "HTTPConnection") as wire, \
                patch.object(self.mod._runtime.threading, "Timer"):
            runtime = self.mod.Runtime()
            runtime.url = "http://127.0.0.1:15169"
            runtime.token = None
            response = wire.return_value.getresponse.return_value
            response.status = 200
            response.isclosed.side_effect = [False, True] * 5
            response.read1.side_effect = lambda size: json.dumps(next(replies)).encode()
            self.assertEqual(runtime.owner_handshake(), lease)
            self.assertEqual(runtime.query_log(), {"entries": []})
            calls = wire.return_value.request.call_args_list
            self.assertEqual([call.args[:2] for call in calls], [
                ("GET", "/v1/health"), ("POST", "/v1/auth/handshake"),
                ("GET", "/v1/health"), ("POST", "/v1/auth/handshake"), ("GET", "/v1/query-log")])
            for index in (1, 3):
                headers = calls[index].kwargs["headers"]
                self.assertTrue(headers["X-Respire-Handshake-Proof"].startswith("rhp1_"))
                self.assertNotIn("Authorization", headers)
            self.assertEqual(calls[-1].kwargs["headers"]["Authorization"], "Bearer fixture-owner-lease")
            self.assertIsNone(runtime.token)

    def test_owner_auth_does_not_bypass_expired_deadline(self):
        with patch.object(self.mod.Runtime, "_send", self.original_send), \
                patch.object(self.mod._runtime.http.client, "HTTPConnection") as wire:
            runtime = self.mod.Runtime(deadline=0)
            for kwargs in ({"proof": "fixture-owner-proof"}, {"owner_token": "fixture-owner-lease"}):
                with self.subTest(kwargs=kwargs), self.assertRaises(self.mod.RuntimeErrorResponse) as error:
                    runtime._send("http://127.0.0.1:15169", "/v1/auth/handshake", **kwargs)
                self.assertEqual(error.exception.code, "timeout")
            wire.assert_not_called()

    def test_readonly_prevents_a_write(self):
        self.mode = "readonly"
        result = self.explicit("remember: [parent=" + PARENT_ID + "] Fact")
        self.assertIn("readonly", result)
        self.assertEqual(self.calls, [])

    def test_lost_write_response_uses_result_query_without_replay(self):
        self.mode = "lost"
        result = self.explicit("remember: [parent=" + PARENT_ID + "] Fact")
        self.assertIn("Read-back: verified", result)
        self.assertEqual(self.calls[-3:], ["remember", "receipt", "show"])
        self.assertEqual(self.calls.count("remember"), 1)

    def test_5xx_write_response_uses_result_query_without_replay(self):
        self.mode = "lost_5xx"
        result = self.explicit("remember: [parent=" + PARENT_ID + "] Fact")
        self.assertIn("Read-back: verified", result)
        self.assertEqual(self.calls[-3:], ["remember", "receipt", "show"])
        self.assertEqual(self.calls.count("remember"), 1)

    def test_mismatched_show_is_not_verified(self):
        self.mode = "mismatch"
        result = self.explicit("remember: [parent=" + PARENT_ID + "] Fact")
        self.assertIn("Read-back: mismatch", result)

    def test_tool_backed_turn_archives_a_process_diary(self):
        self.provider.sync_turn("Verify build", "The command passed.", messages=[{"role": "tool"}])
        self.assertEqual(self.calls, ["candidates", "remember", "show", "diary", "diary-read"])
        self.assertIn("Task: Verify build", self.records[ENTRY_ID]["content"])
        log = json.loads((self.home / "respire" / "plugin.log").read_text().splitlines()[-1])
        self.assertEqual(log["out"], "verified")

    def test_explicit_secret_and_force_do_not_reach_runtime(self):
        self.assertEqual(self.explicit("remember: api_key=synthetic" + "qv7xk2mwje"), self.mod.SECRET_SKIP)
        output = self.provider.handle_tool_call("respire_remember", {"content": "test", "force": True})
        self.assertIn("Nothing was written", output)
        self.assertEqual(self.calls, [])


def assert_versions(root):
    manifest = re.search(r'^version:\s*(\S+)\s*$', (root/'plugin.yaml').read_text(encoding='utf-8'), re.M).group(1)
    provider = re.search(r'^VERSION = "([^"]+)"', (root/'__init__.py').read_text(encoding='utf-8'), re.M).group(1)
    if manifest != provider:
        raise ValueError(f'plugin.yaml {manifest} != provider VERSION {provider}')


class Versions(unittest.TestCase):
    def test_actual_product_versions_agree(self):
        assert_versions(ROOT)  # Require actual product equality; never skip an inconsistent version.

    def test_each_version_mismatch_is_rejected(self):
        for component in ('manifest','provider'):
            with self.subTest(component=component), tempfile.TemporaryDirectory() as directory:
                fixture = Path(directory)
                for name in ('plugin.yaml','__init__.py'):
                    shutil.copy2(ROOT/name, fixture/name)
                version = re.search(r'^version:\s*(\S+)', (fixture/'plugin.yaml').read_text(encoding='utf-8'), re.M).group(1)
                provider = fixture/'__init__.py'
                provider.write_text(re.sub(r'^VERSION = "[^"]+"', f'VERSION = "{version}"',
                                          provider.read_text(encoding='utf-8'), count=1, flags=re.M), encoding='utf-8')
                assert_versions(fixture)  # aligned synthetic baseline, never the actual product
                path = fixture/('plugin.yaml' if component=='manifest' else '__init__.py')
                pattern, replacement = (r'^version:\s*\S+', 'version: 999.0.0') if component=='manifest' else (r'^VERSION = "[^"]+"','VERSION = "999.0.0"')
                path.write_text(re.sub(pattern,replacement,path.read_text(encoding='utf-8'),count=1,flags=re.M), encoding='utf-8')
                with self.assertRaises(ValueError):
                    assert_versions(fixture)

    def test_m18_tools_422_and_query_log_mark(self):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        import respire_runtime
        from __init__ import RespireMemoryProvider, RULES
        for phrase in ('candidate_review_required', 'exact_revision', 'index_pending', '【Cause】', '【Action】', '【Result】', 'respire_query_log_mark'):
            self.assertIn(phrase, RULES)
        p = RespireMemoryProvider()
        names = [t['function']['name'] for t in p.get_tool_schemas()]
        for expected in ('respire_candidates', 'respire_update', 'respire_merge', 'respire_chain', 'respire_query_log_mark'):
            self.assertIn(expected, names)
        res = p.handle_tool_call('respire_query_log_mark', {'ids': [ENTRY_ID]})
        self.assertIn('request_id', res)


if __name__ == "__main__":
    sys.addaudithook(audit)
    unittest.main(verbosity=2)
