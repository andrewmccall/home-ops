#!/usr/bin/env python3
"""Verify deployed native admission without credentials, model calls or user changes.

The authorize probe starts one short-lived PKCE handshake; no user signs in and
no code is redeemed. Actual app sign-in and administrator admission still need
verification with the intended operator's device.
"""

import argparse
import base64
import hashlib
import json
import secrets
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlencode, urlsplit


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args):
        return None


def get(url):
    request = urllib.request.Request(url, headers={'User-Agent': 'home-ops-native-access-check'})
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=15) as response:
            return response.status, response.headers, response.read(65536)
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read(65536)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--origin', default='https://hermes.andrewmccall.com')
    parser.add_argument('--issuer', default='https://auth.andrewmccall.com:4443/application/o/hermes/')
    parser.add_argument('--client-id', default='hermes')
    args = parser.parse_args()
    origin, issuer = args.origin.rstrip('/'), args.issuer.rstrip('/') + '/'
    if any(urlsplit(value).scheme != 'https' or urlsplit(value).username or urlsplit(value).query
           or urlsplit(value).fragment for value in (origin, issuer)):
        raise ValueError('Expected plain HTTPS origins and issuer')

    status, _, raw = get(issuer + '.well-known/openid-configuration')
    assert status == 200, 'Identity discovery unavailable'
    document = json.loads(raw)
    assert document['issuer'] == issuer, 'Issuer does not match identity listener'
    for field in ('authorization_endpoint', 'token_endpoint', 'jwks_uri'):
        assert urlsplit(document[field]).scheme == 'https', 'Identity endpoint lacks HTTPS'
        assert urlsplit(document[field]).netloc == urlsplit(issuer).netloc, 'Identity endpoint escaped listener'
    print('PASS: HTTPS identity discovery and endpoint origins')

    assert get(origin + '/api/health')[0] == 200, 'Native listener is not healthy'
    for path in ('/api/sessions', '/api/config', '/api/cron/jobs'):
        assert get(origin + path)[0] == 401, 'Protected native route did not require sign-in'
    print('PASS: native health and unauthenticated route denial')

    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
    query = urlencode({'provider': 'self-hosted', 'code_challenge': challenge, 'code_challenge_method': 'S256',
                       'redirect_uri': 'http://127.0.0.1:9876/callback', 'state': secrets.token_urlsafe(24)})
    status, headers, _ = get(origin + '/auth/native/authorize?' + query)
    assert status == 302, 'Native PKCE authorization did not start'
    target = urlsplit(headers['Location'])
    expected = urlsplit(document['authorization_endpoint'])
    assert (target.scheme, target.netloc, target.path) == (expected.scheme, expected.netloc, expected.path), 'Native sign-in escaped expected IdP'
    parameters = parse_qs(target.query)
    assert parameters.get('client_id') == [args.client_id], 'Wrong native OIDC client'
    assert parameters.get('redirect_uri') == [origin + '/auth/callback'], 'Wrong callback'
    assert parameters.get('code_challenge_method') == ['S256'], 'Upstream PKCE missing'
    assert 'offline_access' in parameters.get('scope', [''])[0].split(), 'Refresh scope missing'
    print('PASS: native PKCE redirects to the dedicated OIDC client and callback')
    print('MANUAL CHECK: sign in from the intended native app and verify administrator-only admission')


if __name__ == '__main__':
    try:
        main()
    except (AssertionError, OSError, ValueError, KeyError) as error:
        # Do not print redirected URLs, cookies, codes or exception bodies.
        print('FAIL: native access verification (' + type(error).__name__ + ')')
        raise SystemExit(1)
