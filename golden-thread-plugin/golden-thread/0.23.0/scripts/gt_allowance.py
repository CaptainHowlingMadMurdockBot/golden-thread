"""Fetch and persist token-free ChatGPT plan usage records."""

import base64
import json
import os
import re
import stat
import tempfile
import urllib.request


USAGE_URL = 'https://chatgpt.com/backend-api/wham/usage'
_PROVIDER = re.compile(r'[a-z0-9-]{1,40}\Z')


def _provider_ok(provider):
    return isinstance(provider, str) and _PROVIDER.fullmatch(provider) is not None


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def fetch_chatgpt(auth_path, opener, now):
    record = {'provider': 'chatgpt-plan', 'ok': False, 'fetched_at': now}

    try:
        with open(auth_path, 'r', encoding='utf-8') as handle:
            tokens = json.load(handle)['tokens']
        access_token = tokens['access_token']
        account_id = tokens['account_id']
        if not isinstance(access_token, str) or not access_token:
            raise ValueError('missing access token')
        if not isinstance(account_id, str) or not account_id:
            raise ValueError('missing account id')
        payload = access_token.split('.')[1]
        payload += '=' * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
        exp = claims['exp']
        if not _number(exp) or not exp > now:
            raise ValueError('expired token')
    except (OSError, ValueError, TypeError, KeyError, IndexError, UnicodeError):
        record.update(needs_auth=True, error='sign-in missing or expired')
        return record

    try:
        req = urllib.request.Request(
            USAGE_URL,
            headers={
                'Authorization': 'Bearer ' + access_token,
                'ChatGPT-Account-Id': account_id,
                'Accept': 'application/json',
                'User-Agent': 'gt-allowance',
            },
            method='GET',
        )
        status, body = opener(req, 20)
    except Exception:
        record.update(needs_auth=False, error='unreachable')
        return record

    if status in (401, 403):
        record.update(needs_auth=True, status=status)
        return record
    if status != 200:
        record.update(needs_auth=False, error='http', status=status)
        return record

    try:
        rate_limit = json.loads(body)['rate_limit']
        limit_reached = rate_limit['limit_reached']
        if not isinstance(limit_reached, bool):
            raise ValueError('invalid limit')
        windows = {}
        for key in ('primary_window', 'secondary_window'):
            window = rate_limit.get(key)
            if window is None:
                continue
            seconds = window['limit_window_seconds']
            used = window['used_percent']
            resets = window['reset_at']
            if (not isinstance(seconds, int) or isinstance(seconds, bool)
                    or seconds < 0 or not _number(used) or not _number(resets)):
                raise ValueError('invalid window')
            label = {18000: '5h', 604800: 'week'}.get(seconds, str(seconds) + 's')
            windows[label] = {'used_percent': used, 'resets_at': resets}
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError):
        record.update(needs_auth=False, error='unreadable')
        return record

    record.update(ok=True, windows=windows, limit_reached=limit_reached)
    return record


def write_record(dir, rec):
    provider = rec.get('provider')
    if not _provider_ok(provider):
        raise ValueError('invalid provider')

    os.makedirs(dir, mode=0o700, exist_ok=True)
    directory_stat = os.stat(dir)
    if directory_stat.st_uid == os.getuid():
        os.chmod(dir, 0o700)

    stored = dict(rec)
    if not stored.get('ok'):
        previous = read_record(dir, provider)
        if previous is not None:
            source = previous if previous.get('ok') else previous.get('last_good')
            if isinstance(source, dict) and all(
                    key in source for key in ('windows', 'fetched_at', 'limit_reached')):
                stored['last_good'] = {
                    key: source[key] for key in ('windows', 'fetched_at', 'limit_reached')
                }

    path = os.path.join(dir, provider + '.json')
    fd, temporary = tempfile.mkstemp(dir=dir, prefix='.gt-allowance-')
    try:
        try:
            os.fchmod(fd, 0o600)
            data = json.dumps(stored).encode('utf-8')
            while data:
                written = os.write(fd, data)
                if written <= 0:
                    raise OSError('short write')
                data = data[written:]
        finally:
            os.close(fd)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return path


def read_record(dir, provider):
    if not _provider_ok(provider):
        return None
    try:
        path = os.path.join(dir, provider + '.json')
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
        fd = os.open(path, flags)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o600):
                return None
            chunks = []
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                chunks.append(chunk)
            result = json.loads(b''.join(chunks))
            return result if isinstance(result, dict) else None
        finally:
            os.close(fd)
    except Exception:
        return None
