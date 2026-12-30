#!/usr/bin/env bash
set -euo pipefail

# Prepares gt's own private repository on a Gitea server that already runs.
# The Mac part sends this same file to the server over ssh; the part after
# --on-server runs there. No token is ever put on a command line or printed.

LIMITED_ACCOUNTS="gt-mac gt-phone"
# Expanded by the shell on the server, never on the Mac.
REMOTE_DIR='"${GT_TOKEN_DIR:-/etc/gitea/gt-tokens}"'
HASH_PY='import hashlib,sys;print(hashlib.sha256(sys.stdin.buffer.read().strip()).hexdigest())'

RE_SSH='^[A-Za-z0-9._-]+(@[A-Za-z0-9._-]+)?$'
RE_API='^https://[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+(/[A-Za-z0-9._~-]+)*/api/v1$'
RE_REPO='^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$'
RE_BRANCH='^[A-Za-z0-9][A-Za-z0-9._/-]{0,62}$'
RE_TOKEN_FILE='^/[A-Za-z0-9 ._/-]+$'

bad=0

usage() {
  {
    echo "usage: gt_phone_home_server.sh --ssh USER@HOST --api https://HOST/api/v1 --token-file /ABS/PATH [--repo OWNER/NAME] [--branch NAME]"
    echo "       gt_phone_home_server.sh --check (same arguments)"
    echo "       gt_phone_home_server.sh --phone --ssh USER@HOST --api https://HOST/api/v1 [--repo OWNER/NAME] [--branch NAME]"
    echo "       gt_phone_home_server.sh --clear"
  } >&2
  exit 2
}

die() { echo "gt_phone_home_server: $*" >&2; exit 1; }

item() { local name=$1; shift; if "$@" >/dev/null 2>&1; then echo "ok   $name"; else echo "FAIL $name"; bad=1; fi; }

valid_repo() { [[ $1 =~ $RE_REPO ]]; }
valid_branch() { [[ $1 =~ $RE_BRANCH ]] && [ "$1" != main ]; }

is_600() {
  python3 -I -c 'import os,stat,sys
s=os.lstat(sys.argv[1])
sys.exit(0 if stat.S_ISREG(s.st_mode) and stat.S_IMODE(s.st_mode)==0o600 else 1)' "$1"
}

# ---------------------------------------------------------------- server part

gitea_cli() {
  if [ -n "${GT_GITEA:-}" ]; then
    if command -v "$GT_GITEA" >/dev/null 2>&1; then
      "$GT_GITEA" "$@" </dev/null
    else
      local parts
      read -r -a parts <<<"$GT_GITEA"
      [ "${#parts[@]}" -gt 0 ] || return 127
      "${parts[@]}" "$@" </dev/null
    fi
  else
    sudo -u git /usr/local/bin/gitea --config /etc/gitea/app.ini "$@" </dev/null
  fi
}

call() {   # call ACCOUNT METHOD PATH [JSON] -> body, then the status on its own last line
  local args=(-sS --max-time 30 -w '\n%{http_code}' -X "$2" -H 'Content-Type: application/json')
  [ $# -lt 4 ] || args+=(--data "$4")
  printf 'header = "Authorization: token %s"\n' "$(cat "$DIR/$1.token")" | curl -K - "${args[@]}" "$API$3"
}
status() { call "$@" | tail -n1; }
has_user() { gitea_cli admin user list | awk -v u="$1" 'NR>1 && $2==u {f=1} END {exit !f}'; }

token_ok() { [ -s "$DIR/$1.token" ] && is_600 "$DIR/$1.token"; }

repo_says() {   # repo_says ACCOUNT push|private-push
  call "$1" GET "/repos/$REPO" | python3 -I -c 'import json,sys
raw=sys.stdin.read()
body,_,code=raw.rpartition("\n")
if code.strip()!="200": sys.exit(1)
d=json.loads(body)
ok=d.get("permissions",{}).get("push") is True
if sys.argv[1]=="private-push": ok=ok and d.get("private") is True
sys.exit(0 if ok else 1)' "$2"
}

sees_only_repo() {   # sees_only_repo ACCOUNT
  call "$1" GET "/repos/search?limit=50" | python3 -I -c 'import json,sys
raw=sys.stdin.read()
body,_,code=raw.rpartition("\n")
if code.strip()!="200": sys.exit(1)
d=json.loads(body)
rows=d.get("data") if isinstance(d,dict) else d
names=[r.get("full_name","") for r in rows]
sys.exit(0 if len(names)==1 and names[0].lower()==sys.argv[1].lower() else 1)' "$REPO"
}

reaches() {
  [ -s "$DIR/$1.token" ] || return 1
  sees_only_repo "$1" || return 1
  repo_says "$1" private-push
}

branch_exists() { [ "$(status "$OWNER" GET "/repos/$REPO/branches/$BRANCH_ENC")" = 200 ]; }

ensure_user() {   # ensure_user ACCOUNT yes|no   (yes = restricted)
  if has_user "$1"; then return 0; fi
  local args=(admin user create --username "$1" --email "$1@gt.invalid" --random-password --random-password-length 40 --must-change-password=false)
  if [ "$2" = yes ]; then args+=(--restricted); fi
  # The output holds a password: it goes nowhere.
  gitea_cli "${args[@]}" >/dev/null 2>&1 || die "could not create the account $1"
}

ensure_token() {   # ensure_token ACCOUNT SCOPES
  local f="$DIR/$1.token"
  if [ -s "$f" ]; then
    if ! is_600 "$f"; then chmod 600 "$f"; fi
    return 0
  fi
  mkdir -p "$DIR"
  chmod 700 "$DIR"
  rm -f "$f.new"
  if ! gitea_cli admin user generate-access-token --username "$1" --token-name "gt-bridge-$(date +%s)" --scopes "$2" --raw >"$f.new" 2>/dev/null; then
    rm -f "$f.new"
    die "could not make a token for $1"
  fi
  if [ ! -s "$f.new" ]; then
    rm -f "$f.new"
    die "the token for $1 came back empty"
  fi
  chmod 600 "$f.new"
  mv -f "$f.new" "$f"
}

server_install() {
  local u st
  umask 077

  # 1. accounts
  ensure_user "$OWNER" no
  for u in $LIMITED_ACCOUNTS; do ensure_user "$u" yes; done

  # 2. token files
  ensure_token "$OWNER" "write:repository,write:user"
  for u in $LIMITED_ACCOUNTS; do ensure_token "$u" "write:repository"; done

  # 3. the repository
  st=$(status "$OWNER" GET "/repos/$REPO") || die "the Gitea API did not answer"
  case "$st" in
    200) ;;
    404)
      st=$(status "$OWNER" POST "/user/repos" "$(printf '{"name":"%s","private":true,"auto_init":true,"default_branch":"main"}' "$NAME")") || die "the Gitea API did not answer"
      [ "$st" = 201 ] || die "could not create $REPO (HTTP $st)"
      ;;
    *) die "could not look up $REPO (HTTP $st)" ;;
  esac

  # 4. collaborators
  for u in $LIMITED_ACCOUNTS; do
    if repo_says "$u" push >/dev/null 2>&1; then continue; fi
    st=$(status "$OWNER" PUT "/repos/$REPO/collaborators/$u" '{"permission":"write"}') || die "the Gitea API did not answer"
    [ "$st" = 204 ] || die "could not add $u to $REPO (HTTP $st)"
  done

  # 5. the branch
  st=$(status "$OWNER" GET "/repos/$REPO/branches/$BRANCH_ENC") || die "the Gitea API did not answer"
  case "$st" in
    200) ;;
    404)
      st=$(status "$OWNER" POST "/repos/$REPO/branches" "$(printf '{"new_branch_name": "%s", "old_ref_name": "main"}' "$BRANCH")") || die "the Gitea API did not answer"
      [ "$st" = 201 ] || die "could not create the branch $BRANCH (HTTP $st)"
      ;;
    *) die "could not look up the branch $BRANCH (HTTP $st)" ;;
  esac
}

server_check() {
  local u
  for u in "$OWNER" $LIMITED_ACCOUNTS; do item "account $u" has_user "$u"; done
  for u in "$OWNER" $LIMITED_ACCOUNTS; do item "$u token file is mode 600" token_ok "$u"; done
  for u in $LIMITED_ACCOUNTS; do item "$u reaches $REPO and nothing else" reaches "$u"; done
  item "branch $BRANCH exists" branch_exists
}

server_main() {
  # This file arrives on stdin; nothing below may read from it.
  exec </dev/null
  [ $# -eq 3 ] || { echo "gt_phone_home_server: bad server arguments" >&2; exit 2; }
  local mode=$1
  REPO=$2
  BRANCH=$3
  case "$mode" in install|check) ;; *) echo "gt_phone_home_server: bad server mode" >&2; exit 2 ;; esac
  valid_repo "$REPO" || { echo "gt_phone_home_server: bad repository" >&2; exit 2; }
  valid_branch "$BRANCH" || { echo "gt_phone_home_server: bad branch" >&2; exit 2; }
  OWNER=${REPO%%/*}
  NAME=${REPO#*/}
  BRANCH_ENC=${BRANCH//\//%2F}
  DIR=${GT_TOKEN_DIR:-/etc/gitea/gt-tokens}
  API=${GT_API:-http://127.0.0.1:3000/api/v1}
  bad=0
  if [ "$mode" = install ]; then server_install; fi
  server_check
  exit "$bad"
}

# ------------------------------------------------------------------- Mac part

run_copy() {
  local cmd=${GT_COPY:-pbcopy}
  if command -v "$cmd" >/dev/null 2>&1; then
    "$cmd"
  else
    local parts
    read -r -a parts <<<"$cmd"
    [ "${#parts[@]}" -gt 0 ] || return 127
    "${parts[@]}"
  fi
}

remote() { ssh -o BatchMode=yes "$SSH" "$1" </dev/null; }

remote_mac_hash() { remote "python3 -I -c '$HASH_PY' < $REMOTE_DIR/gt-mac.token"; }
local_hash() { python3 -I -c "$HASH_PY" <"$1"; }

fetch_mac_token() {
  local theirs ours
  if [ -L "$TOKEN_FILE" ]; then
    echo "gt_phone_home_server: refusing a token file that is a symlink" >&2
    return 1
  fi
  theirs=$(remote_mac_hash) || return 1
  [ -n "$theirs" ] || return 1
  if [ -f "$TOKEN_FILE" ] && [ -s "$TOKEN_FILE" ]; then
    ours=$(local_hash "$TOKEN_FILE") || ours=""
    if [ "$ours" = "$theirs" ]; then
      if ! is_600 "$TOKEN_FILE"; then chmod 600 "$TOKEN_FILE"; fi
      return 0
    fi
  fi
  umask 077
  mkdir -p "$(dirname "$TOKEN_FILE")"
  rm -f "$TOKEN_FILE.new"
  if ! remote "cat $REMOTE_DIR/gt-mac.token" | cat >"$TOKEN_FILE.new"; then
    rm -f "$TOKEN_FILE.new"
    return 1
  fi
  if [ ! -s "$TOKEN_FILE.new" ]; then
    rm -f "$TOKEN_FILE.new"
    return 1
  fi
  chmod 600 "$TOKEN_FILE.new"
  mv -f "$TOKEN_FILE.new" "$TOKEN_FILE"
}

mac_token_ok() {
  local ours theirs
  [ ! -L "$TOKEN_FILE" ] || return 1
  [ -s "$TOKEN_FILE" ] || return 1
  is_600 "$TOKEN_FILE" || return 1
  ours=$(local_hash "$TOKEN_FILE") || return 1
  theirs=$(remote_mac_hash) || return 1
  [ -n "$ours" ] && [ "$ours" = "$theirs" ]
}

phone_main() {
  local good=1
  if remote "cat $REMOTE_DIR/gt-phone.token" | python3 -I -c 'import json,sys
tok=sys.stdin.read().strip()
if not tok or any(c.isspace() for c in tok): sys.exit(1)
sys.stdout.write(json.dumps({"api":sys.argv[1],"repo":sys.argv[2],"branch":sys.argv[3],"token":tok})+"\n")' "$API" "$REPO" "$BRANCH" | run_copy; then
    :
  else
    good=0
  fi
  if [ "$good" -ne 1 ]; then
    run_copy </dev/null || true
    echo "gt_phone_home_server: could not read the phone's token; the clipboard was emptied" >&2
    exit 1
  fi
  echo "The phone's settings are on the clipboard. Paste it on the phone in Settings, Home server, then run this script with --clear."
}

mac_main() {
  local mode=install modes=0 token_file_set=0 rc=0
  SSH=""
  API=""
  TOKEN_FILE=""
  REPO="gt-admin/phone"
  BRANCH="gt-phone"

  [ $# -gt 0 ] || usage
  while [ $# -gt 0 ]; do
    case "$1" in
      --check) mode=check; modes=$((modes + 1)); shift ;;
      --phone) mode=phone; modes=$((modes + 1)); shift ;;
      --clear) mode=clear; modes=$((modes + 1)); shift ;;
      --ssh) [ $# -ge 2 ] || usage; SSH=$2; shift 2 ;;
      --api) [ $# -ge 2 ] || usage; API=$2; shift 2 ;;
      --token-file) [ $# -ge 2 ] || usage; TOKEN_FILE=$2; token_file_set=1; shift 2 ;;
      --repo) [ $# -ge 2 ] || usage; REPO=$2; shift 2 ;;
      --branch) [ $# -ge 2 ] || usage; BRANCH=$2; shift 2 ;;
      *) usage ;;
    esac
  done
  [ "$modes" -le 1 ] || usage

  if [ "$mode" = clear ]; then
    run_copy </dev/null
    echo "The clipboard is empty."
    exit 0
  fi

  case "$SSH" in -*) usage ;; esac
  [[ $SSH =~ $RE_SSH ]] || usage
  [[ $API =~ $RE_API ]] || usage
  valid_repo "$REPO" || usage
  valid_branch "$BRANCH" || usage
  if [ "$mode" != phone ] || [ "$token_file_set" -eq 1 ]; then
    [[ $TOKEN_FILE =~ $RE_TOKEN_FILE ]] || usage
    case "/$TOKEN_FILE/" in */../*) usage ;; esac
    case "$TOKEN_FILE" in */) usage ;; esac
  fi

  if [ "$mode" = phone ]; then
    phone_main
    exit 0
  fi

  if [ "$mode" = install ] && [ -L "$TOKEN_FILE" ]; then
    die "refusing a token file that is a symlink: nothing was done"
  fi

  if ssh -o BatchMode=yes "$SSH" "bash -s -- --on-server $mode $REPO $BRANCH" <"$0"; then
    :
  else
    rc=1
  fi

  if [ "$mode" = install ] && [ "$rc" -eq 0 ]; then
    if ! fetch_mac_token; then rc=1; fi
  fi

  item "the Mac has its token, mode 600" mac_token_ok
  if [ "$bad" -ne 0 ]; then rc=1; fi
  exit "$rc"
}

main() {
  if [ "${1:-}" = --on-server ]; then
    shift
    server_main "$@"
  else
    mac_main "$@"
  fi
}

main "$@"
