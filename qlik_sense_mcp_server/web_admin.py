"""Internal admin ASGI service. Run separately from the MCP gateway."""

import hashlib
import hmac
import os
import re
import secrets
import sys
import time
from collections import deque
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.responses import HTMLResponse, RedirectResponse
from starlette.routing import Route

from . import admin_store as store

COOKIE = '__Host-qlik-admin'
SESSION_SECONDS = 1800


def password_hash(password, salt):
    return hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, 600_000)


def identity(value):
    if not value or len(value) > 255 or value != value.strip() or not value.isprintable():
        raise ValueError('Enter a non-empty Qlik user ID and directory without surrounding spaces.')
    return value


def expiry_timestamp(selected, now, max_days):
    try:
        expires = int(datetime.strptime(selected, '%Y-%m-%dT%H:%M').replace(tzinfo=timezone.utc).timestamp())
    except (ValueError, OverflowError) as exc:
        raise ValueError('Select a valid expiration date and time in UTC.') from exc
    if not now < expires <= now + max_days * 86400:
        raise ValueError(f'Expiry must be in the future and within {max_days} days.')
    return expires


def issue_token(key, claim_names, options, user, directory, expiry_utc, max_days, actor):
    import jwt

    user, directory = identity(user), identity(directory)
    now = int(time.time())
    expires = expiry_timestamp(expiry_utc, now, max_days)
    jti = str(uuid4())
    claims = {**options, claim_names[0]: user, claim_names[1]: directory,
              'iat': now - 30, 'exp': expires, 'jti': jti}
    token = jwt.encode(claims, key, algorithm='RS256')
    fp = hashlib.sha256(token.encode('ascii')).digest()
    deployment = store.deployment()
    with store.db() as cur:
        cur.execute('INSERT INTO mcp_token_registry (fingerprint, deployment, jwt_id, qlik_user_id, '
                    'qlik_user_directory, issued_at, expires_at) VALUES (%s,%s,%s,%s,%s,%s,%s)',
                    (fp, deployment, jti, user, directory, claims['iat'], expires))
        cur.execute('INSERT INTO mcp_admin_audit (deployment,event_type,actor,token_fingerprint) '
                    'VALUES (%s,%s,%s,%s)', (deployment, 'token_issued', actor, fp))
    return token


def save_catalog(form, actor):
    try:
        aid = store.app_guid(form.get('app_id', ''))
    except ValueError as exc:
        raise ValueError('Enter a valid Qlik app GUID.') from exc
    values = tuple(form.get(field, '').strip() for field in store.FIELDS)
    if any(len(value) > 3000 for value in values):
        raise ValueError('Catalog fields must be no more than 3,000 characters each.')
    published = form.get('publish') == 'yes'
    if published and not any(values[:3]):
        raise ValueError('A published entry needs at least a summary, alias, or example question.')
    deployment = store.deployment()
    with store.db() as cur:
        cur.execute('INSERT INTO mcp_app_catalog (deployment,app_id,summary,aliases,example_questions,'
                    'exclusions,preferred_source,is_published) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) '
                    'ON DUPLICATE KEY UPDATE summary=VALUES(summary),aliases=VALUES(aliases),'
                    'example_questions=VALUES(example_questions),exclusions=VALUES(exclusions),'
                    'preferred_source=VALUES(preferred_source),is_published=VALUES(is_published)',
                    (deployment, aid, *values, published))
        cur.execute('INSERT INTO mcp_admin_audit (deployment,event_type,actor,app_id) VALUES (%s,%s,%s,%s)',
                    (deployment, 'catalog_published' if published else 'catalog_draft_saved', actor, aid))


def dashboard_data(aid):
    dep = store.deployment()
    with store.db() as cur:
        cur.execute('SELECT app_id,is_published FROM mcp_app_catalog WHERE deployment=%s '
                    'ORDER BY updated_at DESC LIMIT %s', (dep, store.CATALOG_CAP))
        entries = cur.fetchall()
        selected = {}
        if aid:
            cur.execute('SELECT * FROM mcp_app_catalog WHERE deployment=%s AND app_id=%s',
                        (dep, store.app_guid(aid)))
            selected = cur.fetchone() or {}
        cur.execute('SELECT qlik_user_id,qlik_user_directory,expires_at,revoked_at,mcp_cutoff_at '
                    'FROM mcp_token_registry WHERE deployment=%s ORDER BY issued_at DESC LIMIT 100', (dep,))
        return entries, selected, cur.fetchall()


def page(title, body, status=200):
    return HTMLResponse(f'''<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{escape(title)}</title>
<style>body{{font:1rem system-ui;max-width:54rem;margin:2rem auto;padding:0 1rem;color:#172734}}
label{{display:block;margin:.7rem 0}} textarea{{width:100%;min-height:4rem;box-sizing:border-box}}
fieldset{{margin:1rem 0;border:1px solid #87939e}} button{{padding:.5rem .9rem}} li{{overflow-wrap:anywhere}}
:focus-visible{{outline:3px solid #2465a1;outline-offset:3px}}</style></head>
<body><main><h1>{escape(title)}</h1>{body}</main></body></html>''', status)


def login_page(status=200, notice=''):
    return page('Qlik MCP Admin', f'''<p role="status">{escape(notice)}</p>
<form action="/login" method="post"><label>Username <input name="username" autocomplete="username" required></label>
<label>Password <input type="password" name="password" autocomplete="current-password" required></label>
<button>Sign in</button></form>''', status)


def dashboard(entries, selected, tokens, max_days):
    aid = escape(selected.get('app_id', ''), quote=True)
    items = ''.join(f'<li><a href="/?app={escape(row["app_id"], quote=True)}">{escape(row["app_id"])}</a>'
                    f' — {"Published" if row["is_published"] else "Draft"}</li>' for row in entries)
    editors = ''.join(f'<label>{field.replace("_", " ").capitalize()} '
                      f'<textarea name="{field}" maxlength="3000">{escape(selected.get(field, ""))}</textarea>'
                      '</label>' for field in store.FIELDS)
    checked = ' checked' if selected.get('is_published') else ''
    now = int(time.time())
    inventory = []
    for r in tokens:
        deadline = min(r['expires_at'], r['mcp_cutoff_at'] if r['mcp_cutoff_at'] is not None else r['expires_at'])
        status = 'Revoked' if r['revoked_at'] is not None else ('Expired' if deadline <= now else 'Issued')
        when = datetime.fromtimestamp(r['expires_at'], timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
        who = escape(r['qlik_user_directory'] + '\\' + r['qlik_user_id'])
        inventory.append(f'<li>{who} — {status}; signed expiry {when}</li>')
    return page('Qlik MCP Admin', f'''
<form action="/logout" method="post"><button>Sign out</button></form>
<h2>App catalog</h2><p><a href="/">New entry</a>. Publication affects recommendations only.</p>
<ul>{items or '<li>No entries yet.</li>'}</ul>
<form method="post" action="/catalog"><fieldset><legend>Catalog entry</legend>
<label>Qlik app GUID <input name="app_id" value="{aid}" maxlength="36" required></label>{editors}
<label><input name="publish" type="checkbox" value="yes"{checked}> Publish for discovery</label>
<button>Save entry</button></fieldset></form>
<h2>Tokens</h2><p>This pilot issues tokens and records their signed expiry. MCP revocation and renewal are not enabled here.</p>
<form method="post" action="/tokens/issue"><fieldset><legend>Issue a Qlik JWT</legend>
<label>Qlik user ID <input name="user_id" maxlength="255" required></label>
<label>Qlik user directory <input name="directory" maxlength="255" required></label>
<label>Expires at (UTC, maximum {max_days} days) <input name="expiry_utc" type="datetime-local" required></label>
<label><input type="checkbox" name="confirm" value="yes" required> I have checked the Qlik user ID and directory.</label>
<button>Issue token</button></fieldset></form>
<h3>Recent tokens</h3><ul>{''.join(inventory) or '<li>No tokens issued yet.</li>'}</ul>''')


async def read_form(request):
    if request.headers.get('content-type', '').split(';', 1)[0].strip() != 'application/x-www-form-urlencoded':
        raise ValueError('Unsupported form encoding.')
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 65536:
            raise ValueError('Form is too large.')
        body.extend(chunk)
    values = parse_qs(body.decode('ascii'), keep_blank_values=True, max_num_fields=16, errors='strict')
    if any(len(items) != 1 for items in values.values()):
        raise ValueError('Duplicate form field.')
    return {name: items[0] for name, items in values.items()}


def create_app():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

    username = identity(os.environ['ADMIN_USERNAME'])
    salt_hex, digest_hex = os.environ['ADMIN_PASSWORD_HASH'].split(':')
    salt, digest = bytes.fromhex(salt_hex), bytes.fromhex(digest_hex)
    origin = os.environ['ADMIN_ORIGIN'].rstrip('/')
    url = urlsplit(origin)
    if (len(salt) != 16 or len(digest) != 32 or url.scheme != 'https' or not url.hostname
            or url.username or url.password or url.path or url.query or url.fragment):
        raise ValueError('Invalid admin password hash or HTTPS origin configuration.')
    key = serialization.load_pem_private_key(Path(os.environ['ADMIN_SIGNING_KEY_FILE']).read_bytes(), password=None)
    if not isinstance(key, RSAPrivateKey) or key.key_size < 2048:
        raise ValueError('Expected an RSA signing key of at least 2048 bits.')
    names = (os.getenv('ADMIN_JWT_USER_ID_CLAIM', 'userId'), os.getenv('ADMIN_JWT_USER_DIR_CLAIM', 'userDirectory'))
    if len(set(names)) != 2 or set(names) & {'exp','iat','jti','nbf','iss','aud','sub'} or not all(names):
        raise ValueError('Invalid Qlik identity claim configuration.')
    options = {claim: os.environ[var] for claim,var in [('iss','ADMIN_JWT_ISSUER'),('aud','ADMIN_JWT_AUDIENCE')]
               if os.getenv(var)}
    max_days = int(os.getenv('ADMIN_MAX_TOKEN_DAYS', '90'))
    if not 1 <= max_days <= 365:
        raise ValueError('ADMIN_MAX_TOKEN_DAYS must be between 1 and 365.')
    store.deployment()
    sessions, attempts = {}, deque()

    async def dispatch(request):
        path = request.url.path
        now = time.monotonic()
        for session, deadline in list(sessions.items()):
            if deadline <= now:
                sessions.pop(session, None)
        sid = request.cookies.get(COOKIE)
        if request.method == 'POST' and request.headers.get('origin') != origin:
            return page('Request refused', '<p>Submit the form from the admin HTTPS origin.</p>', 403)
        if path == '/login':
            while attempts and attempts[0] < now - 60:
                attempts.popleft()
            if len(attempts) >= 10:
                return login_page(429, 'Too many sign-in attempts. Try again in a minute.')
            attempts.append(now)
            form = await read_form(request)
            provided = form.get('password', '')
            if len(provided) > 1024:
                return login_page(401, 'Invalid credentials.')
            candidate = await run_in_threadpool(password_hash, provided, salt)
            user_ok = hmac.compare_digest(form.get('username', '').encode(), username.encode())
            if not (hmac.compare_digest(candidate, digest) and user_ok):
                return login_page(401, 'Invalid credentials.')
            sessions.pop(sid, None)
            if len(sessions) >= 32:
                sessions.pop(next(iter(sessions)))
            new_sid = secrets.token_urlsafe(32)
            sessions[new_sid] = time.monotonic() + SESSION_SECONDS
            response = RedirectResponse('/', status_code=303)
            response.set_cookie(COOKIE, new_sid, max_age=SESSION_SECONDS, secure=True,
                                httponly=True, samesite='strict')
            return response
        if sid not in sessions:
            return login_page(401 if request.method == 'POST' else 200)
        if path == '/logout':
            sessions.pop(sid, None)
            response = RedirectResponse('/', status_code=303)
            response.delete_cookie(COOKIE, secure=True, httponly=True, samesite='strict')
            return response
        if path == '/catalog':
            form = await read_form(request)
            await run_in_threadpool(save_catalog, form, username)
            return RedirectResponse('/?app=' + store.app_guid(form['app_id']), status_code=303)
        if path == '/tokens/issue':
            form = await read_form(request)
            if form.get('confirm') != 'yes':
                raise ValueError('Confirm the Qlik user ID and directory before issuing.')
            token = await run_in_threadpool(issue_token, key, names, options, form.get('user_id', ''),
                                            form.get('directory', ''), form.get('expiry_utc', ''), max_days, username)
            return page('Token issued', '<p>Copy this token now and hand it off securely. It cannot be shown again.</p>'
                        '<label>Qlik JWT<textarea readonly>' + escape(token) + '</textarea></label>'
                        '<p><a href="/">Back to admin</a></p>')
        return dashboard(*(await run_in_threadpool(dashboard_data, request.query_params.get('app'))), max_days)

    async def endpoint(request):
        try:
            response = await dispatch(request)
        except (ValueError, UnicodeError) as exc:
            # Never render an exception that may contain bearer material or service details.
            message = str(exc)
            safe = ('Enter ', 'Select ', 'Expiry must ', 'Catalog fields ', 'A published ', 'Confirm ')
            if not message.startswith(safe):
                message = 'The form or app ID is invalid.'
            response = page('Invalid request', '<p>' + escape(message) + '</p><a href="/">Back to admin</a>', 400)
        except Exception:
            print('Admin request failed; check database and signer configuration.', file=sys.stderr)
            response = page('Admin unavailable', '<p>The request could not be completed.</p><a href="/">Back to admin</a>', 503)
        response.headers.update({'Cache-Control': 'no-store', 'Pragma': 'no-cache', 'Referrer-Policy': 'no-referrer',
            'X-Content-Type-Options': 'nosniff', 'X-Frame-Options': 'DENY',
            'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"})
        return response

    return Starlette(routes=[Route('/', endpoint, methods=['GET']), Route('/login', endpoint, methods=['POST']),
                             Route('/logout', endpoint, methods=['POST']), Route('/catalog', endpoint, methods=['POST']),
                             Route('/tokens/issue', endpoint, methods=['POST'])])


if __name__ == '__main__':
    import uvicorn
    uvicorn.run(create_app(), host=os.getenv('ADMIN_HOST', '127.0.0.1'),
                port=int(os.getenv('ADMIN_PORT', '8001')), access_log=False, proxy_headers=False)
