import urllib.parse
import re


def _clean(s):
    if not isinstance(s, str):
        s = str(s)
    s = re.sub(r'[\x00-\x1f\x7f]', ' ', s)
    if len(s) > 200:
        s = s[:200]
    return s


def _host(url):
    try:
        parsed = urllib.parse.urlparse(url)
        return parsed.hostname.lower() if parsed.hostname else ""
    except Exception:
        return ""


def _first_word(s):
    if not isinstance(s, str):
        return ""
    s = s.strip()
    if not s:
        return ""
    return s.split()[0].lower()


def _param(www_auth, key):
    if not isinstance(www_auth, str):
        return None
    key = key.lower()
    # Match key="value" or key=value
    pattern = r'(?:^|,\s*)' + re.escape(key) + r'\s*=\s*"?([^",\s]+)"?'
    m = re.search(pattern, www_auth, re.IGNORECASE)
    if m:
        return m.group(1)
    return None


def _is_mcp_body(body):
    if not isinstance(body, str):
        return False
    try:
        import json
        data = json.loads(body)
        if not isinstance(data, dict):
            return False
        result = data.get("result")
        if not isinstance(result, dict):
            return False
        if "serverInfo" in result or "protocolVersion" in result:
            return True
    except Exception:
        return False
    return False


def _judge_oauth(pr, asv, out):
    """Rule 4: Judge OAuth documents. Returns True if signin decided."""
    if not isinstance(pr, dict) or not isinstance(asv, dict):
        return False

    # Check authorization_servers vs issuer
    auth_servers = pr.get("authorization_servers")
    issuer = asv.get("issuer")
    
    if isinstance(auth_servers, list) and auth_servers and isinstance(issuer, str):
        issuer_normalized = issuer.rstrip("/")
        match_found = False
        for srv in auth_servers:
            if isinstance(srv, str) and srv.rstrip("/") == issuer_normalized:
                match_found = True
                break
        if not match_found:
            out["signin"] = "unknown"
            out["setup_supported"] = False
            out["warnings"].append("issuer mismatch")
            return True

    # Check PKCE
    cc_methods = asv.get("code_challenge_methods_supported")
    if isinstance(cc_methods, list):
        if "S256" not in cc_methods:
            out["signin"] = "unknown"
            out["setup_supported"] = False
            out["warnings"].append("no PKCE S256; not offered")
            return True
    else:
        # If key missing or not list, treat as missing S256
        out["signin"] = "unknown"
        out["setup_supported"] = False
        out["warnings"].append("no PKCE S256; not offered")
        return True

    auth_ep = asv.get("authorization_endpoint")
    reg_ep = asv.get("registration_endpoint")
    dev_ep = asv.get("device_authorization_endpoint")

    # Determine signin type
    if isinstance(auth_ep, str):
        if isinstance(reg_ep, str):
            out["signin"] = "oauth-dynamic"
            out["warnings"].append("registration is advertised; discovery never registers")
        else:
            out["signin"] = "oauth-preregistered"
        out["setup_supported"] = True
        out["confidence"] = "high"
    elif isinstance(dev_ep, str):
        out["signin"] = "oauth-device-only"
        out["setup_supported"] = False
        out["warnings"].append("device code only; LOTR cannot do that yet")
    else:
        # No auth endpoint and no device endpoint
        return False

    # Scopes
    scopes = pr.get("scopes_supported")
    if isinstance(scopes, list):
        clean_scopes = []
        for s in scopes:
            if isinstance(s, str):
                if len(s) <= 100:
                    clean_scopes.append(s)
                else:
                    clean_scopes.append(s[:100])
                if len(clean_scopes) >= 50:
                    break
        out["scopes"] = clean_scopes

    # Hosts
    resource_host = out.get("resource_host", "")
    signin_host = ""
    
    ep_to_use = auth_ep if isinstance(auth_ep, str) else (dev_ep if isinstance(dev_ep, str) else None)
    if ep_to_use:
        signin_host = _host(ep_to_use)
    
    out["signin_host"] = signin_host
    
    if resource_host and signin_host and resource_host != signin_host:
        out["warnings"].append(f"sign-in host differs from the resource host: {signin_host}")

    return True


def _apply_scheme(spec, out, https):
    if not isinstance(spec, dict):
        return False
    t = spec.get("type")
    if t == "apiKey":
        where = spec.get("in")
        if where == "header":
            out["signin"] = "api-key-header"
            nm = spec.get("name")
            out["api_key_header"] = nm if isinstance(nm, str) else None
            out["setup_supported"] = True
        else:
            out["signin"] = "unknown"
            out["setup_supported"] = False
            out["warnings"].append("a key in the query string or a cookie is refused")
        return True
    if t == "http":
        scheme = spec.get("scheme")
        if scheme == "bearer":
            out["signin"] = "bearer-token"
            out["setup_supported"] = True
            return True
        if scheme == "basic":
            out["signin"] = "basic"
            out["setup_supported"] = https
            out["warnings"].append("basic sign-in sends the password on every call")
            return True
        out["signin"] = "unknown"
        out["setup_supported"] = False
        out["warnings"].append(_clean(str(scheme)) + " sign-in is not supported")
        return True
    if t in ("oauth2", "openIdConnect"):
        out["signin"] = "oauth-preregistered"
        out["setup_supported"] = False
        out["warnings"].append("OAuth endpoints not given; use discovery on the server")
        return True
    return False


def _apply_openapi_schemes(openapi, out, https):
    """Rule 6; returns True if signin decided."""
    if not isinstance(openapi, dict):
        return False
    schemes = openapi.get("schemes")
    if not isinstance(schemes, dict):
        return False
    
    # Check operation_security first
    opsec = openapi.get("operation_security")
    if isinstance(opsec, list) and opsec:
        all_empty = True
        for entry in opsec:
            if isinstance(entry, list):
                if entry: # Not empty
                    all_empty = False
                    break
            else:
                all_empty = False
                break
        
        if all_empty:
            out["signin"] = "none"
            out["warnings"].append("every operation overrides security to none")
            return True

    # Process schemes
    security = openapi.get("security")
    if isinstance(security, list) and security:
        for entry in security:
            if isinstance(entry, list) and entry:
                for name in entry:
                    if isinstance(name, str) and name in schemes:
                        return _apply_scheme(schemes[name], out, https)
            elif isinstance(entry, str) and entry in schemes:
                return _apply_scheme(schemes[entry], out, https)
    
    # Fallback: first scheme
    for name, spec in schemes.items():
        return _apply_scheme(spec, out, https)
    
    return False


def classify(probe):
    out = {
        "protocol": "unknown",
        "signin": "unknown",
        "evidence": [],
        "warnings": [],
        "setup_supported": False,
        "confidence": "low",
        "resource_host": "",
        "signin_host": "",
        "scopes": [],
        "api_key_header": None,
    }
    
    try:
        if not isinstance(probe, dict):
            return out
        
        url = probe.get("url")
        https = False
        if isinstance(url, str):
            out["resource_host"] = _host(url)
            https = url.lower().startswith("https://")
        
        # Rule 1: url not https
        if isinstance(url, str) and not https:
            out["setup_supported"] = False
            out["warnings"].append("plain http is refused")
            # Continue classification

        init = probe.get("initialize")
        get = probe.get("get")
        openapi = probe.get("openapi")
        pr = probe.get("protected_resource")
        asv = probe.get("auth_server")

        init_status = None
        init_headers = {}
        init_body = None
        if isinstance(init, dict):
            s = init.get("status")
            if isinstance(s, int):
                init_status = s
            h = init.get("headers")
            if isinstance(h, dict):
                init_headers = h
            init_body = init.get("body")
        
        get_status = None
        get_headers = {}
        get_body = None
        if isinstance(get, dict):
            s = get.get("status")
            if isinstance(s, int):
                get_status = s
            h = get.get("headers")
            if isinstance(h, dict):
                get_headers = h
            get_body = get.get("body")

        # Protocol detection
        if init_status == 200 and _is_mcp_body(init_body):
            out["protocol"] = "mcp-streamable-http"
        else:
            ct = get_headers.get("content-type", "")
            if isinstance(ct, str) and ct.lower().startswith("text/event-stream"):
                out["protocol"] = "mcp-sse"
            elif isinstance(openapi, dict):
                out["protocol"] = "rest"

        decided = False

        # Rule 2: initialize 200 with MCP body
        if init_status == 200 and _is_mcp_body(init_body):
            out["signin"] = "none"
            out["confidence"] = "medium"
            out["evidence"].append("initialize answered without credentials")
            out["warnings"].append("operations may still need sign-in")
            decided = True

        # Rule 3: 401/403 with www-authenticate
        if not decided:
            for status, headers, body in (
                    (init_status, init_headers, init_body),
                    (get_status, get_headers, get_body)):
                if status not in (401, 403):
                    continue
                www = headers.get("www-authenticate")
                if not isinstance(www, str) or not www.strip():
                    continue
                
                scheme = _first_word(www)
                
                if scheme == "bearer":
                    rm = _param(www, "resource_metadata")
                    if rm is not None or isinstance(pr, dict):
                        if _judge_oauth(pr, asv, out):
                            decided = True
                            break # Decided by OAuth logic
                    
                    if not decided:
                        out["signin"] = "bearer-token"
                        out["setup_supported"] = True
                        out["confidence"] = "medium"
                        decided = True
                        break
                        
                elif scheme == "basic":
                    out["signin"] = "basic"
                    out["setup_supported"] = https
                    out["warnings"].append("basic sign-in sends the password on every call")
                    decided = True
                    break
                else:
                    out["signin"] = "unknown"
                    out["setup_supported"] = False
                    scheme_name = scheme.capitalize() if scheme else "Unknown"
                    out["warnings"].append(_clean(scheme_name) + " sign-in is not supported")
                    decided = True
                    break

        # Rule 5: Bare 401/403 or HTML body
        if not decided:
            for status, body in ((init_status, init_body), (get_status, get_body)):
                if status in (401, 403):
                    # Check if we missed www-authenticate (since loop above continued if missing)
                    # But we need to know if headers had www-authenticate. 
                    # Re-check headers for this specific status
                    headers = init_headers if status == init_status else get_headers
                    www = headers.get("www-authenticate")
                    
                    has_www = isinstance(www, str) and www.strip()
                    
                    is_html = isinstance(body, str) and body.startswith("<")
                    
                    if not has_www or is_html:
                        if is_html:
                            out["evidence"].append(_clean(f"status {status} returned an HTML page"))
                        else:
                            out["evidence"].append(_clean(f"status {status} with no www-authenticate"))
                        out["signin"] = "unknown"
                        out["confidence"] = "low"
                        decided = True
                        break

        # Rule 6: OpenAPI schemes
        if not decided or out["protocol"] == "rest":
            if out["signin"] == "unknown" or out["protocol"] == "rest":
                _apply_openapi_schemes(openapi, out, https)
                if out["signin"] != "unknown":
                    decided = True

        # Rule 7: Defaults (already set)
        # Ensure confidence is set if not already
        if out["confidence"] not in ("high", "medium", "low"):
            out["confidence"] = "low"

        out["evidence"] = [_clean(e) for e in out["evidence"]]
        out["warnings"] = [_clean(w) for w in out["warnings"]]
        return out
        
    except Exception:
        return {
            "protocol": "unknown",
            "signin": "unknown",
            "evidence": [],
            "warnings": [],
            "setup_supported": False,
            "confidence": "low",
            "resource_host": "",
            "signin_host": "",
            "scopes": [],
            "api_key_header": None,
        }
