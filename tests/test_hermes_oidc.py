"""Guard native admission and the identity-only network path."""

from pathlib import Path
import importlib.util
import re
import sqlite3
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]


class BlueprintLoader(yaml.SafeLoader):
    pass


def tag(loader, _tag, node):
    return loader.construct_sequence(node) if isinstance(node, yaml.SequenceNode) else loader.construct_scalar(node)


BlueprintLoader.add_multi_constructor('!', tag)


class RollbackBackupTest(unittest.TestCase):
    def test_online_backup_includes_uncheckpointed_wal_and_has_private_permissions(self):
        spec = importlib.util.spec_from_file_location('hermes_backup', ROOT / 'scripts/backup-hermes-before-native.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            source = sqlite3.connect(home / 'state.db')
            self.addCleanup(source.close)
            source.executescript('PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0; CREATE TABLE sessions(id TEXT); CREATE TABLE messages(content TEXT);')
            source.execute("INSERT INTO messages VALUES ('synthetic uncheckpointed content')")
            source.commit()
            (home / 'config.yaml').write_text('synthetic private configuration')
            target = module.backup(home)
            with sqlite3.connect(target / 'state.db') as restored:
                self.assertEqual(restored.execute('SELECT content FROM messages').fetchone()[0], 'synthetic uncheckpointed content')
                self.assertEqual(restored.execute('PRAGMA quick_check').fetchall(), [('ok',)])
            self.assertEqual((target / 'state.db').stat().st_mode & 0o777, 0o600)
            self.assertEqual(target.stat().st_mode & 0o777, 0o700)
            self.assertEqual((target / 'config.yaml').read_text(), 'synthetic private configuration')
            self.assertNotEqual(module.backup(home), target)

    def test_missing_and_corrupt_data_cannot_produce_a_successful_checkpoint(self):
        spec = importlib.util.spec_from_file_location('hermes_backup', ROOT / 'scripts/backup-hermes-before-native.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for contents in (None, b'not a database', b''):
            with self.subTest(contents=contents), tempfile.TemporaryDirectory() as temporary:
                home = Path(temporary)
                if contents is not None:
                    (home / 'state.db').write_bytes(contents)
                with self.assertRaises((OSError, ValueError, sqlite3.Error)):
                    module.backup(home)
                self.assertEqual(list((home / 'operator-backups').glob('native-oidc-*')), [])


class NativeAccessTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        result = subprocess.run(['kubectl', 'kustomize', str(ROOT / 'cluster/apps')], check=True, capture_output=True, text=True)
        cls.docs = [doc for doc in yaml.safe_load_all(result.stdout) if doc]

    def get(self, kind, name, namespace=None):
        return next(doc for doc in self.docs if doc['kind'] == kind and doc['metadata']['name'] == name
                    and (namespace is None or doc['metadata'].get('namespace') == namespace))

    def test_native_route_keeps_operator_and_voice_interfaces_separate(self):
        route = self.get('HTTPRoute', 'hermes', 'hermes')
        self.assertEqual(route['spec']['parentRefs'], [{'name': 'internal', 'namespace': 'networking', 'sectionName': 'https'}])
        self.assertEqual(route['spec']['rules'], [{'backendRefs': [{'name': 'hermes-webapp', 'port': 9120}]}])
        service = self.get('Service', 'hermes-webapp', 'hermes')
        self.assertEqual(service['spec']['ports'], [{'name': 'webapp', 'port': 9120, 'targetPort': 'webapp'}])
        policy = self.get('NetworkPolicy', 'hermes', 'hermes')['spec']
        ingress = next(rule for rule in policy['ingress'] if rule['ports'][0]['port'] == 9120)
        self.assertEqual(ingress['from'][0]['podSelector']['matchLabels']['gateway.envoyproxy.io/owning-gateway-name'], 'internal')
        self.assertEqual(next(rule for rule in policy['ingress'] if rule['ports'][0]['port'] == 8642)['from'][0]['namespaceSelector']['matchLabels']['kubernetes.io/metadata.name'], 'house')
        identity = next(rule for rule in policy['egress'] if rule['ports'][0]['port'] == 4443)
        self.assertEqual(identity['to'][0]['podSelector']['matchLabels']['gateway.envoyproxy.io/owning-gateway-name'], 'internal')

    def test_identity_listener_accepts_only_the_authentik_namespace_and_host(self):
        gateway = self.get('Gateway', 'internal', 'networking')
        listener = next(l for l in gateway['spec']['listeners'] if l['name'] == 'identity')
        self.assertEqual((listener['port'], listener['protocol'], listener['hostname']), (4443, 'HTTPS', 'auth.${DOMAIN}'))
        labels = listener['allowedRoutes']['namespaces']['selector']['matchLabels']
        admitted = [doc['metadata']['name'] for doc in self.docs if doc['kind'] == 'Namespace'
                    and all(doc['metadata'].get('labels', {}).get(key) == value for key, value in labels.items())]
        self.assertEqual(admitted, ['authentik'])
        identity_routes = [doc for doc in self.docs if doc['kind'] == 'HTTPRoute'
                           and any(ref.get('sectionName') == 'identity' for ref in doc['spec'].get('parentRefs', []))]
        self.assertEqual([(doc['metadata']['namespace'], doc['metadata']['name']) for doc in identity_routes], [('authentik', 'authentik')])
        self.assertEqual(identity_routes[0]['spec']['rules'][0]['backendRefs'], [{'name': 'authentik-server', 'port': 80}])

    def test_each_instance_has_an_independent_public_client_and_owner_group(self):
        config = self.get('ConfigMap', 'authentik-blueprints', 'authentik')
        entries = yaml.load(config['data']['blueprints.yaml'], Loader=BlueprintLoader)['entries']
        for instance in ('hermes', 'hermes-uri'):
            with self.subTest(instance=instance):
                group = next(entry for entry in entries if entry['model'] == 'authentik_core.group'
                             and entry['identifiers']['name'] == instance + '-owners')
                self.assertFalse(group['attrs']['is_superuser'])
                self.assertNotIn('users', group['attrs'])
                provider = next(entry for entry in entries if entry.get('id') == instance + '-provider')['attrs']
                self.assertEqual(provider['client_type'], 'public')
                self.assertNotIn('client_secret', provider)
                self.assertEqual(provider['client_id'], instance)
                self.assertEqual(provider['redirect_uris'], [{'matching_mode': 'strict', 'url': 'https://' + instance + '.${DOMAIN}/auth/callback'}])
                self.assertEqual(provider['grant_types'], ['authorization_code', 'refresh_token'])
                grants = [entry['identifiers']['group'] for entry in entries if entry['model'] == 'authentik_policies.policybinding'
                          and entry['identifiers']['target'] == instance]
                self.assertEqual(grants, [['authentik_core.group', ['name', 'admins']],
                                          ['authentik_core.group', ['name', instance + '-owners']]])
                app = next(entry for entry in entries if entry.get('id') == instance)['attrs']
                self.assertEqual(app['policy_engine_mode'], 'any')
                self.assertEqual(app['provider'], instance + '-provider')
        managed = self.get('ConfigMap', 'hermes-managed', 'hermes')
        policy = yaml.safe_load(managed['data']['config.yaml'])
        self.assertEqual(policy['dashboard']['oauth']['provider'], 'self-hosted')
        self.assertEqual(policy['dashboard']['oauth']['self_hosted']['issuer'], 'https://auth.${DOMAIN}:4443/application/o/hermes/')
        self.assertEqual(policy['dashboard']['oauth']['self_hosted']['scopes'], 'openid profile offline_access')

    def test_access_log_exclusion_covers_native_authorities_without_hiding_other_routes(self):
        expression = self.get('EnvoyProxy', 'internal', 'networking')['spec']['telemetry']['accessLog']['settings'][0]['matches'][0]
        patterns = re.findall(r'\.matches\("([^"\n]+)"\)', expression)
        self.assertEqual(len(patterns), 2)
        for authority in ('hermes.example.test', 'HERMES.example.test:443', 'hermes-uri.example.test', 'auth.example.test:4443'):
            self.assertTrue(any(re.search(pattern, authority) for pattern in patterns), authority)
        for authority in ('auth.example.test', 'grafana.example.test', 'home-assistant.example.test'):
            self.assertFalse(any(re.search(pattern, authority) for pattern in patterns), authority)
