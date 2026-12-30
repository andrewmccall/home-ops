"""Guard the inactive backend's isolation and policy generation."""

import importlib.util
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / 'cluster/apps/hermes-local/backend'


def load(name):
    spec = importlib.util.spec_from_file_location(name, BACKEND / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bootstrap = load('bootstrap')
launch = load('launch')
credential_spec = importlib.util.spec_from_file_location('credentials', ROOT / 'scripts/configure-hermes-local-credentials.py')
credentials = importlib.util.module_from_spec(credential_spec)
credential_spec.loader.exec_module(credentials)


class BackendTest(unittest.TestCase):
    def setUp(self):
        self.base = yaml.safe_load((BACKEND / 'config.yaml').read_text())

    def test_generated_policy_covers_every_registered_toolset_and_platform(self):
        tools = {'terminal', 'file', 'new_toolset'}
        platforms = {'new_platform', 'api_server'}
        result = bootstrap.locked_policy(self.base, tools, platforms)
        self.assertEqual(set(result['agent']['disabled_toolsets']), tools)
        self.assertTrue(platforms <= result['platform_toolsets'].keys())
        self.assertTrue(all(value == [] for value in result['platform_toolsets'].values()))
        self.assertNotIn('disabled_toolsets', self.base['agent'])

    def test_conversation_cleanup_is_managed_and_preserves_active_threads(self):
        result = bootstrap.locked_policy(self.base, ['terminal'], ['cli'])
        self.assertTrue(result['sessions']['auto_prune'])
        self.assertEqual(result['sessions']['retention_days'], 90)
        self.assertEqual(result['sessions']['min_interval_hours'], 24)
        self.assertFalse(result['sessions']['auto_archive'])

    def test_bootstrap_preserves_conversations_but_replaces_configuration(self):
        with tempfile.TemporaryDirectory() as temporary:
            home, managed = Path(temporary) / 'home', Path(temporary) / 'managed'
            home.mkdir()
            (home / 'config.yaml').write_text('model: unapproved\n')
            (home / 'state.db').write_bytes(b'conversation fixture')
            policy = bootstrap.locked_policy(self.base, ['terminal'], ['cli'])
            previous_umask = os.umask(0o077)
            try:
                bootstrap.prepare(home, managed, policy, Path(temporary) / 'auth')
            finally:
                os.umask(previous_umask)
            self.assertEqual((home / 'config.yaml').read_text(), '{}\n')
            self.assertEqual((home / 'state.db').read_bytes(), b'conversation fixture')
            self.assertEqual(json.loads((managed / 'config.yaml').read_text()), policy)
            self.assertEqual((home / 'logs').stat().st_mode & 0o777, 0o700)
            auth = home / 'auth.json'
            self.assertTrue(auth.is_symlink())
            self.assertEqual(auth.resolve(), (Path(temporary) / 'auth/auth.json').resolve())
            auth.write_text('{"credential_pool":{"anthropic":["synthetic-cached-key"]}}')
            previous_umask = os.umask(0o077)
            try:
                bootstrap.prepare(home, managed, policy, Path(temporary) / 'auth')
            finally:
                os.umask(previous_umask)
            self.assertEqual(json.loads(auth.read_text())['credential_pool'], {})

    def test_bootstrap_refuses_imported_credentials_or_profiles(self):
        for forbidden in ('.env', 'auth.json', 'profiles'):
            with self.subTest(forbidden=forbidden), tempfile.TemporaryDirectory() as temporary:
                home = Path(temporary) / 'home'
                home.mkdir()
                (home / forbidden).touch()
                previous_umask = os.umask(0o077)
                try:
                    with self.assertRaisesRegex(ValueError, 'unexpected_existing'):
                        bootstrap.prepare(home, Path(temporary) / 'managed', self.base, Path(temporary) / 'auth')
                finally:
                    os.umask(previous_umask)

    def test_runtime_fails_when_policy_broadens(self):
        policy = bootstrap.locked_policy(self.base, ['terminal', 'file'], ['cli'])
        resolve = lambda *_: set()
        select = lambda *_: set()
        launch.validate_policy(policy, ['terminal', 'file'], resolve, select)
        for change in ({'fallback_model': ['other']}, {'mcp_servers': {'remote': {}}},
                       {'model': {'provider': 'openrouter'}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                launch.validate_policy({**policy, **change}, ['terminal', 'file'], resolve, select)
        with self.assertRaisesRegex(ValueError, 'uncovered'):
            launch.validate_policy(policy, ['new_tool'], resolve, select)
        with self.assertRaisesRegex(ValueError, 'platform_has_tools'):
            launch.validate_policy(policy, [], lambda *_: {'terminal'}, select)
        with self.assertRaisesRegex(ValueError, 'global_tool_denial'):
            launch.validate_policy(policy, [], resolve, lambda *_: {'terminal'})

    def test_rendered_backend_remains_inert_and_isolated(self):
        documents = list(yaml.safe_load_all(subprocess.run(
            ['kubectl', 'kustomize', str(BACKEND)], check=True, capture_output=True, text=True).stdout))
        by_kind = {doc['kind']: doc for doc in documents}
        self.assertFalse({'Service', 'Ingress', 'HTTPRoute', 'Secret'} & by_kind.keys())
        resources = yaml.safe_load((ROOT / 'cluster/apps/kustomization.yaml').read_text())['resources']
        self.assertFalse(any(str(resource).startswith('hermes-local') for resource in resources))
        deployment = by_kind['Deployment']
        self.assertEqual(deployment['spec']['replicas'], 0)
        namespace = by_kind['Namespace']
        self.assertEqual(namespace['metadata']['labels']['vector.dev/exclude'], 'true')
        pod = deployment['spec']['template']['spec']
        self.assertEqual(deployment['spec']['template']['metadata']['labels']['vector.dev/exclude'], 'true')
        self.assertFalse(pod['automountServiceAccountToken'])
        self.assertFalse(pod['enableServiceLinks'])
        self.assertTrue(pod['securityContext']['runAsNonRoot'])
        self.assertEqual(pod['securityContext']['runAsUser'], 10000)
        self.assertFalse(pod.get('hostNetwork', False))
        self.assertFalse(pod.get('hostPID', False))
        self.assertFalse(any('hostPath' in volume for volume in pod['volumes']))
        claims = [volume['persistentVolumeClaim']['claimName'] for volume in pod['volumes'] if 'persistentVolumeClaim' in volume]
        self.assertEqual(claims, ['hermes-local-data'])
        self.assertEqual(by_kind['PersistentVolumeClaim']['spec']['storageClassName'], 'longhorn-hdd')
        policy = by_kind['NetworkPolicy']['spec']
        self.assertEqual(policy['podSelector'], {})
        self.assertEqual(set(policy['policyTypes']), {'Ingress', 'Egress'})
        self.assertEqual(policy['ingress'], [])
        self.assertEqual(policy['egress'], [])
        for container in pod['initContainers'] + pod['containers']:
            self.assertIn('@sha256:', container['image'])
            security = container['securityContext']
            self.assertFalse(security['allowPrivilegeEscalation'])
            self.assertTrue(security['readOnlyRootFilesystem'])
            self.assertEqual(security['capabilities']['drop'], ['ALL'])
            self.assertEqual(container['command'][0], '/opt/hermes/.venv/bin/python')
            self.assertIn('cpu', container['resources']['limits'])
            self.assertIn('memory', container['resources']['limits'])
        server = pod['containers'][0]
        refs = {item['name']: item['valueFrom']['secretKeyRef'] for item in server['env'] if 'valueFrom' in item}
        self.assertEqual(set(refs), {'ANTHROPIC_API_KEY', 'API_SERVER_KEY'})
        self.assertTrue(all(ref['name'] == 'hermes-local-credentials' for ref in refs.values()))
        self.assertTrue(all(mount.get('readOnly') for mount in server['volumeMounts'] if mount['name'] in ('runtime', 'managed')))
        self.assertIn('livenessProbe', server)

    def test_supervisor_returns_child_exit_status(self):
        self.assertEqual(launch.supervise([sys.executable, '-c', 'raise SystemExit(7)']), 7)

    def test_credentials_use_stdin_only_and_never_print_values(self):
        calls = []

        def execute(command, **kwargs):
            calls.append((command, kwargs))
            policy = {'items': [{'spec': {'podSelector': {}, 'policyTypes': ['Ingress', 'Egress']}}]}
            return subprocess.CompletedProcess(command, 0, json.dumps(policy).encode(), b'')

        output = io.StringIO()
        with patch.object(credentials.subprocess, 'run', execute), patch.object(credentials.sys.stdin, 'isatty', return_value=True), \
                patch.object(credentials.getpass, 'getpass', return_value='synthetic-provider-key'), \
                patch.object(credentials.secrets, 'token_urlsafe', return_value='synthetic-api-key'), redirect_stdout(output):
            credentials.main()
        command, kwargs = calls[-1]
        self.assertEqual(command, ['kubectl', 'create', '-f', '-'])
        document = json.loads(kwargs['input'])
        self.assertEqual(document['metadata']['namespace'], 'hermes-local')
        self.assertEqual(document['stringData']['API_SERVER_KEY'], 'synthetic-api-key')
        self.assertNotIn('synthetic-provider-key', output.getvalue())
        self.assertNotIn('synthetic-api-key', output.getvalue())
        self.assertNotIn('synthetic-provider-key', ' '.join(command))

    def test_credentials_refuse_missing_isolation_before_prompting(self):
        result = subprocess.CompletedProcess([], 0, b'{"items":[]}', b'')
        with patch.object(credentials.subprocess, 'run', return_value=result), patch.object(credentials.getpass, 'getpass') as prompt:
            with self.assertRaisesRegex(ValueError, 'deny_policy'):
                credentials.main()
        prompt.assert_not_called()


if __name__ == '__main__':
    unittest.main()
