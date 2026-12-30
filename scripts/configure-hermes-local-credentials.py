#!/usr/bin/env python3
"""Create the isolated Secret out of band without local secret files, argument values or Git."""

import getpass
import json
import secrets
import subprocess
import sys
import warnings


def payload(provider_key, api_key):
    if not provider_key.strip() or not api_key:
        raise ValueError('empty_credential')
    return {
        'apiVersion': 'v1', 'kind': 'Secret', 'type': 'Opaque',
        'metadata': {'name': 'hermes-local-credentials', 'namespace': 'hermes-local'},
        'stringData': {'ANTHROPIC_API_KEY': provider_key.strip(), 'API_SERVER_KEY': api_key},
    }


def main():
    # The namespace and deny policy must already have been prepared through the
    # reviewed deployment procedure. This helper does not activate a workload.
    namespace = subprocess.run(['kubectl', 'get', 'namespace', 'hermes-local'], capture_output=True)
    if namespace.returncode:
        raise ValueError('isolated_namespace_not_prepared')
    policies = subprocess.run(['kubectl', '-n', 'hermes-local', 'get', 'networkpolicies', '-o', 'json'], capture_output=True)
    if policies.returncode:
        raise ValueError('isolated_policy_not_prepared')
    items = json.loads(policies.stdout).get('items', [])
    spec = items[0].get('spec', {}) if len(items) == 1 else {}
    if (spec.get('podSelector') != {} or set(spec.get('policyTypes', [])) != {'Ingress', 'Egress'}
            or spec.get('ingress', []) or spec.get('egress', [])):
        raise ValueError('expected_only_namespace_wide_deny_policy')
    if not sys.stdin.isatty():
        raise ValueError('interactive_terminal_required')
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        value = getpass.getpass('Dedicated Anthropic workspace API key: ')
    document = payload(value, secrets.token_urlsafe(32))
    # Create-only: rerunning cannot silently replace another credential or
    # invalidate a future frontend's API token. Kubernetes stores the secret.
    result = subprocess.run(['kubectl', 'create', '-f', '-'], input=json.dumps(document).encode(), capture_output=True)
    if result.returncode:
        raise ValueError('secret_creation_failed_or_secret_already_exists')
    print('Created isolated credentials outside Git; provider budget and activation still require verification')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, getpass.GetPassWarning):
        print('Failed to create isolated credentials; use an interactive terminal, check isolation and whether the Secret already exists')
        raise SystemExit(1)
