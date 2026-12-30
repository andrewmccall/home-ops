"""Start the single foreground gateway, with all process output kept on private storage."""

import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys


def validate_policy(config, known_toolsets, resolve_platform, select_tools):
    if config.get('model', {}).get('provider') != 'anthropic':
        raise ValueError('unexpected_provider')
    if config.get('model', {}).get('base_url') != 'https://api.anthropic.com':
        raise ValueError('unexpected_provider_endpoint')
    if config.get('fallback_model') or config.get('fallback_providers') or config.get('mcp_servers'):
        raise ValueError('unexpected_fallback_or_mcp')
    disabled = config['agent']['disabled_toolsets']
    if not set(known_toolsets).issubset(disabled):
        raise ValueError('uncovered_toolsets')
    for platform in config['platform_toolsets']:
        if resolve_platform(config, platform):
            raise ValueError('platform_has_tools')
    # Also test the broadest selection (None means every tool), covering per-job
    # and subagent attempts to enable a composite toolset despite global denial.
    if select_tools(None, disabled, True):
        raise ValueError('global_tool_denial_failed')


def supervise(command):
    """Forward shutdown and reap adopted children when this process owns PID 1."""
    child = subprocess.Popen(command, start_new_session=True)

    def forward(signum, _frame):
        try:
            os.killpg(child.pid, signum)
        except ProcessLookupError:
            pass

    previous = {signum: signal.signal(signum, forward) for signum in (signal.SIGTERM, signal.SIGINT)}
    try:
        while True:
            pid, status = os.waitpid(-1, 0)
            if pid == child.pid:
                child.returncode = os.waitstatus_to_exitcode(status)
                return child.returncode if child.returncode >= 0 else 128 - child.returncode
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def main():
    os.umask(0o077)
    home = Path(os.environ['HERMES_HOME'])
    log = os.open(home / 'logs/process.log', os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    os.dup2(log, 1)
    os.dup2(log, 2)
    os.close(log)
    from hermes_cli.config import load_config
    from tools.toolsets import get_all_toolsets, _get_platform_tools, _select_tool_names

    validate_policy(load_config(), get_all_toolsets(), _get_platform_tools, _select_tool_names)
    if sys.argv[1:] == ['--check']:
        return
    if sys.argv[1:] != ['--gateway-child']:
        raise SystemExit(supervise([sys.executable, __file__, '--gateway-child']))
    sys.argv = ['hermes', 'gateway', 'run']
    runpy.run_module('hermes_cli.main', run_name='__main__')


if __name__ == '__main__':
    main()
