"""Build a read-only no-tools policy using the exact image's registered toolsets."""

import json
import os
from pathlib import Path


def locked_policy(base, toolsets, platforms):
    policy = json.loads(json.dumps(base))
    policy['agent']['disabled_toolsets'] = sorted(toolsets)
    policy['platform_toolsets'] = {name: [] for name in sorted(set(platforms) | {'cli', 'api_server', 'cron', 'webhook'})}
    return policy


def prepare(home, output, policy, auth_cache):
    os.umask(0o077)
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    home.chmod(0o700)
    # No importing credentials, profiles or integration settings from another instance.
    if any((home / name).exists() or (home / name).is_symlink() for name in ('.env', 'profiles')):
        raise ValueError('unexpected_existing_credentials_or_profiles')
    auth_file = auth_cache / 'auth.json'
    link = home / 'auth.json'
    if link.is_symlink():
        if link.readlink() != auth_file:
            raise ValueError('unexpected_auth_cache_link')
    elif link.exists():
        raise ValueError('unexpected_existing_credentials_or_profiles')
    auth_cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    auth_cache.chmod(0o700)
    # Hermes caches provider credentials even with an environment-backed API key.
    # Its auth-store writer supports symlink targets; keep that store ephemeral.
    auth_file.write_text(json.dumps({'version': 1, 'providers': {}, 'credential_pool': {}}) + '\n')
    auth_file.chmod(0o600)
    if not link.is_symlink():
        link.symlink_to(auth_file)
    for name in ('workspace', 'logs'):
        (home / name).mkdir(mode=0o700, exist_ok=True)
        (home / name).chmod(0o700)
    # Configuration is wholly operator-owned; conversational state is kept separately.
    (home / 'config.yaml').write_text('{}\n')
    output.mkdir(parents=True, exist_ok=True)
    (output / 'config.yaml').write_text(json.dumps(policy, indent=2) + '\n')


def main():
    os.umask(0o077)
    from ruamel.yaml import YAML
    from hermes_cli.platforms import PLATFORMS
    from tools.toolsets import get_all_toolsets, _get_platform_tools

    base = YAML(typ='safe').load(Path('/etc/hermes-local/config.yaml').read_text())
    draft = locked_policy(base, get_all_toolsets(), PLATFORMS)
    # Platform discovery can register additional toolsets (including A2A). Resolve
    # it before sealing the deny list; the main process independently checks it.
    for platform in draft['platform_toolsets']:
        _get_platform_tools(draft, platform)
    policy = locked_policy(base, get_all_toolsets(), PLATFORMS)
    # The emptyDir root belongs to root with fsGroup write access. Create a
    # private child owned by the non-root init user, rather than chmod that root.
    prepare(Path(os.environ['HERMES_HOME']), Path('/run/hermes-managed'), policy, Path('/run/hermes-auth/store'))
    print('Prepared isolated Hermes policy')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        print('Failed to prepare isolated Hermes policy')
        raise SystemExit(1)
