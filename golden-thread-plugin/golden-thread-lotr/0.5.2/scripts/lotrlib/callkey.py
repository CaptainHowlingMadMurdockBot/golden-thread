"""Call keys stop callers unable to send them (MCP-only sessions, other
programs, remote callers); a shell session of the same user can read the
stored key.
"""

import hashlib
import hmac
import secrets as random_secrets

from . import secrets

FIELD = "call_key_ref"
HOST = "lotr-call-key.invalid"


def ref_for(conn_id):
    digest = hashlib.sha256(conn_id.encode("utf-8")).hexdigest()
    return "store:lotr-callkey-" + digest[:32]


def problem(entry):
    if FIELD not in entry:
        return None
    try:
        if entry[FIELD] == ref_for(entry.get("id")):
            return None
    except Exception:
        pass
    return "invalid call_key_ref"


def required(conn):
    return FIELD in conn


def generate(conn_id, store_dir=None):
    from . import oauth

    ref = ref_for(conn_id)
    key = random_secrets.token_urlsafe(32)
    oauth.write_store_secret(ref[len("store:"):], secrets.wrap_hosts([HOST], key), store_dir)
    return ref


def remove(conn_id, store_dir=None):
    from . import oauth

    return oauth.delete_store_secret(ref_for(conn_id)[len("store:"):], store_dir)


def read(conn, store_dir=None):
    try:
        if not required(conn):
            return None
        ref = conn[FIELD]
        if ref != ref_for(conn["id"]):
            return None
        value = secrets.resolve(ref, store_dir=store_dir)
        if not isinstance(value, secrets.BoundSecret) or value.hosts != (HOST,):
            return None
        return secrets.for_host(value, HOST)
    except Exception:
        return None


def accepts(conn, presented, store_dir=None):
    try:
        if not required(conn):
            return True
        if not isinstance(presented, str) or not presented:
            return False
        key = read(conn, store_dir)
        if not isinstance(key, str):
            return False
        return hmac.compare_digest(
            hashlib.sha256(presented.encode("utf-8", errors="surrogatepass")).digest(),
            hashlib.sha256(key.encode("utf-8", errors="surrogatepass")).digest(),
        )
    except Exception:
        return False
