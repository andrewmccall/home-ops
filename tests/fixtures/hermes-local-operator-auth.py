"""Executed inside the disposable, network-disabled exact-image runtime fixture.

This synthetic issuer exercises the Webapp's existing OIDC token verification;
it is not an identity provider for deployment. No accounts or keys are persisted.
"""

import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlencode, urlsplit

from cryptography.hazmat.primitives.asymmetric import ec
import jwt
from websockets.sync.client import connect


ISSUER = 'http://127.0.0.1:9444'
CLIENT = 'synthetic-operator'
KEY = ec.generate_private_key(ec.SECP256R1())
PUBLIC = KEY.public_key().public_numbers()
CODES = {}


def coordinate(value):
    return base64.urlsafe_b64encode(value.to_bytes(32, 'big')).rstrip(b'=').decode()


class Issuer(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        path = urlsplit(self.path)
        if path.path == '/.well-known/openid-configuration':
            body = {'issuer': ISSUER, 'authorization_endpoint': ISSUER + '/authorize',
                    'token_endpoint': ISSUER + '/token', 'jwks_uri': ISSUER + '/jwks'}
        elif path.path == '/jwks':
            body = {'keys': [{'kty': 'EC', 'crv': 'P-256', 'kid': 'synthetic', 'use': 'sig',
                              'alg': 'ES256', 'x': coordinate(PUBLIC.x), 'y': coordinate(PUBLIC.y)}]}
        elif path.path == '/authorize':
            params = parse_qs(path.query)
            code = secrets.token_urlsafe(32)
            CODES[code] = params['code_challenge'][0]
            callback = params['redirect_uri'][0] + '?' + urlencode({'code': code, 'state': params['state'][0]})
            self.send_response(302)
            self.send_header('Location', callback)
            self.end_headers()
            return
        else:
            self.send_error(404)
            return
        encoded = json.dumps(body).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_POST(self):
        params = parse_qs(self.rfile.read(int(self.headers['Content-Length'])).decode())
        challenge = CODES.pop(params.get('code', [''])[0], None)
        verifier = params.get('code_verifier', [''])[0]
        actual = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
        if self.path != '/token' or not challenge or actual != challenge:
            self.send_error(400)
            return
        encoded = json.dumps({'id_token': token(**self.server.claims),
                              'access_token': 'synthetic-idp-access', 'token_type': 'Bearer'}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args):
        return None


def request(path, token=None, *, body=None, cookie=None):
    headers = {'Host': 'hermes-local.invalid', 'X-Forwarded-Proto': 'https',
               'Content-Type': 'application/json'}
    if token is not None:
        headers['Authorization'] = 'Bearer ' + token
    if cookie:
        headers['Cookie'] = cookie
    req = urllib.request.Request('http://127.0.0.1:9120' + path, headers=headers,
                                 data=json.dumps(body).encode() if body is not None else None)
    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(req, timeout=5) as response:
            return response.status, response.read(), response.headers
    except urllib.error.HTTPError as error:
        return error.code, error.read(), error.headers


def token(**changes):
    now = int(time.time())
    claims = {'iss': ISSUER, 'aud': CLIENT, 'sub': 'synthetic-owner',
              'iat': now, 'exp': now + 300, **changes}
    return jwt.encode(claims, KEY, algorithm='ES256', headers={'kid': 'synthetic'})


server = ThreadingHTTPServer(('127.0.0.1', 9444), Issuer)
server.claims = {}
thread = threading.Thread(target=server.serve_forever, daemon=True)
thread.start()
try:
    # Admission is native Webapp OIDC; the separate operator API's bearer key
    # must not become a Webapp owner identity.
    for credential in (None, 'synthetic-runtime-test-key', token(aud='wrong-client'),
                       token(iss='http://127.0.0.1:9555'), token(exp=int(time.time()) - 3600)):
        for path in ('/api/sessions', '/api/config', '/api/cron', '/api/files'):
            status, _, _ = request(path, credential)
            assert status == 401, (path, status)
        status, _, _ = request('/api/auth/ws-ticket', credential, body={})
        assert status == 401, ('ws-ticket', status)
    # Native clients must complete the gateway's brokered sign-in. A bare IDP
    # token has not been issued to this native client and is correctly refused.
    assert request('/api/sessions', token())[0] == 401
    for claims in ({'aud': 'wrong-client'}, {'iss': 'http://127.0.0.1:9555'},
                   {'exp': int(time.time()) - 3600}, {}):
        server.claims = claims
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
        query = urlencode({'provider': 'self-hosted', 'code_challenge': challenge,
                           'code_challenge_method': 'S256', 'redirect_uri': 'http://127.0.0.1:9876/callback',
                           'state': 'synthetic-client-state'})
        status, _, headers = request('/auth/native/authorize?' + query)
        assert status == 302, ('authorize', status)
        cookie = '; '.join(value.split(';', 1)[0] for value in headers.get_all('Set-Cookie', []))
        try:
            with urllib.request.build_opener(NoRedirect).open(headers['Location'], timeout=5):
                raise AssertionError('synthetic issuer did not redirect')
        except urllib.error.HTTPError as redirect:
            assert redirect.code == 302, ('issuer', redirect.code)
            callback = urlsplit(redirect.headers['Location'])
        status, _, headers = request(callback.path + '?' + callback.query, cookie=cookie)
        if claims:
            assert status in (400, 401), ('invalid-upstream-claims', status)
            continue
        assert status == 302, ('verified-callback', status)
        reply = parse_qs(urlsplit(headers['Location']).query)
        assert reply['state'] == ['synthetic-client-state']
        exchange = {'code': reply['code'][0], 'code_verifier': verifier}
        status, body, _ = request('/auth/native/token', body=exchange)
        assert status == 200, ('native-token', status)
        access = json.loads(body)['access_token']
        assert request('/api/sessions', access)[0] == 200
        status, body, _ = request('/api/auth/ws-ticket', access, body={})
        assert status == 200, ('ws-ticket', status)
        ticket = json.loads(body)['ticket']
        with connect('ws://127.0.0.1:9120/api/ws?' + urlencode({'ticket': ticket}),
                     origin='https://hermes-local.invalid', open_timeout=5, close_timeout=2) as socket:
            ready = json.loads(socket.recv(timeout=5))
            assert ready.get('params', {}).get('type') == 'gateway.ready', 'missing gateway handshake'
        assert request('/auth/native/token', body=exchange)[0] == 400
    print('PASS: native Webapp completed brokered OIDC/PKCE sign-in, admitted the owner and opened a ticket-authenticated WebSocket')
    print('PASS: protected routes rejected missing/API-key/unissued credentials; native sign-in rejected wrong audience, wrong issuer, expired tokens and authorization-code replay')
finally:
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)
