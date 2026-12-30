"""Private operator review; run only through authorized Kubernetes exec access.

There is deliberately no matching HTTP endpoint in the provider adapter.
Digest output contains metadata; show explicitly discloses private content to
the operator's terminal. Never redirect that output into Git or shared logs.
"""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import time

from relay import Ledger, Refused


def timestamp(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def review(path, operation, *, days=7, call_id=None):
    path = Path(path)
    if not path.is_file():
        raise ValueError('audit_database_missing')
    if operation in ('pause', 'resume', 'resolve'):
        ledger = Ledger(path)
        if operation == 'resolve':
            ledger.resolve(call_id)
        else:
            ledger.pause(operation == 'pause')
        return {'operation': operation, 'recorded': True}
    # Read-only opening fails on corruption; it never creates an empty audit.
    with sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True) as db:
        db.row_factory = sqlite3.Row
        if operation == 'show':
            row = db.execute('SELECT * FROM calls WHERE id=?', (call_id,)).fetchone()
            if row is None:
                raise ValueError('call_not_found')
            return {'id': row['id'], 'created': timestamp(row['created']),
                    'capture_ended': timestamp(row['capture_ended']) if row['capture_ended'] is not None else None,
                    'state': row['state'], 'status': row['status'], 'replays': row['replays'],
                    'request': json.loads(row['request']),
                    'response': row['response'].decode('utf-8', errors='replace') if row['response'] is not None else None}
        if operation != 'digest' or type(days) is not int or not 1 <= days <= 90:
            raise ValueError('invalid_review_operation')
        # Do not select request/response columns for routine review summaries.
        rows = db.execute('SELECT id,created,state,status,replays FROM calls WHERE created>=? ORDER BY created',
                          (time.time() - days * 86400,)).fetchall()
        unresolved = db.execute("SELECT id,created,state,status FROM calls WHERE state IN ('pending','unknown') "
                                "OR (state='finished' AND created>=? AND status!=200) ORDER BY created",
                                (time.time() - days * 86400,)).fetchall()
        paused = db.execute("SELECT value FROM control WHERE key='paused'").fetchone()
        return {'period_days': days, 'calls': len(rows), 'replays': sum(row['replays'] for row in rows),
                'paused': bool(paused and paused[0] == 'true'),
                'review_required': [{'id': row['id'], 'created': timestamp(row['created']),
                                     'state': row['state'], 'status': row['status']}
                                    for row in unresolved],
                'billing': 'Review finalized usage and the spending limit in the dedicated provider workspace'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state-dir', default=os.environ.get('STATE_DIR'))
    sub = parser.add_subparsers(dest='operation', required=True)
    digest = sub.add_parser('digest', help='Metadata only; no prompts or replies')
    digest.add_argument('--days', type=int, choices=range(1, 91), default=7, metavar='1..90')
    sub.add_parser('show', help='Explicitly print a private request and response').add_argument('call_id')
    sub.add_parser('resolve', help='Acknowledge an interrupted call after reviewing provider usage').add_argument('call_id')
    sub.add_parser('pause')
    sub.add_parser('resume', help='Resume admission after operator review')
    args = parser.parse_args()
    if not args.state_dir:
        parser.error('state directory required')
    try:
        result = review(Path(args.state_dir) / 'state.db', args.operation,
                        days=getattr(args, 'days', 7), call_id=getattr(args, 'call_id', None))
    except (Refused, ValueError, sqlite3.Error):
        parser.exit(1, 'Operator action failed; check private storage and review the requested action\n')
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
