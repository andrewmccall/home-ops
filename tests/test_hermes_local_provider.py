"""Prove the native agent cannot broaden model access or discard audit copies."""

import importlib.util
import io
import asyncio
import json
import os
from pathlib import Path
import tempfile
import subprocess
import sys
import time
import unittest

from aiohttp.test_utils import TestClient, TestServer
from aiohttp import ClientPayloadError


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('hermes_local_provider', ROOT / 'cluster/apps/hermes-local/provider/relay.py')
relay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(relay)


def body(message='Synthetic question'):
    return {'model': relay.MODEL, 'messages': [{'role': 'user', 'content': message}], 'max_tokens': 8192}


class LedgerTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.now = [2_000_000_000.0]
        self.path = Path(self.temporary.name) / 'audit/state.db'
        self.ledger = relay.Ledger(self.path, now=lambda: self.now[0])

    def test_only_text_fixed_model_and_bounded_output_reach_provider(self):
        request = body()
        request.update(metadata={'user_id': 'must-not-pass'}, api_key='must-not-pass',
                       thinking={'type': 'enabled', 'budget_tokens': 10000}, service_tier='priority')
        approved = relay.prepare(request)
        self.assertEqual(approved['max_tokens'], 1024)
        self.assertEqual(approved['thinking'], {'type': 'disabled'})
        self.assertFalse({'api_key', 'metadata', 'service_tier'} & approved.keys())
        with_preference = relay.prepare({**request, 'system': 'Synthetic owner preference'})
        self.assertEqual(with_preference['system'][0]['text'], relay.SUPERVISION_POLICY)
        self.assertEqual(with_preference['system'][1]['text'], 'Synthetic owner preference')
        for change in ({'model': 'another-model'}, {'tools': [{'name': 'terminal'}]},
                       {'messages': [{'role': 'user', 'content': [{'type': 'image', 'source': {'url': 'https://example.invalid'}}]}]},
                       {'max_tokens': True}, {'stream': 'true'}):
            with self.subTest(change=change), self.assertRaises(relay.Refused):
                relay.prepare({**request, **change})

    def test_replays_return_saved_result_without_another_admission(self):
        request = relay.prepare(body())
        record, admitted = self.ledger.begin(request)
        self.assertTrue(admitted)
        self.ledger.finish(record['id'], 200, b'synthetic response')
        repeated, admitted = self.ledger.begin(request)
        self.assertFalse(admitted)
        self.assertEqual(repeated['response'], b'synthetic response')
        restored = relay.Ledger(self.path, now=lambda: self.now[0])
        self.assertEqual(restored.begin(request)[0]['id'], record['id'])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_rate_limit_and_uncertain_restart_fail_closed(self):
        record, _ = self.ledger.begin(relay.prepare(body()))
        self.ledger.recover()
        with self.assertRaisesRegex(relay.Refused, 'busy_or_unresolved'):
            self.ledger.begin(relay.prepare(body('A different question')))
        with self.assertRaisesRegex(relay.Refused, 'still_unresolved'):
            self.ledger.resolve(record['id'])
        self.now[0] += 181
        self.ledger.resolve(record['id'])
        for index in range(7):
            record, _ = self.ledger.begin(relay.prepare(body(str(index))))
            self.ledger.finish(record['id'], 200, b'ok')
        with self.assertRaisesRegex(relay.Refused, 'request_limit'):
            self.ledger.begin(relay.prepare(body('Over the limit')))

    def test_cleanup_expires_finished_audit_copies_but_preserves_unresolved_work(self):
        finished, _ = self.ledger.begin(relay.prepare(body('Finished')))
        self.ledger.finish(finished['id'], 200, b'Finished response')
        unknown, _ = self.ledger.begin(relay.prepare(body('Interrupted')))
        self.ledger.recover()
        self.now[0] += 91 * 86400
        with self.assertRaises(relay.Refused):
            self.ledger.begin(relay.prepare(body('New question')))
        self.ledger.cleanup()
        with self.ledger.connect() as db:
            rows = db.execute('SELECT id FROM calls').fetchall()
        self.assertEqual(rows, [])
        for path in self.path.parent.glob('state.db*'):
            self.assertNotIn(b'Finished response', path.read_bytes())
            self.assertNotIn(b'Interrupted', path.read_bytes())
        self.ledger.pause(False)
        self.assertTrue(self.ledger.begin(relay.prepare(body('After operator review')))[1])

    def test_missing_or_corrupt_audit_cannot_silently_replace_existing_data(self):
        self.path.write_bytes(b'not a SQLite database')
        with self.assertRaises(relay.sqlite3.DatabaseError):
            relay.Ledger(self.path)

    def test_old_logs_expire_without_removing_the_active_inode(self):
        logs = self.path.parent / 'logs'
        logs.mkdir()
        current, rotated, recent = [logs / name for name in ('provider.log', 'provider.log.old', 'provider.log.recent')]
        for path in (current, rotated, recent):
            path.write_text('synthetic private operational record')
        old = self.now[0] - 91 * 86400
        for path in (current, rotated):
            os.utime(path, (old, old))
        os.utime(recent, (self.now[0], self.now[0]))
        inode = current.stat().st_ino
        relay.expire_logs(logs, now=lambda: self.now[0])
        self.assertFalse(rotated.exists())
        self.assertEqual(current.stat().st_ino, inode)
        self.assertEqual(current.read_bytes(), b'')
        self.assertTrue(recent.read_bytes())

    def operator(self, *arguments):
        return subprocess.run([sys.executable, str(ROOT / 'cluster/apps/hermes-local/provider/review.py'),
                               '--state-dir', str(self.path.parent), *arguments], capture_output=True, text=True)

    def test_private_operator_digest_redacts_content_and_pause_is_enforced(self):
        record, _ = self.ledger.begin(relay.prepare(body('Private synthetic learning question')))
        self.ledger.finish(record['id'], 200, b'Private synthetic answer')
        result = self.operator('digest')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('Private synthetic', result.stdout)
        self.assertEqual(json.loads(result.stdout)['calls'], 1)
        result = self.operator('show', record['id'])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Private synthetic answer', result.stdout)
        self.assertEqual(self.operator('pause').returncode, 0)
        with self.assertRaisesRegex(relay.Refused, 'operator_review_required'):
            self.ledger.begin(relay.prepare(body('Private synthetic learning question')))
        with self.assertRaisesRegex(relay.Refused, 'operator_review_required'):
            self.ledger.begin(relay.prepare(body('After pause')))
        self.assertEqual(self.operator('resume').returncode, 0)
        self.assertTrue(self.ledger.begin(relay.prepare(body('After resume')))[1])

    def test_operator_fails_on_missing_audit_without_creating_an_empty_database(self):
        self.path.unlink()
        result = self.operator('digest')
        self.assertEqual(result.returncode, 1)
        self.assertFalse(self.path.exists())

    def test_weekly_digest_still_flags_an_older_unresolved_call(self):
        record, _ = self.ledger.begin(relay.prepare(body('Old private unresolved question')))
        self.ledger.recover()
        with self.ledger.connect() as db:
            db.execute('UPDATE calls SET created=? WHERE id=?', (time.time() - 10 * 86400, record['id']))
        result = self.operator('digest')
        self.assertEqual(result.returncode, 0, result.stderr)
        digest = json.loads(result.stdout)
        self.assertEqual(digest['calls'], 0)
        self.assertEqual(digest['review_required'][0]['id'], record['id'])
        self.assertNotIn('Old private unresolved question', result.stdout)

    def test_operator_resolution_preserves_partial_reply_and_records_which_call_was_reviewed(self):
        record, _ = self.ledger.begin(relay.prepare(body()))
        self.ledger.finish(record['id'], response=b'Partial synthetic reply')
        self.now[0] += 181
        self.ledger.resolve(record['id'])
        with self.ledger.connect() as db:
            row = db.execute('SELECT state,response FROM calls').fetchone()
            self.assertEqual(row['state'], 'resolved')
            self.assertEqual(row['response'], b'Partial synthetic reply')
            event = db.execute('SELECT call_id FROM operator_events').fetchone()
            self.assertEqual(event['call_id'], record['id'])
        self.assertEqual(json.loads(self.operator('digest').stdout)['review_required'], [])

    def test_restart_retains_the_committed_partial_stream(self):
        record, _ = self.ledger.begin(relay.prepare(body()))
        self.ledger.capture(record['id'], b'Synthetic captured delta')
        reopened = relay.Ledger(self.path, now=lambda: self.now[0])
        reopened.recover()
        with reopened.connect() as db:
            row = db.execute('SELECT state,response FROM calls').fetchone()
            self.assertEqual(row['state'], 'unknown')
            self.assertEqual(row['response'], b'Synthetic captured delta')


class Response:
    status = 200
    headers = {'Content-Type': 'application/json', 'anthropic-workspace-id': 'wrkspc_synthetic'}

    def __init__(self, fail=False, chunks=None, release=None):
        self.content, self.fail = self, fail
        self.chunks, self.release = chunks, release

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def iter_chunked(self, _size):
        chunks = self.chunks or [b'{"type":"message","content":[{"type":"text","text":"Synthetic reply"}],"stop_reason":"end_turn","usage":{"output_tokens":3}}']
        for index, chunk in enumerate(chunks):
            if index and self.release is not None:
                await self.release.wait()
            yield chunk
        if self.fail:
            raise TimeoutError()


class Upstream:
    def __init__(self):
        self.calls, self.fail = [], False
        self.override = None

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.override or Response(self.fail)

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.override or Response(self.fail)


class ProductionServer(TestServer):
    async def _make_runner(self, **_kwargs):
        # TestServer otherwise forces cancellation on client disconnect, unlike
        # the explicit production runner that drains already-paid responses.
        return relay.create_runner(self.app)


class HttpTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.ledger = relay.Ledger(Path(self.temporary.name) / 'state.db')
        self.upstream = Upstream()
        self.client = TestClient(ProductionServer(relay.create_app(self.ledger, self.upstream, 'synthetic-provider-key',
                                                          enabled=True, workspace='wrkspc_synthetic')))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_caller_cannot_change_endpoint_credentials_or_read_audit(self):
        response = await self.client.post('/v1/messages', json=body(), headers={'x-api-key': 'caller-key', 'Authorization': 'Bearer caller'})
        self.assertEqual(response.status, 200)
        self.assertIn('Synthetic reply', await response.text())
        url, options = self.upstream.calls[0]
        self.assertEqual(url, 'https://api.anthropic.com/v1/messages')
        self.assertFalse(options['allow_redirects'])
        self.assertEqual(options['headers']['x-api-key'], 'synthetic-provider-key')
        self.assertNotIn('Authorization', options['headers'])
        for method, path in (('get', '/audit'), ('get', '/state.db'), ('post', '/v1/models'), ('post', '/admin/resolve')):
            reply = await getattr(self.client, method)(path)
            self.assertEqual(reply.status, 404)
        response = await self.client.post('/v1/messages', json=body())
        self.assertEqual(response.status, 200)
        await response.read()
        self.assertEqual(len(self.upstream.calls), 1)
        with self.ledger.connect() as db:
            row = db.execute('SELECT request,response FROM calls').fetchone()
            self.assertIn('Synthetic question', row['request'])
            self.assertIn(b'Synthetic reply', row['response'])
            self.assertNotIn('synthetic-provider-key', row['request'])

    async def test_disallowed_tool_request_never_reaches_provider(self):
        response = await self.client.post('/v1/messages', json={**body(), 'tools': [{'name': 'terminal'}]})
        self.assertEqual(response.status, 403)
        self.assertEqual(self.upstream.calls, [])

    async def test_interrupted_stream_is_saved_as_unknown_and_not_resubmitted(self):
        self.upstream.fail = True
        response = await self.client.post('/v1/messages', json={**body(), 'stream': True})
        with self.assertRaises(ClientPayloadError):
            await response.read()
        with self.ledger.connect() as db:
            row = db.execute('SELECT state,response FROM calls').fetchone()
            self.assertEqual(row['state'], 'unknown')
            self.assertIn(b'Synthetic reply', row['response'])
        response = await self.client.post('/v1/messages', json={**body(), 'stream': True})
        self.assertEqual(response.status, 429)
        self.assertEqual(len(self.upstream.calls), 1)

    async def test_complete_stream_replays_without_another_paid_call(self):
        data = b'event: message_stop\ndata: {"type":"message_stop"}\n\n'
        self.upstream.override = Response(chunks=[data])
        for _ in range(2):
            response = await self.client.post('/v1/messages', json={**body(), 'stream': True})
            self.assertEqual(response.content_type, 'text/event-stream')
            self.assertEqual(await response.read(), data)
        self.assertEqual(len(self.upstream.calls), 1)

    async def test_clean_http_eof_without_message_stop_is_unknown(self):
        self.upstream.override = Response(chunks=[b'event: ping\ndata: {"type":"ping"}\n\n'])
        response = await self.client.post('/v1/messages', json={**body(), 'stream': True})
        with self.assertRaises(ClientPayloadError):
            await response.read()
        response = await self.client.post('/v1/messages', json={**body(), 'stream': True})
        self.assertEqual(response.status, 429)
        self.assertEqual(len(self.upstream.calls), 1)

    async def test_detachment_keeps_capturing_the_paid_reply_and_blocks_parallel_admission(self):
        release = asyncio.Event()
        first = b'event: ping\ndata: {"type":"ping"}\n\n'
        last = b'event: message_stop\ndata: {"type":"message_stop"}\n\n'
        self.upstream.override = Response(chunks=[first, last], release=release)
        response = await self.client.post('/v1/messages', json={**body(), 'stream': True})
        self.assertEqual(await response.content.readexactly(len(first)), first)
        response.close()
        blocked = await self.client.post('/v1/messages', json=body('Parallel request'))
        self.assertEqual(blocked.status, 429)
        release.set()
        for _ in range(100):
            with self.ledger.connect() as db:
                row = db.execute('SELECT state,response FROM calls').fetchone()
            if row['state'] == 'finished':
                break
            await asyncio.sleep(0.01)
        self.assertEqual(row['state'], 'finished')
        self.assertEqual(row['response'], first + last)
        self.assertEqual(len(self.upstream.calls), 1)

    async def test_oversized_reply_blocks_further_calls(self):
        self.upstream.override = Response(chunks=[b'x' * (relay.MAX_RESPONSE + 1)])
        response = await self.client.post('/v1/messages', json=body())
        with self.assertRaises(ClientPayloadError):
            await response.read()
        response = await self.client.post('/v1/messages', json=body())
        self.assertEqual(response.status, 429)
        self.assertEqual(len(self.upstream.calls), 1)

    async def test_malformed_json_and_oversize_body_never_reach_provider(self):
        response = await self.client.post('/v1/messages', data='{broken', headers={'Content-Type': 'application/json'})
        self.assertEqual(response.status, 400)
        response = await self.client.post('/v1/messages', data=io.BytesIO(json.dumps(body('x' * (2 * 1024 * 1024))).encode()),
                                          headers={'Content-Type': 'application/json'})
        self.assertEqual(response.status, 413)
        self.assertEqual(self.upstream.calls, [])

    async def test_wrong_workspace_stops_response_and_requires_operator_review(self):
        other = TestClient(ProductionServer(relay.create_app(self.ledger, self.upstream, 'synthetic-provider-key',
                                                     enabled=True, workspace='wrkspc_another')))
        await other.start_server()
        try:
            response = await other.post('/v1/messages', json=body())
            self.assertEqual(response.status, 503)
            self.assertNotIn('Synthetic reply', await response.text())
            response = await other.post('/v1/messages', json=body())
            self.assertEqual(response.status, 429)
            self.assertEqual(len(self.upstream.calls), 1)
        finally:
            await other.close()

    async def test_enabled_provider_requires_explicit_workspace(self):
        with self.assertRaisesRegex(ValueError, 'dedicated_workspace_required'):
            relay.create_app(self.ledger, self.upstream, 'synthetic-provider-key', enabled=True)

    async def test_startup_workspace_check_is_unbilled_fixed_endpoint_and_refuses_mismatch(self):
        await relay.verify_workspace(self.upstream, 'synthetic-provider-key', 'wrkspc_synthetic')
        url, options = self.upstream.calls[0]
        self.assertEqual(url, 'https://api.anthropic.com/v1/models?limit=1')
        self.assertFalse(options['allow_redirects'])
        self.assertEqual(options['headers']['x-api-key'], 'synthetic-provider-key')
        with self.assertRaisesRegex(ValueError, 'provider_workspace_verification_failed'):
            await relay.verify_workspace(self.upstream, 'synthetic-provider-key', 'wrkspc_another')
        before = len(self.upstream.calls)
        with self.assertRaisesRegex(ValueError, 'dedicated_workspace_required'):
            await relay.verify_workspace(self.upstream, 'synthetic-provider-key', None)
        self.assertEqual(len(self.upstream.calls), before)

    async def test_corrupt_audit_makes_readiness_fail(self):
        self.ledger.path.write_bytes(b'corrupt audit fixture')
        response = await self.client.get('/health')
        self.assertEqual(response.status, 503)
        response = await self.client.post('/v1/messages', json=body())
        self.assertEqual(response.status, 503)
        self.assertEqual(self.upstream.calls, [])

    async def test_disabled_provider_never_admits_a_request(self):
        disabled = TestClient(ProductionServer(relay.create_app(self.ledger, self.upstream, 'synthetic-provider-key')))
        await disabled.start_server()
        try:
            response = await disabled.post('/v1/messages', json=body())
            self.assertEqual(response.status, 503)
            self.assertEqual(self.upstream.calls, [])
        finally:
            await disabled.close()
