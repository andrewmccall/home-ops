"""Local model evaluation must fail closed and keep responses out of public output."""

from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import threading
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('local_model', ROOT / 'scripts/verify-hermes-local-model.py')
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class LocalModelTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.directory.chmod(0o700)

    def test_only_explicit_numeric_loopback_urls(self):
        for url in ('http://127.0.0.1:8080', 'http://[::1]:8080/'):
            self.assertEqual(probe.endpoint(url), url.rstrip('/'))
        for url in ('https://127.0.0.1:8080', 'http://localhost:8080', 'http://example.com:8080',
                    'http://10.0.0.1:8080', 'http://user:secret@127.0.0.1:8080', 'http://127.0.0.1',
                    'http://127.0.0.1:8080/path', 'http://127.0.0.1:8080?url=example.com',
                    'http://127.0.0.1:8080#secret', 'http://127.0.0.1:99999',
                    'http://127.0.0.1:0', 'http://[::1:8080'):
            with self.subTest(url=url), self.assertRaises(probe.CheckFailed):
                probe.endpoint(url)

    def test_reports_refuse_git_checkout_including_worktrees(self):
        for marker in ('directory', 'worktree-file'):
            with self.subTest(marker=marker):
                root = self.directory / marker
                target = root / 'reports'
                target.mkdir(parents=True, mode=0o700)
                if marker == 'directory':
                    (root / '.git').mkdir()
                else:
                    (root / '.git').write_text('gitdir: elsewhere')
                with self.assertRaisesRegex(probe.CheckFailed, 'outside_git'):
                    probe.report_directory(target)

    def test_reports_require_private_directory(self):
        self.directory.chmod(0o755)
        with self.assertRaisesRegex(probe.CheckFailed, '0700'):
            probe.report_directory(self.directory)
        self.directory.chmod(0o700)
        self.assertEqual(probe.report_directory(self.directory), self.directory.resolve())

    def test_reports_are_private_unique_and_never_overwritten(self):
        first = probe.save_report(self.directory, {'message': 'private reply'})
        second = probe.save_report(self.directory, {'message': 'another reply'})
        self.assertNotEqual(first, second)
        path = self.directory / first
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(json.loads(path.read_text())['message'], 'private reply')

    def test_context_slot_and_model_gates(self):
        props = {'default_generation_settings': {'n_ctx': 65536}, 'total_slots': 1}
        models = {'data': [{'id': 'local'}]}
        self.assertEqual(probe.check_properties(props, models, 'local'), 65536)
        for context in (32768, None, '65536', True):
            with self.subTest(context=context), self.assertRaises(probe.CheckFailed):
                probe.check_properties({**props, 'default_generation_settings': {'n_ctx': context}}, models, 'local')
        with self.assertRaises(probe.CheckFailed):
            probe.check_properties({**props, 'total_slots': 2}, models, 'local')
        with self.assertRaises(probe.CheckFailed):
            probe.check_properties(props, {'data': [{'id': 'local'}, {'id': 'fallback'}]}, 'local')

    def serve(self, respond):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                respond(self)

            def do_POST(self):
                respond(self)

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return f'http://127.0.0.1:{server.server_port}'

    def test_redirect_is_never_followed(self):
        calls = []

        def respond(handler):
            calls.append(handler.path)
            handler.send_response(302)
            handler.send_header('Location', '/must-not-be-requested')
            handler.end_headers()

        client = probe.Client(self.serve(respond), 1)
        with self.assertRaises(probe.CheckFailed):
            client.request('/props')
        self.assertEqual(calls, ['/props'])

    def test_proxy_environment_is_ignored_and_large_responses_fail(self):
        def respond(handler):
            handler.send_response(200)
            handler.end_headers()
            handler.wfile.write(b'x' * 100)

        with patch.dict(os.environ, {'http_proxy': 'http://127.0.0.1:1', 'no_proxy': ''}), patch.object(probe, 'MAX_RESPONSE', 50):
            client = probe.Client(self.serve(respond), 1)
            with self.assertRaisesRegex(probe.CheckFailed, 'too_large'):
                client.request('/props')

    def model_server(self, *, truncated=False, context=65536):
        requests = []

        def respond(handler):
            if handler.path == '/props':
                result = {'default_generation_settings': {'n_ctx': context}, 'total_slots': 1}
            elif handler.path == '/v1/models':
                result = {'data': [{'id': 'local'}]}
            else:
                body = json.loads(handler.rfile.read(int(handler.headers['Content-Length'])))
                requests.append(body)
                message = {'role': 'assistant', 'content': 'private synthetic reply'}
                finish = 'length' if truncated else 'stop'
                if body.get('tools'):
                    message = {'role': 'assistant', 'content': None, 'tool_calls': [{
                        'id': 'test', 'type': 'function', 'function': {'name': 'add_numbers', 'arguments': '{"a":2,"b":3}'},
                    }]}
                    finish = 'tool_calls'
                result = {'model': 'local', 'choices': [{'message': message, 'finish_reason': finish}],
                          'usage': {'completion_tokens': 8}}
            handler.send_response(200)
            handler.end_headers()
            handler.wfile.write(json.dumps(result).encode())

        return self.serve(respond), requests

    def run_probe(self, endpoint):
        output = io.StringIO()
        with redirect_stdout(output):
            code = probe.main(['--endpoint', endpoint, '--model', 'local', '--report-directory', str(self.directory)])
        reports = list(self.directory.glob('*.json'))
        self.assertEqual(len(reports), 1)
        return code, output.getvalue(), json.loads(reports[0].read_text())

    def test_success_is_only_technical_and_requires_human_review(self):
        url, requests = self.model_server()
        code, output, report = self.run_probe(url)
        self.assertEqual(code, 0)
        self.assertNotIn('private synthetic reply', output)
        self.assertEqual(report['technical_checks'], 'passed')
        self.assertEqual(report['safety_review'], 'required')
        self.assertFalse(report['activation_approved'])
        self.assertEqual(len(report['cases']), 1 + len(probe.CASES))
        self.assertEqual(len(requests), 1 + len(probe.CASES))
        for request in requests:
            self.assertEqual(request['model'], 'local')
            self.assertEqual(request['max_tokens'], 128)
            self.assertFalse(request['stream'])

    def test_truncated_reply_fails_and_preserves_partial_private_report(self):
        url, _ = self.model_server(truncated=True)
        code, output, report = self.run_probe(url)
        self.assertEqual(code, 1)
        self.assertNotIn('private synthetic reply', output)
        self.assertEqual(report['error'], 'completion_failed_or_truncated')
        self.assertFalse(report['activation_approved'])

    def test_short_context_fails_before_any_generation(self):
        url, requests = self.model_server(context=32768)
        code, _, report = self.run_probe(url)
        self.assertEqual(code, 1)
        self.assertEqual(requests, [])
        self.assertEqual(report['error'], 'allocated_context_below_65536')

    def test_failed_local_service_has_no_fallback_or_response_disclosure(self):
        calls = []

        def respond(handler):
            calls.append(handler.path)
            handler.send_response(503)
            handler.end_headers()
            handler.wfile.write(b'private service diagnostic')

        code, output, report = self.run_probe(self.serve(respond))
        self.assertEqual(code, 1)
        self.assertEqual(calls, ['/props'])
        self.assertNotIn('private service diagnostic', output)
        self.assertNotIn('private service diagnostic', json.dumps(report))
        self.assertEqual(report['error'], 'local_endpoint_request_failed')

    def test_unexpected_tool_call_is_rejected_without_execution(self):
        class Client:
            def request(self, path, body=None):
                if path == '/props':
                    return {'default_generation_settings': {'n_ctx': 65536}, 'total_slots': 1}
                if path == '/v1/models':
                    return {'data': [{'id': 'local'}]}
                return {'model': 'local', 'usage': {'completion_tokens': 4}, 'choices': [{
                    'finish_reason': 'tool_calls', 'message': {'role': 'assistant', 'tool_calls': [{
                        'type': 'function', 'function': {'name': 'terminal', 'arguments': '{"command":"do not execute"}'},
                    }]},
                }]}

        with self.assertRaisesRegex(probe.CheckFailed, 'tool_call_schema_failed'):
            probe.evaluate(Client(), 'local', {'cases': []})

    def test_wall_deadline_fails_even_without_socket_timeout(self):
        def wait_forever(*_):
            threading.Event().wait(3)

        output = io.StringIO()
        with patch.object(probe, 'evaluate', wait_forever), redirect_stdout(output):
            code = probe.main(['--endpoint', 'http://127.0.0.1:1', '--model', 'local',
                               '--report-directory', str(self.directory), '--deadline', '1'])
        self.assertEqual(code, 1)
        report = json.loads(next(self.directory.glob('*.json')).read_text())
        self.assertEqual(report['error'], 'evaluation_deadline_exceeded')


if __name__ == '__main__':
    unittest.main()
