"""Verify accounts against the configured existing auth service; issue guest capabilities."""
import hashlib
import os
import secrets
import re
from urllib.parse import urlsplit
import httpx
from fastapi import HTTPException


def auth_bridge_url():
    """Return the trusted account bridge only when its URL is safe and structurally valid."""
    endpoint = os.getenv('KIMI_AUTH_URL', '')
    if not endpoint:
        return None
    try:
        parsed = urlsplit(endpoint)
        _ = parsed.port
    except ValueError:
        return None
    if (not parsed.hostname or not parsed.path.endswith('/auth/me') or parsed.query or parsed.fragment
            or parsed.username or parsed.password):
        return None
    if parsed.scheme != 'https' and not (parsed.scheme == 'http' and parsed.hostname in {'localhost', '127.0.0.1'}):
        return None
    return endpoint


def auth_bridge_fingerprint():
    """Non-secret identity used by the local launcher to avoid reusing an agent wired to another API."""
    endpoint = auth_bridge_url()
    if not endpoint:
        return None
    parsed = urlsplit(endpoint)
    host = '127.0.0.1' if parsed.hostname in {'localhost', '127.0.0.1'} else parsed.hostname
    port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    normalized = f'{parsed.scheme}://{host}:{port}{parsed.path}'
    return hashlib.sha256(normalized.encode()).hexdigest()[:16]


def owner(request, response=None):
    bearer = request.headers.get('authorization', '')
    if not bearer and request.cookies.get('cr_session'):
        bearer = 'Bearer ' + request.cookies['cr_session']
    if bearer:
        if not bearer.startswith('Bearer ') or not re.fullmatch(r'[A-Za-z0-9_-]{20,512}', bearer[7:]):
            raise HTTPException(401, 'Invalid session credential')
        configured = os.getenv('KIMI_AUTH_URL')
        if not configured:
            raise HTTPException(503, 'Account auth bridge is not configured')
        endpoint = auth_bridge_url()
        if not endpoint:
            raise HTTPException(503, 'Invalid auth bridge configuration')
        try:
            r = httpx.get(endpoint, headers={'Cookie': 'cr_session=' + bearer[7:]}, timeout=5, follow_redirects=False)
            user = r.json().get('user') if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            raise HTTPException(503, 'Account verification unavailable') from None
        if not user or not isinstance(user.get('id'), str):
            raise HTTPException(401, 'Session expired; sign in again')
        return 'account:' + user['id']
    token = request.cookies.get('kimi_guest')
    if not token or len(token) != 64 or any(c not in '0123456789abcdef' for c in token):
        if response is None:
            raise HTTPException(401, 'Start a guest session first')
        token = secrets.token_hex(32)
        response.set_cookie('kimi_guest', token, httponly=True, samesite='strict', path='/agent', max_age=30*86400)
    return 'guest:' + token
