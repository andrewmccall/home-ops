#!/usr/bin/env python3
"""Run adapter behavior and real Hermes SDK checks in the reviewed offline image."""

from pathlib import Path
import subprocess
import tempfile
import uuid

import yaml


ROOT = Path(__file__).resolve().parents[1]
PYTHON = '/opt/hermes/.venv/bin/python'


def main():
    deployment = yaml.safe_load((ROOT / 'cluster/apps/hermes-local/backend/deployment.yaml').read_text())
    image = deployment['spec']['template']['spec']['containers'][0]['image']
    subprocess.run(['docker', 'image', 'inspect', image], check=True, capture_output=True)
    name = 'hermes-local-provider-test-' + uuid.uuid4().hex[:12]
    command = ['docker', 'run', '--rm', '--name', name, '--pull', 'never', '--network', 'none',
               '--read-only', '--user', '10000:10000', '--cap-drop', 'ALL',
               '--security-opt', 'no-new-privileges', '--cpus', '1', '--memory', '2g',
               '--tmpfs', '/tmp:rw,nosuid,nodev,size=268435456',
               '--env', 'PYTHONDONTWRITEBYTECODE=1', '--env', 'HERMES_ENABLE_PROJECT_PLUGINS=0',
               '--env', 'HOME=/tmp/fixture-home', '--env', 'HERMES_HOME=/tmp/fixture-home']
    for relative in ('cluster/apps/hermes-local/backend', 'cluster/apps/hermes-local/provider',
                     'tests/test_hermes_local_provider.py', 'tests/fixtures/hermes-local-provider-sdk.py'):
        command += ['--mount', f'type=bind,source={ROOT / relative},target=/fixture/{relative},readonly']
    source = ('import subprocess,sys; '
              'subprocess.run([sys.executable,"-m","unittest","discover","-s","/fixture/tests",'
              '"-p","test_hermes_local_provider.py"],check=True); '
              'subprocess.run([sys.executable,"/fixture/tests/fixtures/hermes-local-provider-sdk.py"],check=True)')
    common = command[:]
    command += ['--workdir', '/opt/hermes', '--entrypoint', PYTHON, image, '-c', source]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=180)
        if result.returncode:
            diagnostic = Path(tempfile.mkdtemp(prefix='hermes-local-provider-failure-')) / 'synthetic.log'
            diagnostic.write_text(result.stdout + result.stderr)
            diagnostic.chmod(0o600)
            raise RuntimeError('Offline provider fixture failed; synthetic diagnostics: ' + str(diagnostic))
        # Also exercise the production entry point. It must start disabled and
        # emit no container logs, independently of the in-process test fixtures.
        subprocess.run(common + ['--detach', '--env', 'STATE_DIR=/tmp/provider-audit',
                                 '--env', 'ANTHROPIC_API_KEY=synthetic-not-a-provider-credential',
                                 '--entrypoint', PYTHON, image,
                                 '/fixture/cluster/apps/hermes-local/provider/relay.py'],
                       capture_output=True, check=True, timeout=30)
        probe = '''
import json,pathlib,time,urllib.request,urllib.error
for attempt in range(30):
    try:
        with urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=1) as response:
            assert json.load(response)=={'ready':True,'provider_enabled':False}
        break
    except OSError:
        time.sleep(0.2)
else: raise AssertionError('provider_not_ready')
request=urllib.request.Request('http://127.0.0.1:8080/v1/messages',data=b'{}',headers={'Content-Type':'application/json'})
try: urllib.request.urlopen(request,timeout=2)
except urllib.error.HTTPError as error: assert error.code==503
else: raise AssertionError('provider_enabled_without_configuration')
for name in ('state.db','logs/provider.log'):
    assert (pathlib.Path('/tmp/provider-audit')/name).stat().st_mode&0o777==0o600
'''
        subprocess.run(['docker', 'exec', name, PYTHON, '-c', probe],
                       capture_output=True, check=True, timeout=15)
        output = subprocess.run(['docker', 'logs', name], capture_output=True, check=True)
        if output.stdout or output.stderr:
            raise RuntimeError('Provider emitted container output')
        subprocess.run(['docker', 'stop', '--time', '10', name], capture_output=True, check=True, timeout=20)
        refused = subprocess.run(common + ['--env', 'STATE_DIR=/tmp/provider-audit',
                                           '--env', 'ANTHROPIC_API_KEY=synthetic-not-a-provider-credential',
                                           '--env', 'PROVIDER_ENABLED=true', '--entrypoint', PYTHON, image,
                                           '/fixture/cluster/apps/hermes-local/provider/relay.py'],
                                 capture_output=True, timeout=20)
        if refused.returncode != 1 or refused.stdout or refused.stderr:
            raise RuntimeError('Provider did not privately refuse incomplete enabled configuration')
        print('PASS: provider behavior and real Hermes SDK persistence in the exact image, non-root with networking disabled')
        print('PASS: production entry point stayed disabled, private files were restricted, and container logs were empty')
        print('NOT PROVEN: paid inference, target-cluster policies, billing limits, encrypted backups, native phone or model safety')
    finally:
        subprocess.run(['docker', 'rm', '-f', name], capture_output=True, timeout=30)


if __name__ == '__main__':
    try:
        main()
    except (OSError, subprocess.SubprocessError, RuntimeError) as error:
        print(str(error) if isinstance(error, RuntimeError) else 'Offline provider check failed: ' + type(error).__name__)
        raise SystemExit(1)
