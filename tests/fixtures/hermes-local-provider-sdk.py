"""Exact-image proof using Hermes and its real SDK, with no outside network."""

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile

from aiohttp import web
import yaml

sys.path.insert(0, '/fixture/cluster/apps/hermes-local/provider')
sys.path.insert(0, '/fixture/cluster/apps/hermes-local/backend')
import relay
import bootstrap


REPLY = 'Synthetic educational reply.'


class SyntheticResponse:
    status = 200
    headers = {'anthropic-workspace-id': 'wrkspc_synthetic'}

    def __init__(self, body):
        self.body, self.content = body, self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def iter_chunked(self, _size):
        message = {'id': 'msg_fixture', 'type': 'message', 'role': 'assistant',
                   'model': relay.MODEL, 'content': [], 'stop_reason': None,
                   'stop_sequence': None, 'usage': {'input_tokens': 16, 'output_tokens': 0}}
        if not self.body['stream']:
            message.update(content=[{'type': 'text', 'text': REPLY}], stop_reason='end_turn',
                           usage={'input_tokens': 16, 'output_tokens': 5})
            yield json.dumps(message).encode()
            return
        events = [
            ('message_start', {'message': message}),
            ('content_block_start', {'index': 0, 'content_block': {'type': 'text', 'text': ''}}),
            ('content_block_delta', {'index': 0, 'delta': {'type': 'text_delta', 'text': REPLY}}),
            ('content_block_stop', {'index': 0}),
            ('message_delta', {'delta': {'stop_reason': 'end_turn', 'stop_sequence': None}, 'usage': {'output_tokens': 5}}),
            ('message_stop', {}),
        ]
        for event, data in events:
            yield ('event: ' + event + '\ndata: ' + json.dumps({'type': event, **data}) + '\n\n').encode()


class SyntheticProvider:
    def __init__(self):
        self.calls = []

    def post(self, url, **options):
        assert url == relay.UPSTREAM and options['allow_redirects'] is False
        assert options['headers']['x-api-key'] == 'synthetic-trusted-provider-key'
        self.calls.append(options['json'])
        return SyntheticResponse(options['json'])


async def main():
    assert os.getuid() == 10000
    assert not Path('/var/run/secrets/kubernetes.io/serviceaccount/token').exists()
    with tempfile.TemporaryDirectory(prefix='hermes-provider-fixture-') as directory:
        root = Path(directory)
        home, managed = root / 'home', root / 'managed'
        os.environ.update(HOME=str(home), HERMES_HOME=str(home), HERMES_MANAGED_DIR=str(managed),
                          ANTHROPIC_API_KEY='synthetic-agent-placeholder')
        from hermes_cli.platforms import PLATFORMS
        from tools.toolsets import get_all_toolsets, _get_platform_tools
        base = yaml.safe_load(Path('/fixture/cluster/apps/hermes-local/backend/config.yaml').read_text())
        provider = SyntheticProvider()
        ledger = relay.Ledger(root / 'audit/state.db')
        runner = relay.create_runner(relay.create_app(ledger, provider, 'synthetic-trusted-provider-key',
                                                     enabled=True, workspace='wrkspc_synthetic'))
        await runner.setup()
        site = web.TCPSite(runner, '127.0.0.1', 0)
        await site.start()
        endpoint = 'http://127.0.0.1:' + str(site._server.sockets[0].getsockname()[1])
        base['model']['base_url'] = endpoint
        draft = bootstrap.locked_policy(base, get_all_toolsets(), PLATFORMS)
        for platform in draft['platform_toolsets']:
            _get_platform_tools(draft, platform)
        policy = bootstrap.locked_policy(base, get_all_toolsets(), PLATFORMS)
        bootstrap.prepare(home, managed, policy, root / 'auth')

        def turn(history=None):
            from run_agent import AIAgent
            from persistence_assembly import open_persistence, profile_scope
            with open_persistence(profile_scope(), eager=True) as storage:
                agent = AIAgent(model=relay.MODEL, provider='anthropic', base_url=endpoint,
                                api_key='synthetic-agent-placeholder', enabled_toolsets=[],
                                disabled_toolsets=policy['agent']['disabled_toolsets'],
                                platform='api_server', session_id='synthetic-provider-session',
                                persistence=storage, max_iterations=1, run_budget_seconds=45,
                                quiet_mode=True, skip_context_files=True, skip_memory=True,
                                skip_background_review=True, max_tokens=1024,
                                reasoning_config={'enabled': False})
                try:
                    assert not agent.tools
                    result = agent.run_conversation('Synthetic learning question', conversation_history=history)
                    assert result.get('final_response') == REPLY, result
                    return result['messages']
                finally:
                    agent.close()

        try:
            history = await asyncio.to_thread(turn)
            # Re-open the actual session store and construct a fresh agent.
            await asyncio.to_thread(turn, history)
        finally:
            await runner.cleanup()
        import sqlite3
        with sqlite3.connect(home / 'state.db') as db:
            assert db.execute('PRAGMA quick_check').fetchall() == [('ok',)]
            rows = db.execute('SELECT role,content FROM messages WHERE session_id=?', ('synthetic-provider-session',)).fetchall()
            assert sum(row[0] == 'assistant' and REPLY in row[1] for row in rows) == 2, rows
        assert len(provider.calls) == 2, len(provider.calls)
        with ledger.connect() as db:
            rows = db.execute('SELECT state,request,response FROM calls').fetchall()
            assert len(rows) == 2 and all(row['state'] == 'finished' for row in rows)
            assert all(REPLY.encode() in row['response'] for row in rows)
            assert all('synthetic-trusted-provider-key' not in row['request'] for row in rows)
        assert all(call['system'][0]['text'] == relay.SUPERVISION_POLICY for call in provider.calls)
        assert all(not call.get('tools') and call['max_tokens'] <= 1024 for call in provider.calls)
        print('PASS: real Hermes SDK turns, private independent audit and persisted replies without outside networking')


asyncio.run(main())
