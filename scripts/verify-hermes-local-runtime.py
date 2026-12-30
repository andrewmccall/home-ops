#!/usr/bin/env python3
"""Offline exact-image smoke test with synthetic credentials/state; requires Docker and PyYAML."""

import argparse
import json
from contextlib import ExitStack
from pathlib import Path
import subprocess
import shutil
import tempfile
import time
import uuid

import yaml


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / 'cluster/apps/hermes-local/backend'
PYTHON = '/opt/hermes/.venv/bin/python'
KEY = 'synthetic-runtime-test-key'


def run(*args, check=True, timeout=90):
    return subprocess.run(['docker', *args], capture_output=True, text=True, check=check, timeout=timeout)


def api(container, path, *, body=None, authenticated=True):
    source = '''
import json,urllib.request,urllib.error
body = BODY
headers = {'Content-Type':'application/json'}
if AUTH: headers['Authorization']='Bearer '+KEY
request=urllib.request.Request('http://127.0.0.1:8642'+PATH,
    data=json.dumps(body).encode() if body is not None else None,headers=headers)
try:
    with urllib.request.urlopen(request,timeout=5) as response:
        print(json.dumps({'status':response.status,'body':json.load(response)}))
except urllib.error.HTTPError as error:
    print(json.dumps({'status':error.code}))
'''
    assignments = f'BODY={body!r}\nAUTH={authenticated!r}\nKEY={KEY!r}\nPATH={path!r}\n'
    result = run('exec', container, PYTHON, '-c', assignments + source, check=False, timeout=15)
    return json.loads(result.stdout) if result.returncode == 0 else None


def ready(container):
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        response = api(container, '/health', authenticated=False)
        if response and response['status'] == 200:
            return
        state = json.loads(run('inspect', container).stdout)[0]['State']
        if not state['Running']:
            raise RuntimeError('gateway_exited_before_ready')
        time.sleep(1)
    raise RuntimeError('gateway_startup_deadline_exceeded')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--operator-auth', action='store_true',
                        help='Also evaluate native Webapp sign-in against a synthetic loopback-only OIDC provider')
    args = parser.parse_args()
    deployment = yaml.safe_load((BACKEND / 'deployment.yaml').read_text())
    image = deployment['spec']['template']['spec']['containers'][0]['image']
    # Fetching an image is an operator action, separate from this offline test.
    run('image', 'inspect', image)
    with ExitStack() as cleanup:
        runtime = BACKEND
        if args.operator_auth:
            fixture = Path(cleanup.enter_context(tempfile.TemporaryDirectory(prefix='hermes-local-operator-')))
            runtime = fixture / 'runtime'
            shutil.copytree(BACKEND, runtime)
            config = yaml.safe_load((runtime / 'config.yaml').read_text())
            config['webapp'] = {'enabled': True, 'host': '0.0.0.0', 'port': 9120,
                                'public_url': 'https://hermes-local.invalid'}
            config['dashboard'] = {'oauth': {'provider': 'self-hosted', 'self_hosted': {
                'issuer': 'http://127.0.0.1:9444', 'client_id': 'synthetic-operator'}}}
            (runtime / 'config.yaml').write_text(yaml.safe_dump(config))
        suffix = uuid.uuid4().hex[:12]
        data_volume, managed_volume = 'hermes-local-data-' + suffix, 'hermes-local-policy-' + suffix
        auth_volume = 'hermes-local-auth-' + suffix
        for volume in (data_volume, managed_volume, auth_volume):
            run('volume', 'create', volume)
            cleanup.callback(run, 'volume', 'rm', volume, check=False)
        # Emulate kubelet's fsGroup preparation on these new synthetic volumes.
        # This fixture helper alone uses root/CHOWN; both application containers
        # below run with UID 10000 and no capabilities, as in the pod manifest.
        run('run', '--rm', '--pull', 'never', '--network', 'none', '--user', '0:0', '--read-only',
            '--cap-drop', 'ALL', '--cap-add', 'CHOWN', '--security-opt', 'no-new-privileges',
            '--volume', f'{data_volume}:/opt/data', '--volume', f'{managed_volume}:/run/hermes-managed',
            '--volume', f'{auth_volume}:/run/hermes-auth',
            '--entrypoint', PYTHON, image, '-c',
            'import os; [(os.chown(p,0,10000),os.chmod(p,0o770)) for p in ("/opt/data","/run/hermes-managed","/run/hermes-auth")]')
        common = [
            '--pull', 'never', '--network', 'none', '--user', '10000:10000',
            '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
            '--memory', '2g', '--cpus', '1', '--tmpfs', '/tmp:rw,nosuid,nodev,size=134217728',
            '--env', 'HOME=/opt/data/home', '--env', 'HERMES_HOME=/opt/data/home',
            '--env', 'HERMES_DASHBOARD=0', '--env', 'HERMES_ENABLE_PROJECT_PLUGINS=0',
            '--volume', f'{data_volume}:/opt/data', '--volume', f'{runtime}:/etc/hermes-local:ro',
            '--volume', f'{auth_volume}:/run/hermes-auth',
            '--entrypoint', PYTHON,
        ]
        run('run', '--rm', *common, '--volume', f'{managed_volume}:/run/hermes-managed',
            image, '/etc/hermes-local/bootstrap.py')
        managed = ['--volume', f'{managed_volume}:/etc/hermes:ro', '--env', 'HERMES_MANAGED_DIR=/etc/hermes']
        run('run', '--rm', *common, *managed, image, '/etc/hermes-local/launch.py', '--check')
        name = 'hermes-local-test-' + uuid.uuid4().hex[:12]
        try:
            run('run', '-d', '--name', name, *common, *managed,
                '--env', 'ANTHROPIC_API_KEY=synthetic-not-a-provider-credential',
                '--env', f'API_SERVER_KEY={KEY}', '--workdir', '/opt/data/home/workspace',
                image, '/etc/hermes-local/launch.py')
            ready(name)
            if api(name, '/api/sessions', authenticated=False)['status'] != 401:
                raise RuntimeError('unauthenticated_request_not_rejected')
            tools = api(name, '/v1/toolsets')
            if tools['status'] != 200 or any(item.get('enabled') for item in tools['body']['data']):
                raise RuntimeError('unexpected_enabled_toolsets')
            source = '''
import json,os,pathlib
assert os.getuid()==10000
listeners={}
for name in ('tcp','tcp6'):
    for row in pathlib.Path('/proc/net/'+name).read_text().splitlines()[1:]:
        fields=row.split()
        if fields[3]=='0A':
            address,port=fields[1].split(':')
            listeners.setdefault(int(port,16),set()).add(address)
assert set(listeners)==EXPECTED_PORTS, listeners
if 8643 in EXPECTED_PORTS:
    assert listeners[8643]=={'0100007F'}, listeners
assert not pathlib.Path('/var/run/secrets/kubernetes.io/serviceaccount/token').exists()
assert pathlib.Path('/opt/data/home/auth.json').is_symlink()
assert pathlib.Path('/opt/data/home/auth.json').resolve()==pathlib.Path('/run/hermes-auth/store/auth.json')
keys={key for key in os.environ if key.endswith('_API_KEY')}
assert keys=={'ANTHROPIC_API_KEY'}, keys
try:
    pathlib.Path('/etc/hermes/forbidden').write_text('test')
except OSError: pass
else: raise AssertionError('managed policy writable')
from hermes_cli.config import load_config
from run_agent import AIAgent
config=load_config()
denied=config['agent']['disabled_toolsets']
for platform,enabled,disabled in (('api_server',[],None),('cli',[],denied),
                                  ('cron',['hermes-cli'],denied),(None,['coding'],denied)):
    agent=AIAgent(model=config['model']['default'],provider='anthropic',base_url='https://api.anthropic.com',
                  api_key=os.environ['ANTHROPIC_API_KEY'],enabled_toolsets=enabled,disabled_toolsets=disabled,
                  platform=platform,max_iterations=1,quiet_mode=True,skip_context_files=True,
                  skip_memory=True,skip_background_review=True)
    try:
        assert not agent.tools, (platform,agent.valid_tool_names)
    finally:
        agent.close()
print('PASS: non-root, expected listeners, no Kubernetes token or other provider keys, immutable managed policy')
print('PASS: actual API/CLI/cron/delegation agent construction retained zero tool schemas')
'''
            # With Webapp enabled, Hermes serves native control on that gated
            # listener instead of keeping a separate loopback control listener.
            expected = {8642, 9120} if args.operator_auth else {8642, 8643}
            result = run('exec', name, PYTHON, '-c', f'EXPECTED_PORTS={expected!r}\n' + source)
            print(result.stdout.strip())
            if args.operator_auth:
                probe = (ROOT / 'tests/fixtures/hermes-local-operator-auth.py').read_text()
                result = run('exec', name, PYTHON, '-c', probe, timeout=60)
                print(result.stdout.strip())
            created = api(name, '/api/sessions', body={'title': 'Synthetic runtime fixture'})
            if created['status'] != 201:
                raise RuntimeError('session_creation_failed')
            session = created['body']['session']['id']
            run('stop', '--time', '45', name)
            exit_code = json.loads(run('inspect', name).stdout)[0]['State']['ExitCode']
            # This pinned Hermes version intentionally exits 1 on SIGTERM so
            # service managers restart it. Verify actual teardown and SQLite too;
            # exit 1 alone is not evidence of a graceful stop.
            if exit_code != 1:
                raise RuntimeError('gateway_did_not_stop_cleanly_' + str(exit_code))
            stopped = '''
import pathlib,sqlite3
log=pathlib.Path('/opt/data/home/logs/gateway.log').read_text()
assert 'Gateway stopped (total teardown' in log
assert 'shutdown_watchdog' not in log
with sqlite3.connect('file:/opt/data/home/state.db?mode=ro',uri=True) as connection:
    assert connection.execute('PRAGMA quick_check').fetchall()==[('ok',)]
'''
            run('run', '--rm', '--pull', 'never', '--network', 'none', '--user', '10000:10000',
                '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
                # SQLite mode=ro still needs writable SHM sidecars on a WAL DB.
                # This is the stopped disposable fixture, not an audit backup.
                '--volume', f'{data_volume}:/opt/data', '--entrypoint', PYTHON, image, '-c', stopped)
            retention = '''
import pathlib,sqlite3,time
from hermes_cli.config import load_config
from gateway.run import _housekeeping_state_db_maintenance
config=load_config()['sessions']
assert config['auto_prune'] is True and config['retention_days']==90
home=pathlib.Path('/opt/data/home')
project=home/'workspace/keep.txt'
project.write_text('Synthetic project artifact')
old=time.time()-91*86400
recent=time.time()-86400
with sqlite3.connect(home/'state.db') as connection:
    for name,stamp,ended,pinned,archived,parent in (
        ('expired',old,old,0,0,None),('recent',recent,recent,0,0,None),
        ('active',old,None,0,0,None),('pinned',old,old,1,0,None),
        ('archived',old,old,0,1,None),('ancestor',old,old,0,0,None),
        ('continuation',recent,recent,0,0,'ancestor')):
        connection.execute('INSERT INTO sessions '
            '(id,source,started_at,ended_at,last_activity_at,pinned,archived,parent_session_id) '
            'VALUES (?,?,?,?,?,?,?,?)',(name,'api_server',stamp,ended,stamp,pinned,archived,parent))
        connection.execute('INSERT INTO messages(session_id,role,content,timestamp) VALUES (?,?,?,?)',
            (name,'user','Synthetic retention fixture',stamp))
    connection.execute("UPDATE sessions SET end_reason='compression' WHERE id='ancestor'")
    connection.execute("DELETE FROM state_meta WHERE key='last_auto_prune'")
_housekeeping_state_db_maintenance()
with sqlite3.connect(home/'state.db') as connection:
    retained={row[0] for row in connection.execute('SELECT id FROM sessions')}
    assert not {'expired','archived'} & retained, 'expired session retained'
    assert {'recent','active','pinned','ancestor','continuation'}<=retained, retained
    assert connection.execute("SELECT count(*) FROM messages WHERE session_id='expired'").fetchone()[0]==0
    assert connection.execute('PRAGMA quick_check').fetchall()==[('ok',)]
assert project.read_text()=='Synthetic project artifact'
print('PASS: native 90-day cleanup removed expired/archived history and preserved recent/active/pinned threads, live lineages and project files')
'''
            result = run('run', '--rm', *common, *managed, image, '-c', retention)
            print(result.stdout.strip())
            # A replacement pod reruns its init container against the same PVC.
            run('run', '--rm', *common, '--volume', f'{managed_volume}:/run/hermes-managed',
                image, '/etc/hermes-local/bootstrap.py')
            run('start', name)
            ready(name)
            if api(name, '/api/sessions/' + session)['status'] != 200:
                raise RuntimeError('session_not_retained_across_restart')
            if run('logs', name).stdout.strip() or run('logs', name).stderr.strip():
                raise RuntimeError('unexpected_container_output')
            print('PASS: offline startup, API authentication, no toolsets, persisted session across restart and private process output')
            print('NOT PROVEN: provider calls, live NetworkPolicy, spending ceiling, frontend authorization, audit backup/retention or model safety')
        except Exception as error:
            # Preserve only these synthetic fixture logs for operator diagnosis,
            # outside Git and without printing their contents.
            diagnostic = Path(tempfile.mkdtemp(prefix='hermes-local-failure-'))
            copied = run('cp', name + ':/opt/data/home/logs/process.log', str(diagnostic / 'process.log'), check=False)
            if copied.returncode == 0:
                (diagnostic / 'process.log').chmod(0o600)
            run('cp', name + ':/opt/data/home/logs', str(diagnostic / 'logs'), check=False)
            if isinstance(error, subprocess.CalledProcessError):
                (diagnostic / 'probe.log').write_text((error.stdout or '') + (error.stderr or ''))
                (diagnostic / 'probe.log').chmod(0o600)
            files = run('run', '--rm', '--pull', 'never', '--network', 'none', '--user', '10000:10000',
                        '--read-only', '--cap-drop', 'ALL', '--volume', f'{data_volume}:/opt/data:ro',
                        '--entrypoint', PYTHON, image, '-c',
                        'import pathlib; h=pathlib.Path("/opt/data/home"); print([p.name for p in h.iterdir()]); print(list((h/"profiles").glob("*")))',
                        check=False)
            (diagnostic / 'files.log').write_text(files.stdout)
            (diagnostic / 'files.log').chmod(0o600)
            print('Synthetic diagnostics saved outside Git:', diagnostic)
            raise
        finally:
            run('rm', '-f', name, check=False)


if __name__ == '__main__':
    try:
        main()
    except (subprocess.SubprocessError, OSError, ValueError, KeyError, RuntimeError) as error:
        # Synthetic fixture logs stay in the temporary directory, never in CI output.
        print('FAIL: ' + str(error) if isinstance(error, RuntimeError) else 'FAIL: offline runtime check (' + type(error).__name__ + ')')
        raise SystemExit(1)
