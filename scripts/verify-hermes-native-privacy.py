#!/usr/bin/env python3
"""Prove the native access-log filter in the actual Envoy image, with synthetic HTTP only.

Requires the reviewed, digest-pinned Envoy image already in Docker. Both fixture
containers share a network-disabled namespace and are removed afterwards.
"""

import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
import tempfile
import time
import uuid

import yaml


ROOT = Path(__file__).resolve().parents[1]


def run(*command, **kwargs):
    return subprocess.run(['docker', *command], capture_output=True, text=True, timeout=90, **kwargs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True, help='The digest-pinned Envoy image used by the internal proxy')
    args = parser.parse_args()
    if '@sha256:' not in args.image:
        raise ValueError('Digest-pinned image required')
    proxy = next(doc for doc in yaml.safe_load_all((ROOT / 'cluster/apps/networking/envoy-gateway/gateway.yaml').read_text())
                 if doc['kind'] == 'EnvoyProxy' and doc['metadata']['name'] == 'internal')
    expression = proxy['spec']['telemetry']['accessLog']['settings'][0]['matches'][0]
    image = yaml.safe_load((ROOT / 'cluster/apps/hermes/sandbox.yaml').read_text())['spec']['podTemplate']['spec']['containers'][0]['image']
    run('image', 'inspect', args.image, check=True)
    run('image', 'inspect', image, check=True)
    name = 'hermes-native-privacy-' + uuid.uuid4().hex[:10]
    with ExitStack() as cleanup:
        directory = Path(cleanup.enter_context(tempfile.TemporaryDirectory(prefix='hermes-native-privacy-')))
        output = directory / 'out'
        output.mkdir(mode=0o777)
        output.chmod(0o777)  # Only synthetic fixture output; Envoy runs as UID 10000.
        config = {'static_resources': {'listeners': [{'name': 'privacy-fixture',
            'address': {'socket_address': {'address': '127.0.0.1', 'port_value': 8080}},
            'filter_chains': [{'filters': [{'name': 'envoy.filters.network.http_connection_manager', 'typed_config': {
                '@type': 'type.googleapis.com/envoy.extensions.filters.network.http_connection_manager.v3.HttpConnectionManager',
                'stat_prefix': 'fixture', 'route_config': {'virtual_hosts': [{'name': 'fixture', 'domains': ['*'],
                    'routes': [{'match': {'prefix': '/'}, 'direct_response': {'status': 200, 'body': {'inline_string': 'ok'}}}]}]},
                'http_filters': [{'name': 'envoy.filters.http.router', 'typed_config': {'@type': 'type.googleapis.com/envoy.extensions.filters.http.router.v3.Router'}}],
                'access_log': [{'name': 'envoy.access_loggers.file', 'filter': {'extension_filter': {
                    'name': 'envoy.access_loggers.extension_filters.cel', 'typed_config': {
                        '@type': 'type.googleapis.com/envoy.extensions.access_loggers.filters.cel.v3.ExpressionFilter',
                        'expression': expression}}}, 'typed_config': {
                    '@type': 'type.googleapis.com/envoy.extensions.access_loggers.file.v3.FileAccessLog',
                    'path': '/out/access.log', 'log_format': {'text_format_source': {'inline_string': '%REQ(:AUTHORITY)%\n'}}}}]
            }}]}]}]}}
        file = directory / 'envoy.json'
        file.write_text(json.dumps(config))
        file.chmod(0o644)
        cleanup.callback(run, 'rm', '-f', name)
        run('run', '-d', '--name', name, '--pull', 'never', '--network', 'none', '--user', '10000:10000',
            '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--memory', '256m', '--cpus', '1',
            '--tmpfs', '/tmp:rw,nosuid,nodev,size=33554432', '--volume', str(file) + ':/etc/envoy/fixture.json:ro',
            '--volume', str(output) + ':/out', args.image, '--disable-hot-restart', '--log-level', 'error',
            '--concurrency', '1', '--config-path', '/etc/envoy/fixture.json', check=True)
        probe = '''
import time,urllib.request
for attempt in range(100):
    try:
        request=urllib.request.Request('http://127.0.0.1:8080/',headers={'Host':'hermes.startup.invalid'})
        with urllib.request.urlopen(request,timeout=1) as response: assert response.status==200
        break
    except OSError: time.sleep(0.1)
else: raise RuntimeError('Envoy did not start')
for host in ('hermes.fixture.invalid','HERMES.fixture.invalid:443','hermes-local.fixture.invalid',
             'auth.fixture.invalid:4443','grafana.fixture.invalid','auth.fixture.invalid'):
    request=urllib.request.Request('http://127.0.0.1:8080/',headers={'Host':host})
    with urllib.request.urlopen(request,timeout=3) as response: assert response.status==200
'''
        result = run('run', '--rm', '--pull', 'never', '--network', 'container:' + name, '--read-only',
                     '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--memory', '256m',
                     '--entrypoint', '/opt/hermes/.venv/bin/python', image, '-c', probe)
        if result.returncode:
            raise RuntimeError('Synthetic Envoy request check failed')
        run('stop', '--time', '5', name, check=True)
        # A bind-mounted output remains after stop, unlike an unmounted tmpfs.
        copied = directory / 'copied.log'
        run('cp', name + ':/out/access.log', str(copied), check=True)
        lines = copied.read_text().splitlines()
        assert lines == ['grafana.fixture.invalid', 'auth.fixture.invalid'], 'Private native authorities reached access logs'
        print('PASS: actual Envoy CEL filter excluded native and identity-listener traffic and retained ordinary routes')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, AssertionError, subprocess.SubprocessError, RuntimeError) as error:
        print('FAIL: native access-log verification (' + type(error).__name__ + ')')
        raise SystemExit(1)
