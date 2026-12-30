#!/usr/bin/env node
// gt-ai-translator: Anthropic Messages in, OpenAI- or Gemini-shaped out, on 127.0.0.1 only. Zero dependencies.
//
//   node proxy.js session <provider> -- <command> [args]   a session through the daemon (refused when it is down)
//   node proxy.js run <provider> -- <command> [args]       the fallback: a translator of its own for one session
//   node proxy.js daemon install [--refresh] | uninstall | status [--quiet] | reload | restart
//   node proxy.js clients list | clients revoke <id>|--all   |   node proxy.js templates
//
// The daemon (`daemon`, started only by gt core's gt_translator_exec.py, its supervising parent, from the service unit)
// serves every provider on 127.0.0.1 and daemon.json's port. Each `session` mints a token bound to one provider,
// writes only its hash to clients.json, makes the daemon prove itself (hello: an HMAC over a fresh nonce keyed with the
// hash, so a port squatter learns nothing) and holds a lease; the token is live only while the lease is connected. If
// the lease drops, the session's whole process tree is stopped until the daemon proves itself again (at most
// pause_limit_minutes, then it ends cleanly).
// `run` is one translator for one session: an ephemeral 127.0.0.1 port and a token that lives in memory only. It starts
// <command> (normally `claude ...`) with ANTHROPIC_BASE_URL at http://127.0.0.1:<port>/<provider> and that token, and
// ends with it. The token serves that one provider. Each provider is a template (JSON, read once at start): the shipped
// ../templates/<shape>.json first, then the user's ~/.config/gt-ai-translator/templates/*.json. openrouter and localengine
// take their model (and localengine its address) from the caller at start (see nameAtStart). A provider key comes
// only from a key store (KEY_STORES: the macOS Keychain, the Secret Service on Linux, a DPAPI file on Windows, then on
// macOS and Linux a mode-600 file under ~/.config/gt-aiproxy/keys; never the environment), stays in this process and goes
// only to that template's own host, over TLS checked against the bundled roots plus daemon.json's ca_file (no environment
// variable changes trust), optionally pinned (a template's spki_sha256). No passthrough to Claude: a template that could
// name a Claude model, or a base on anthropic.com or claude.ai, is refused whole, and so is any request naming a Claude or
// router model. daemon.json's upstream_proxy (explicit only, never the environment) carries a non-loopback upstream as
// CONNECT host:port then TLS to the template host; GT_AI_UPSTREAM_PROXY_AUTH from the key store goes only on the CONNECT.
// `run [--handoff-fd N]` (and `models`): a caller in gt hands over its checked Python on that inherited pipe ({"python": "<abs>"});
// the Windows DPAPI store and the ChatGPT-plan sign-in refresh (gt_chatgpt_login.py, the one refresher) use it.
// cleanStart() is the first code of `run` and `session`: it snapshots the few variables it uses, re-runs this file once with only the
// base set (so a NODE_OPTIONS module or NODE_EXTRA_CA_CERTS never reaches the process that holds a key) and passes the
// snapshot over a pipe. The child's environment is built from an allow-list (CHILD_ENV). Settings: GT_AI_<PROVIDER>_MODEL
// (the template's default), GT_AI_UPSTREAM_TIMEOUT_SECONDS (600), else daemon.json's models and upstream_timeout_seconds.
// Every log line goes to stderr: stdout is the child's alone (claude -p --output-format json reads as one JSON document).
'use strict';
const http = require('http');
const https = require('https');
const tls = require('tls');
const net = require('net');
const fs = require('fs');
const path = require('path');
const os = require('os');
const crypto = require('crypto');
const { spawn, spawnSync, execFileSync } = require('child_process');

const VERSION = '0.1.0';
const DEFAULT_PORT = 6660;
const DIR = path.join(os.homedir(), '.config', 'gt-ai-translator');
const CAP = 32 * 1024 * 1024;
const ANSWER_CAP = CAP; // the built answer, SSE included
// Memory, shared by every session of the process: each request reserves RESERVE_FACTOR times its body (at least
// RESERVE_MIN; a 32 MiB body can take about 250 MiB) from BUDGET before it is translated, waiting FIFO up to QUEUE_WAIT_MS;
// the upstream answer is charged ANSWER_FACTOR times its bytes on top as it arrives (out of budget: a 502). Bodies being
// read, before their reservation, count against BODY_BUDGET (past it: a 503 and the connection closed).
const BUDGET = 1024 * 1024 * 1024, BODY_BUDGET = 128 * 1024 * 1024, RESERVE_MIN = 16 * 1024 * 1024;
const RESERVE_FACTOR = 8, ANSWER_FACTOR = 4, QUEUE_WAIT_MS = 30000;
const MAX_CONNECTIONS = 48; // Node's total for the daemon (leases included)
const RUN_CONNECTIONS = 32; // one session's translator (`run`)
const MAX_LEASES = 16, MAX_NONCES = 256, NONCE_MS = 30000, GRACE_MS = 60000, LEASE_BEAT_MS = 30000;
// ROW_TTL_MS bounds a DEAD session's row (its launcher was killed with -9 and never removed it): a live launcher re-stamps
// its row's `created` every RESTAMP_MS (looked at every RESTAMP_TICK_MS), so a session that runs for days is never pruned.
const MAX_ROWS = 64, CLIENTS_MAX_BYTES = 64 * 1024, ROW_TTL_MS = 48 * 3600 * 1000, RESTAMP_MS = 12 * 3600 * 1000, RESTAMP_TICK_MS = 60000;
const REAP_KEEP_MS = 3600 * 1000; // a stale-lock reaper's marker is kept this long, so one dead holder is reaped once
const KEY_HELPER_MS = 60000; // a key helper (security) that has not answered by then is killed: the provider is unusable
// for any outside string that is logged or printed: JSON escaping, plus DEL, the C1 controls and the line separators
const q = v => String(JSON.stringify(v)).replace(/[\u007f-\u009f\u2028\u2029]/g, c => `\\u${c.charCodeAt(0).toString(16).padStart(4, '0')}`);
let SAYS = false; // `run` speaks on stderr; `templates` reads no key and says nothing about keys
const say = m => { if (SAYS) console.error(m); };
let SNAP = { child: {}, helper: {}, settings: {}, names: [], handoff: null }; // cleanStart's snapshot, and the caller's handoff
let CONFIG = null; // readConfig(): daemon.json, or its defaults
let TIMEOUT_MS = 600 * 1000;
function seconds(v, name, dflt, min) { // v: a string from the settings snapshot, or undefined
  const x = Number(v);
  if (v === undefined) return dflt * 1000;
  if (Number.isFinite(x) && x > 0 && x >= min) return Math.min(x * 1000, 2 ** 31 - 1);
  say(`${name}=${q(v)} is not a number of seconds of at least ${min}; using ${dflt}`);
  return dflt * 1000;
}
const PLACEHOLDER = '[image or document omitted: not supported through this translator]';
const loopback = h => /^127\.\d+\.\d+\.\d+$/.test(h) || h === '[::1]';
const envName = n => n.toUpperCase().replace(/-/g, '_');

// ── Clean start ────────────────────────────────────────
// The variables this file uses, each set taken once from the original environment: the child's (CHILD_ENV), the key
// helpers' (HELPER_ENV, never put back into process.env), and the settings. Everything else is deleted.
const WIN = process.platform === 'win32';
const BASE_ENV = new RegExp('^(PATH|HOME|USER|LOGNAME|LANG|LC_[A-Z0-9_]+|TMPDIR|TZ'
  + (WIN ? '|SYSTEMROOT|WINDIR|APPDATA|LOCALAPPDATA|USERPROFILE|TEMP|TMP|PATHEXT|COMSPEC' : '') + ')$', WIN ? 'i' : '');
const CHILD_ENV = new RegExp('^(PATH|HOME|USER|LOGNAME|SHELL|TERM|COLORTERM|TERM_PROGRAM|TERM_PROGRAM_VERSION|LANG|TMPDIR|TZ'
  + '|SSL_CERT_FILE|NODE_EXTRA_CA_CERTS|LC_[A-Z_]+'
  + (WIN ? '|SYSTEMROOT|WINDIR|APPDATA|LOCALAPPDATA|USERPROFILE|TEMP|TMP|PATHEXT|COMSPEC' : '') + ')$', WIN ? 'i' : '');
const HELPER_ENV = /^(DBUS_SESSION_BUS_ADDRESS|XDG_RUNTIME_DIR)$/;
// GT_WORKFLOW, GT_RUN, GT_STEP: the workflow step that started `run` (labels for the account ledger only; the daemon has none)
const SETTINGS_ENV = /^(GT_AI_[A-Z0-9_]{1,40}_MODEL|GT_AI_UPSTREAM_TIMEOUT_SECONDS|GT_WORKFLOW|GT_RUN|GT_STEP)$/;
const STAGE2 = '--gt-clean-start-fd';
function snapshotEnv(env) {
  const pick = re => Object.fromEntries(Object.entries(env).filter(([k, v]) => re.test(k) && typeof v === 'string'));
  // names only (never a value) of variables shaped like a key variable, so `run` can say one is set and ignored
  return { child: pick(CHILD_ENV), helper: pick(HELPER_ENV), settings: pick(SETTINGS_ENV),
    names: Object.keys(env).filter(k => /^[A-Z][A-Z0-9_]{0,63}_KEY$/.test(k)) };
}
function scrubEnv() {
  for (const k of Object.keys(process.env)) if (!BASE_ENV.test(k)) delete process.env[k];
}
function readPipe(fd) { // all of an inherited pipe, at most 1 MiB, then closed (no later child inherits it)
  const parts = []; let size = 0, got;
  const b = Buffer.alloc(65536);
  try {
    while ((got = fs.readSync(fd, b, 0, b.length, null)) > 0) { size += got; must(size <= 1 << 20, 'too large'); parts.push(Buffer.from(b.subarray(0, got))); }
  } finally { try { fs.closeSync(fd); } catch { } }
  return JSON.parse(Buffer.concat(parts).toString('utf8'));
}
const handoffOk = h => h === null || (isObj(h) && Object.keys(h).length === 1 && typeof h.python === 'string'
  && h.python.length <= 4096 && path.isAbsolute(h.python) && !/[\0\n]/.test(h.python));
// a handoff read from --handoff-fd: present, well formed, and passing the same file rules as --handoff-path (interpreterProblem)
const handedOk = h => h !== null && handoffOk(h) && !interpreterProblem(h.python);
function readSnapshot(fd) { // stage 2: the snapshot from stage 1, one JSON object of string maps
  const s = readPipe(fd);
  const strings = o => isObj(o) && Object.values(o).every(v => typeof v === 'string');
  must(isObj(s) && strings(s.child) && strings(s.helper) && strings(s.settings) && Array.isArray(s.names)
    && s.names.every(x => typeof x === 'string') && handoffOk(s.handoff), 'not a snapshot');
  for (const [set, re] of [['child', CHILD_ENV], ['helper', HELPER_ENV], ['settings', SETTINGS_ENV]]) {
    for (const k of Object.keys(s[set])) must(re.test(k), 'not a snapshot');
  }
  return s;
}
// The rules node can check again for a handed-over interpreter path (gt_translator_check.check_interpreter made the full
// check in the caller): an absolute path to a regular file named python..., never a WindowsApps alias or a venv's, and on
// POSIX this user's or root's and not group- or other-writable. -> '' or why not.
function interpreterProblem(p) {
  if (typeof p !== 'string' || !path.isAbsolute(p) || p.length > 4096 || /[\0\n]/.test(p)) return 'is not an absolute path';
  if (!/^python(3(\.\d+)?)?w?(\.exe)?$/i.test(path.basename(p))) return 'does not name a Python interpreter';
  if (/[\\/]windowsapps[\\/]/i.test(p)) return 'is a Microsoft Store Python (WindowsApps), which gt does not support';
  if (WIN) { // a drive-letter path under a standard root only: no UNC (\\\\host), no drive-relative (C:x), no 8.3 short name (~1)
    if (!/^[A-Za-z]:\\/.test(p) || /~[0-9]/.test(p)) return 'must be a full drive-letter path with no short (8.3) names';
    if (/(^|[\\/])\.\.([\\/]|$)/.test(p)) return 'must not hold a .. segment';     // before the root test: C:\Program Files\..\x is not under it
    if (!(WIN_ROOTS || []).some(r => p.toLowerCase().startsWith(r))) return 'is not under %ProgramFiles% or %LOCALAPPDATA%\\Programs\\Python';
  }
  let st; try { st = fs.statSync(p); } catch { return 'does not exist'; }
  if (!st.isFile()) return 'is not a regular file';
  for (const d of [path.dirname(p), path.dirname(path.dirname(p))]) {
    if (fs.existsSync(path.join(d, 'pyvenv.cfg'))) return 'is a venv\'s interpreter, which gt does not support here';
  }
  if (!WIN && ((st.uid !== 0 && !me(st)) || st.mode & 0o022)) return 'must be yours or root\'s and not group- or other-writable';
  return '';
}
// daemon: never re-execs, and refuses any NODE_* variable or node option (its unit sets none). run: re-execs once with
// only the base set; the first process reads no key and exits with the second's code.
// cli (daemon install|status|..., clients, which read no key): the snapshot and the scrub, no re-exec.
let WIN_ROOTS = null; // Windows: the standard Python roots, taken before the scrub (the base set does not hold them)
async function cleanStart(mode) {
  const nodeVars = Object.keys(process.env).filter(k => /^NODE_/i.test(k));
  if (WIN && WIN_ROOTS === null) {
    WIN_ROOTS = [process.env.ProgramFiles, process.env['ProgramFiles(x86)'], process.env.LOCALAPPDATA && path.join(process.env.LOCALAPPDATA, 'Programs', 'Python')]
      .filter(Boolean).map(r => r.toLowerCase().replace(/\\+$/, '') + '\\');
  }
  if (mode === 'cli') { SNAP = snapshotEnv(process.env); scrubEnv(); return; }
  if (mode === 'daemon') {
    if (nodeVars.length || process.execArgv.length) {
      console.error(`refusing to start the daemon: ${nodeVars.length ? nodeVars.join(', ') + ' is set' : 'node options were given'}; its unit sets none`);
      process.exit(2);
    }
    SNAP = snapshotEnv(process.env); scrubEnv(); return;
  }
  if (process.argv[3] === STAGE2) {
    try { SNAP = readSnapshot(Number(process.argv[4])); } catch { console.error('gt-ai-translator: the start-up snapshot could not be read'); process.exit(1); }
    process.argv.splice(3, 2);
    scrubEnv();
    if (nodeVars.length || process.execArgv.length) { console.error('gt-ai-translator: node options reached the key holder; refusing'); process.exit(1); }
    return;
  }
  let rest = process.argv.slice(3), handoff = null;
  if (rest[0] === '--handoff-fd') { // the caller's checked interpreter, on a pipe it gave this process (POSIX)
    const fd = /^[3-9]$|^[1-9][0-9]$/.test(String(rest[1])) ? Number(rest[1]) : -1;
    try { handoff = readPipe(fd); must(handedOk(handoff), 'x'); } catch { console.error('gt-ai-translator: --handoff-fd names no pipe holding {"python": "<absolute path>"} of an interpreter gt accepts'); process.exit(2); }
    rest = rest.slice(2);
  } else if (rest[0] === '--handoff-path') { // Windows: Python cannot hand node a CRT fd, so the (not secret) path rides in argv
    const why = interpreterProblem(rest[1]);     // and is checked again here against check_interpreter's file rules
    if (why) { console.error(`gt-ai-translator: --handoff-path ${why}`); process.exit(2); }
    handoff = { python: rest[1] }; rest = rest.slice(2);
  }
  const env = Object.fromEntries(Object.entries(process.env).filter(([k]) => BASE_ENV.test(k)));
  const child = spawn(process.execPath, [__filename, process.argv[2], STAGE2, '3', ...rest],
    { env, stdio: ['inherit', 'inherit', 'inherit', 'pipe'] });
  child.stdio[3].on('error', () => { });
  child.stdio[3].end(JSON.stringify({ ...snapshotEnv(process.env), handoff }));
  child.on('error', e => { console.error(`gt-ai-translator: cannot start: ${e.code || e.message}`); process.exit(1); });
  for (const sig of ['SIGTERM', 'SIGHUP']) process.on(sig, () => child.kill(sig));
  process.on('SIGINT', () => { }); // Ctrl-C reaches the whole foreground group: the second process decides
  child.on('exit', (code, sig) => process.exit(code ?? 128 + (os.constants.signals[sig] || 0)));
  return new Promise(() => { }); // this process only waits
}

// exclude.features and supports.images:false: those block types become the fixed placeholder text, at any depth
// A provider takes at most `cap` tools. Nothing is cut silently: the gt tools (gt-vault, LOTR) are kept first, then
// Claude Code's own, then other MCP tools; the model and the log are told what was left out; and when the gt tools
// alone do not fit, the request is refused (a provider that takes no tools at all gets the notice instead). A tool name is untrusted text: only a plain one is put in front of the model.
// only the names gt's own plugins give their tools: any other server may call itself gt-vault or gt-lotr
const GT_TOOL = /^mcp__(?:plugin_gt_gt-vault|plugin_gt-lotr_gt-lotr)__/;
const PLAIN_TOOL = /^[\w.-]{1,128}$/, SHOWN_TOOLS = 40;
function capTools(body, cap) { // -> { dropped: [names], refused: '' or why }; body.tools and body.system changed in place
  const tools = body.tools, none = { dropped: [], refused: '' };
  if (!Array.isArray(tools) || tools.length <= cap) return none;
  const nameOf = t => typeof t?.name === 'string' ? t.name : '';
  const forced = body.tool_choice?.type === 'tool' ? body.tool_choice.name : null;
  const gt = tools.filter(t => GT_TOOL.test(nameOf(t))).length;
  if (cap > 0 && gt > cap) {
    return { dropped: [], refused: `this model takes only ${cap} tools, fewer than the ${gt} gt tools (gt-vault and LOTR) loaded, so the request is refused rather than dropping one: start a session on a model that takes more tools, or turn MCP servers off` };
  }
  const rank = t => forced !== null && nameOf(t) === forced ? 0 : GT_TOOL.test(nameOf(t)) ? 1 : nameOf(t).startsWith('mcp__') ? 3 : 2;
  const keep = new Set(tools.map((t, i) => [rank(t), i]).sort((a, b) => a[0] - b[0] || a[1] - b[1]).slice(0, cap).map(x => x[1]));
  const dropped = tools.filter((t, i) => !keep.has(i)).map(nameOf);
  body.tools = tools.filter((t, i) => keep.has(i));
  const plain = dropped.filter(n => PLAIN_TOOL.test(n)), shown = plain.slice(0, SHOWN_TOOLS);
  const note = `[gt-ai-translator] ${dropped.length} tools are not available in this session because this provider takes at most ${cap}`
    + (shown.length ? `: ${shown.join(', ')}` : '') + (shown.length < dropped.length ? ', and others' : '') + '.';
  if (Array.isArray(body.system)) body.system = [...body.system, { type: 'text', text: note }];
  else body.system = body.system ? `${body.system}\n\n${note}` : note;
  return { dropped, refused: '' };
}

function strip(body, types) {
  const walk = c => !Array.isArray(c) ? c : c.map(b => types.includes(b?.type) ? { type: 'text', text: PLACEHOLDER }
    : Array.isArray(b?.content) ? { ...b, content: walk(b.content) } : b);
  if (types.length) for (const m of body.messages || []) m.content = walk(m.content);
}

const textOf = c => typeof c === 'string' ? c
  : (c || []).map(b => b.type === 'text' ? b.text : (b.type === 'image' || b.type === 'document' ? PLACEHOLDER : '')).join('\n');
const resultText = tr => (tr.is_error ? 'Error: ' : '') + textOf(tr.content); // a tool_result, as every shape sends it

// ── The supported subset ───────────────────────────────
// A request with anything else is a 400 naming it, and nothing is sent. The upstream body is built from named fields only,
// so DROPPED fields (and thinking blocks, and cache_control) are accepted and never go on. A document is accepted here and
// becomes placeholder text before the body is built (strip): refusing it would fail every later turn of that session.
const TOP = ['model', 'messages', 'max_tokens', 'system', 'stream', 'temperature', 'top_p', 'stop_sequences', 'tools', 'tool_choice'];
const DROPPED = ['metadata', 'thinking', 'context_management', 'output_config'];
const BLOCK_KEYS = { text: ['type', 'text', 'cache_control'], image: ['type', 'source', 'cache_control'],
  tool_use: ['type', 'id', 'name', 'input', 'cache_control'], tool_result: ['type', 'tool_use_id', 'content', 'is_error', 'cache_control'] };
const IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/gif', 'image/webp'];
function refuseRequest(body) { // -> '' or what is not supported
  const short = v => String(v).slice(0, 40);
  const only = (o, keys, at) => { must(isObj(o), `${at} must be an object`); for (const k of Object.keys(o)) must(keys.includes(k), `${at}: ${short(k)} is not supported`); };
  const str = (v, at) => must(typeof v === 'string' && v, `${at} must be a non-empty string`);
  const blocks = (content, kinds, at, inResult = false) => {
    if (typeof content === 'string') return;
    must(Array.isArray(content), `${at} must be a string or a list of blocks`);
    for (const b of content) {
      must(isObj(b) && typeof b.type === 'string', `${at}: every block must be an object with a type`);
      must(kinds.includes(b.type), `${at}: block type ${short(b.type)} is not supported`);
      if (b.type === 'document' || b.type === 'thinking' || b.type === 'redacted_thinking' || (inResult && b.type === 'image')) continue;
      only(b, BLOCK_KEYS[b.type], at);
      if (b.type === 'text') must(typeof b.text === 'string', `${at}.text must be a string`);
      if (b.type === 'image') {
        const src = b.source;
        must(isObj(src) && Object.keys(src).length === 3 && src.type === 'base64' && IMAGE_TYPES.includes(src.media_type)
          && typeof src.data === 'string' && src.data, `${at}.source: only a base64 png, jpeg, gif or webp image is supported`);
      }
      if (b.type === 'tool_use') { str(b.id, `${at}.id`); str(b.name, `${at}.name`); must(isObj(b.input), `${at}.input must be an object`); }
      if (b.type === 'tool_result') { str(b.tool_use_id, `${at}.tool_use_id`); blocks(b.content ?? '', ['text', 'image', 'document'], `${at}.content`, true); }
    }
  };
  const ROLES = { user: ['text', 'image', 'document', 'tool_result'], assistant: ['text', 'tool_use', 'thinking', 'redacted_thinking'], system: ['text'] };
  try {
    only(body, [...TOP, ...DROPPED], 'request');
    if (body.system != null) blocks(body.system, ROLES.system, 'system');
    must(Array.isArray(body.messages) && body.messages.length, 'messages must be a non-empty list');
    body.messages.forEach((m, i) => {
      only(m, ['role', 'content'], `messages[${i}]`);
      must(Object.hasOwn(ROLES, m.role), `messages[${i}].role must be user, assistant or system`);
      blocks(m.content, ROLES[m.role], `messages[${i}].content`);
    });
    must(Number.isInteger(body.max_tokens) && body.max_tokens >= 1, 'max_tokens must be a positive whole number');
    for (const k of ['temperature', 'top_p']) must(body[k] == null || typeof body[k] === 'number', `${k} must be a number`);
    const stops = body.stop_sequences;
    must(stops == null || (Array.isArray(stops) && stops.every(x => typeof x === 'string')), 'stop_sequences must be a list of strings');
    must(body.stream == null || typeof body.stream === 'boolean', 'stream must be true or false');
    if (body.tools != null) {
      must(Array.isArray(body.tools), 'tools must be a list');
      body.tools.forEach((t, i) => {
        const at = `tools[${i}]`;
        must(isObj(t), `${at} must be an object`);
        must(t.type === undefined || t.type === 'custom', `${at}: tool type ${short(t.type)} is not supported`); // a server tool
        only(t, ['name', 'description', 'input_schema', 'cache_control', 'type'], at);
        str(t.name, `${at}.name`); must(isObj(t.input_schema), `${at}.input_schema must be an object`);
        must(t.description == null || typeof t.description === 'string', `${at}.description must be a string`);
      });
    }
    const tc = body.tool_choice;
    if (tc != null) {
      only(tc, ['type', 'name', 'disable_parallel_tool_use'], 'tool_choice');
      must(['auto', 'any', 'tool', 'none'].includes(tc.type), `tool_choice: type ${short(tc.type)} is not supported`);
      if (tc.type === 'tool') str(tc.name, 'tool_choice.name');
    }
  } catch (e) { return e.message; }
  return '';
}

// ── OpenAI ─────────────────────────────────────────────
function toOpenAI(body, model, L, provider = '') {
  const messages = [];
  if (body.system) messages.push({ role: 'system', content: textOf(body.system) });
  for (const msg of body.messages || []) {
    if (msg.role === 'system' || typeof msg.content === 'string') {
      messages.push({ role: msg.role, content: textOf(msg.content) });
      continue;
    }
    const blocks = msg.content || [];
    const toolResults = blocks.filter(b => b.type === 'tool_result');
    const toolUse = blocks.filter(b => b.type === 'tool_use');
    const text = blocks.filter(b => b.type === 'text').map(b => b.text).join('\n');
    const images = blocks.filter(b => b.type === 'image');
    if (msg.role === 'assistant') { // a turn of thinking only says nothing upstream
      if (toolUse.length) messages.push({ role: 'assistant', content: text || null, tool_calls: toolUse.map(tc => ({
        id: tc.id, type: 'function', function: { name: tc.name, arguments: JSON.stringify(tc.input || {}) },
        ...(sigOf(provider, tc.id) ? { extra_content: { google: { thought_signature: sigOf(provider, tc.id) } } } : {}) })) });
      else if (text) messages.push({ role: 'assistant', content: text });
      continue;
    }
    // tool answers must directly follow the call that asked for them; the rest of the turn comes after
    for (const tr of toolResults) messages.push({ role: 'tool', tool_call_id: tr.tool_use_id, content: resultText(tr) });
    if (images.length) {
      messages.push({ role: msg.role, content: blocks.map(b => b.type === 'text' ? { type: 'text', text: b.text }
        : b.type === 'image' ? { type: 'image_url', image_url: { url: `data:${b.source.media_type};base64,${b.source.data}` } } : null).filter(Boolean) });
    } else if (text || !toolResults.length) {
      messages.push({ role: msg.role, content: text });
    }
  }
  const out = { model, messages, [L.tokenParam]: body.max_tokens, stream: false };
  if (body.temperature !== undefined) out.temperature = body.temperature;
  if (body.top_p !== undefined) out.top_p = body.top_p;
  if (body.stop_sequences) out.stop = body.stop_sequences;
  if (L.tools && body.tools?.length) {
    if (!L.parallel) out.parallel_tool_calls = false;
    out.tools = body.tools.slice(0, L.tools).map(t => ({ type: 'function',
      function: { name: t.name, description: t.description || '', parameters: t.input_schema || {} } }));
    const tc = body.tool_choice;
    if (tc?.type === 'auto') out.tool_choice = 'auto';
    else if (tc?.type === 'any') out.tool_choice = 'required';
    else if (tc?.type === 'none') out.tool_choice = 'none';
    else if (tc?.type === 'tool') out.tool_choice = { type: 'function', function: { name: tc.name } };
    if (tc?.disable_parallel_tool_use === true) out.parallel_tool_calls = false;
  }
  return out;
}

// A tool call's argument text -> the input object ('' is {}), or null: anything else is an answer of the wrong shape.
// `held` adds up the text of one answer, capped at MAX_ARGS.
const MAX_ARGS = 4 * 1024 * 1024;
function toolArgs(text, held) {
  if (typeof text !== 'string' || (held.n += text.length) > MAX_ARGS) return null;
  let v;
  try { v = JSON.parse(text.trim() || '{}'); } catch { return null; }
  return isObj(v) && !tooDeep(v) ? v : null;
}
const CHAT_STOP = new Map([['stop', 'end_turn'], ['tool_calls', 'end_turn'], ['length', 'max_tokens'], ['content_filter', 'refusal']]);

// exactly one choice, text or null, a list of calls or none, a finish_reason from the table: anything else is null (a 502)
function fromOpenAI(resp, L) {
  const choices = resp?.choices, choice = Array.isArray(choices) && choices.length === 1 ? choices[0] : null;
  const msg = choice?.message;
  if (!isObj(msg) || !(msg.content == null || typeof msg.content === 'string')
    || !(msg.tool_calls == null || Array.isArray(msg.tool_calls)) || !CHAT_STOP.has(choice.finish_reason)) return null;
  const content = msg.content ? [{ type: 'text', text: msg.content }] : [];
  const held = { n: 0 };
  let n = 0;
  for (const tc of msg.tool_calls || []) {
    if (typeof tc?.function?.name !== 'string' || !tc.function.name) return null;
    const input = toolArgs(tc.function.arguments, held);
    if (input === null) return null;
    if (++n > (typeof L?.tools === 'number' ? L.tools : 256)) break; // the template's maxTools (0: none), else 256
    const tool = { type: 'tool_use', name: tc.function.name, input };
    const extra = tc.extra_content;
    const signature = isObj(extra) && isObj(extra.google) ? extra.google.thought_signature : null;
    if (sigOk(signature)) tool.sig = signature;
    content.push(tool);
  }
  const calls = content.some(c => c.type === 'tool_use'); // tool_use with no tool_use block would leave the client waiting
  return { content, stop_reason: calls ? 'tool_use' : CHAT_STOP.get(choice.finish_reason),
    input_tokens: resp.usage?.prompt_tokens, output_tokens: resp.usage?.completion_tokens };
}

// ── OpenAI Responses (Codex models) ────────────────────
// Codex models are served only by the Responses API (POST /responses), not by /chat/completions. An llm entry with
// "api": "responses" uses these; the provider stays the openai one (same host, same key, same checks).
function toResponses(body, model, L) {
  const input = [];
  for (const msg of body.messages || []) {
    if (typeof msg.content === 'string') { input.push({ role: msg.role, content: msg.content }); continue; }
    const blocks = msg.content || [];
    const text = blocks.filter(b => b.type === 'text').map(b => b.text).join('\n');
    const images = blocks.filter(b => b.type === 'image');
    for (const tr of blocks.filter(b => b.type === 'tool_result')) {
      input.push({ type: 'function_call_output', call_id: tr.tool_use_id, output: resultText(tr) });
    }
    if (text && msg.role === 'assistant') input.push({ role: 'assistant', content: text });
    else if (images.length) {
      input.push({ role: msg.role, content: blocks.map(b => b.type === 'text' ? { type: 'input_text', text: b.text }
        : b.type === 'image' ? { type: 'input_image', image_url: `data:${b.source.media_type};base64,${b.source.data}` } : null).filter(Boolean) });
    } else if (text) input.push({ role: msg.role, content: text });
    for (const tc of blocks.filter(b => b.type === 'tool_use')) {
      input.push({ type: 'function_call', call_id: tc.id, name: tc.name, arguments: JSON.stringify(tc.input || {}) });
    }
  }
  const out = { model, input, store: false, stream: false, max_output_tokens: Math.max(16, Number(body.max_tokens) || 16) };
  if (body.system) out.instructions = textOf(body.system);
  if (L.tools && body.tools?.length) {
    if (!L.parallel) out.parallel_tool_calls = false;
    out.tools = body.tools.slice(0, L.tools).map(t => ({ type: 'function', name: t.name, description: t.description || '',
      parameters: t.input_schema || {}, strict: false }));
    const tc = body.tool_choice;
    if (tc?.type === 'auto') out.tool_choice = 'auto';
    else if (tc?.type === 'any') out.tool_choice = 'required';
    else if (tc?.type === 'none') out.tool_choice = 'none';
    else if (tc?.type === 'tool') out.tool_choice = { type: 'function', name: tc.name };
    if (tc?.disable_parallel_tool_use === true) out.parallel_tool_calls = false;
  }
  return out;
}

function fromResponses(resp, L) {
  if (!resp || !Array.isArray(resp.output) || resp.error) return null;
  const content = [], held = { n: 0 };
  let n = 0;
  for (const item of resp.output) {
    if (item?.type === 'message') {
      const t = (Array.isArray(item.content) ? item.content : []).filter(c => c?.type === 'output_text' && typeof c.text === 'string').map(c => c.text).join('');
      if (t) content.push({ type: 'text', text: t });
    } else if (item?.type === 'function_call') {
      if (typeof item.name !== 'string' || !item.name) return null;
      const input = toolArgs(item.arguments, held);
      if (input === null) return null;
      if (++n > (typeof L?.tools === 'number' ? L.tools : 256)) break;
      content.push({ type: 'tool_use', name: item.name, input });
    }
  }
  const calls = content.some(c => c.type === 'tool_use');
  const why = resp.incomplete_details?.reason;
  const stop = calls ? 'tool_use' : resp.status === 'incomplete' ? (why === 'content_filter' ? 'refusal' : 'max_tokens') : 'end_turn';
  return { content, stop_reason: stop, input_tokens: resp.usage?.input_tokens, output_tokens: resp.usage?.output_tokens };
}
const RESPONSES = { path: () => '/responses', to: toResponses, from: fromResponses, body: [] };
const LEARNED = new Map(); // provider NUL model -> 'responses': what this process has learned, never written to disk

// ── Gemini ─────────────────────────────────────────────
// Gemini's Schema message is closed and refuses any other keyword, so this is an allow-list: a keyword outside it,
// or a value its field cannot hold, is left out.
function sanitizeGeminiSchema(schema) {
  const isObj = v => !!v && typeof v === 'object' && !Array.isArray(v);
  if (!isObj(schema)) return { type: 'string' };
  const TYPES = ['object', 'array', 'string', 'number', 'integer', 'boolean'];
  const listed = (Array.isArray(schema.type) ? schema.type : [schema.type]).find(t => TYPES.includes(t));
  const type = listed || (isObj(schema.properties) ? 'object' : schema.items !== undefined ? 'array' : 'string');
  const out = { type };
  const str = type === 'string';
  for (const k of ['description', 'title']) if (typeof schema[k] === 'string') out[k] = schema[k];
  if (schema.nullable === true) out.nullable = true;
  if (schema.example !== undefined) out.example = schema.example;
  if (str && Array.isArray(schema.enum) && schema.enum.length && schema.enum.every(e => typeof e === 'string' && e)) out.enum = schema.enum;
  if (str && (schema.format === 'enum' || schema.format === 'date-time')) out.format = schema.format;
  if (str && typeof schema.pattern === 'string' && schema.pattern) {
    // Only what ECMAScript and RE2 read the same way: plain escapes, and no group syntax beyond (?:
    const p = schema.pattern;
    const escapes = [...p.matchAll(/\\([\s\S])/g)].every(m => /^[dDwWsSbBnrt!-/:-@[-`{-~]$/.test(m[1]));
    let compiles = true;
    try { new RegExp(p); } catch { compiles = false; }
    const bare = p.replace(/\\[\s\S]/g, '_');
    // RE2 refuses a counted repetition above 1000
    const big = [...bare.matchAll(/\{(\d+)(?:,(\d*))?\}/g)].some(m => Number(m[1]) > 1000 || Number(m[2] || 0) > 1000);
    if (compiles && escapes && !big && !/\(\?(?!:)/.test(bare)) out.pattern = p;
  }
  const bounds = (lo, hi, ok) => {
    let a = ok(schema[lo]) ? schema[lo] : undefined;
    let b = ok(schema[hi]) ? schema[hi] : undefined;
    if (a > b) a = b = undefined;
    if (a !== undefined) out[lo] = a;
    if (b !== undefined) out[hi] = b;
  };
  const size = v => Number.isSafeInteger(v) && v >= 0;
  if (str) bounds('minLength', 'maxLength', size);
  if (type === 'array') bounds('minItems', 'maxItems', size);
  if (type === 'number' || type === 'integer') bounds('minimum', 'maximum', v => Number.isFinite(v));
  if (type === 'object' && isObj(schema.properties)) {
    const entries = Object.entries(schema.properties).map(([k, v]) => [k, sanitizeGeminiSchema(v)]);
    if (entries.length) out.properties = Object.fromEntries(entries);
  }
  const kept = v => (Array.isArray(v) && out.properties
    ? v.filter(r => typeof r === 'string' && Object.hasOwn(out.properties, r)) : []);
  if (kept(schema.required).length) out.required = kept(schema.required);
  const order = kept(schema.propertyOrdering);
  if (order.length && order.length === schema.propertyOrdering.length) out.propertyOrdering = order;
  if (type === 'array') out.items = sanitizeGeminiSchema(schema.items);
  return out;
}

// Gemini 3 signs each model step that calls a function (thoughtSignature on its first functionCall part) and refuses
// the next request unless that signature comes back on the same part. The client never sees it: the answer keeps
// its fixed Anthropic shape with fresh ids, and this process remembers fresh tool_use id -> signature, per provider,
// in memory only (never on disk, never in an answer, never logged), bounded in count and bytes, oldest dropped first.
// A call whose signature is not held (the daemon restarted, the entry aged out, or the call came from another model)
// goes back with Gemini's documented placeholder on the first call of its step, so the conversation still continues.
const SIGS = new Map(), SIG_MAX = 8192, SIG_BYTES = 8 * 1024 * 1024, SIG_ONE = 64 * 1024;
const SIG_SKIP = 'skip_thought_signature_validator';
let sigBytes = 0;
const sigOk = s => typeof s === 'string' && s.length > 0 && s.length <= SIG_ONE && /^[A-Za-z0-9+/=_-]+$/.test(s);
function sigKeep(provider, id, sig) {
  if (!sigOk(sig) || typeof id !== 'string') return;
  const k = `${provider}\u0000${id}`;
  if (SIGS.has(k)) { sigBytes -= SIGS.get(k).length; SIGS.delete(k); }
  SIGS.set(k, sig); sigBytes += sig.length;
  for (const [old, v] of SIGS) { if (SIGS.size <= SIG_MAX && sigBytes <= SIG_BYTES) break; SIGS.delete(old); sigBytes -= v.length; }
}
const sigOf = (provider, id) => typeof id === 'string' ? SIGS.get(`${provider}\u0000${id}`) : undefined;

function toGemini(body, model, L, provider = '') {
  const system = body.system ? [textOf(body.system)] : [];
  const names = Object.create(null); // tool_use id -> function name, from the request's own tool_use blocks
  for (const msg of body.messages || []) {
    if (Array.isArray(msg.content)) for (const b of msg.content) if (b.type === 'tool_use') names[b.id] = b.name;
  }
  const contents = [];
  for (const msg of body.messages || []) {
    if (msg.role === 'system') { system.push(textOf(msg.content)); continue; }
    const blocks = typeof msg.content === 'string' ? [{ type: 'text', text: msg.content }] : (msg.content || []);
    const parts = [];
    for (const b of blocks) {
      if (b.type === 'text') parts.push({ text: b.text });
      else if (b.type === 'tool_use') {
        const sig = msg.role === 'assistant' ? sigOf(provider, b.id) : undefined;
        parts.push({ functionCall: { name: b.name, args: b.input || {} }, ...(sig ? { thoughtSignature: sig } : {}) });
      } else if (b.type === 'tool_result') {
        if (!names[b.tool_use_id]) throw new Error('a tool_result names a tool_use id this request does not hold');
        parts.push({ functionResponse: { name: names[b.tool_use_id], response: { content: resultText(b) } } });
      } else if (b.type === 'image') {
        parts.push({ inlineData: { mimeType: b.source.media_type, data: b.source.data } });
      }
    }
    if (msg.role === 'assistant') { // a step with calls but no held signature: the placeholder on its first call
      const calls = parts.filter(p => p.functionCall);
      if (calls.length && !calls.some(p => p.thoughtSignature)) calls[0].thoughtSignature = SIG_SKIP;
    }
    if (parts.length) contents.push({ role: msg.role === 'assistant' ? 'model' : 'user', parts });
  }
  const out = { contents };
  if (system.length) out.systemInstruction = { parts: [{ text: system.join('\n') }] };
  const g = {};
  if (body.max_tokens) g.maxOutputTokens = body.max_tokens;
  if (body.temperature !== undefined) g.temperature = body.temperature;
  if (body.top_p !== undefined) g.topP = body.top_p;
  if (body.stop_sequences) g.stopSequences = body.stop_sequences;
  if (Object.keys(g).length) out.generationConfig = g;
  if (L.tools && body.tools?.length) {
    out.tools = [{ functionDeclarations: body.tools.slice(0, L.tools).map((t, i) => {
      // A tool's arguments are always an object; a root that says otherwise is refused here, not by Gemini.
      const root = t.input_schema || {};
      if (root.type !== undefined && ![root.type].flat().includes('object'))
        throw new Error(`tools[${i}].input_schema must describe an object`);
      return { name: t.name, description: t.description || '', parameters: sanitizeGeminiSchema({ ...root, type: 'object' }) };
    }) }];
    const tc = body.tool_choice;
    if (tc?.type === 'auto') out.toolConfig = { functionCallingConfig: { mode: 'AUTO' } };
    else if (tc?.type === 'any') out.toolConfig = { functionCallingConfig: { mode: 'ANY' } };
    else if (tc?.type === 'none') out.toolConfig = { functionCallingConfig: { mode: 'NONE' } };
    else if (tc?.type === 'tool') out.toolConfig = { functionCallingConfig: { mode: 'ANY', allowedFunctionNames: [tc.name] } };
  }
  return out;
}

const REFUSED = new Set(['SAFETY', 'RECITATION', 'PROHIBITED_CONTENT', 'BLOCKLIST', 'SPII']);
// Tool input nested deeper than this is refused as an unexpected shape (JSON.stringify of it would throw after the
// answer's 200 was sent). Iterative: the check itself never recurses.
const MAX_DEPTH = 64;
function tooDeep(v) {
  const todo = [[v, 1]];
  while (todo.length) {
    const [x, d] = todo.pop();
    if (x && typeof x === 'object') {
      if (d > MAX_DEPTH) return true;
      for (const y of Object.values(x)) todo.push([y, d + 1]);
    }
  }
  return false;
}

function fromGemini(resp, L) {
  const cand = resp.candidates?.[0];
  if (!cand) return resp.promptFeedback?.blockReason ? { content: [], stop_reason: 'refusal' } : null;
  const content = []; let n = 0, run = null;
  for (const p of cand.content?.parts || []) {
    if (typeof p.text === 'string' && p.text) { // consecutive text parts become one block
      if (run) run.push(p.text); else content.push({ type: 'text', text: run = [p.text] });
    }
    if (p.functionCall) {
      run = null;
      if (tooDeep(p.functionCall.args)) return null;
      if (++n > (typeof L?.tools === 'number' ? L.tools : 256)) continue; // the template's maxTools (0: none), else 256
      content.push({ type: 'tool_use', name: String(p.functionCall.name || ''), input: p.functionCall.args || {},
        ...(sigOk(p.thoughtSignature) ? { sig: p.thoughtSignature } : {}) }); // kept here (sigKeep), never in the answer
    }
  }
  for (const b of content) if (b.type === 'text') b.text = b.text.join('');
  const stop_reason = REFUSED.has(cand.finishReason) ? 'refusal'
    : content.some(b => b.type === 'tool_use') ? 'tool_use'
    : cand.finishReason === 'MAX_TOKENS' ? 'max_tokens' : 'end_turn';
  return { content, stop_reason,
    input_tokens: resp.usageMetadata?.promptTokenCount, output_tokens: resp.usageMetadata?.candidatesTokenCount };
}

// The answer is rebuilt from the fixed Anthropic shape: fresh ids, nothing else from the upstream.
const rid = p => p + crypto.randomBytes(12).toString('hex');
const n = v => Number.isFinite(v) && v > 0 ? Math.floor(v) : 0;
function anthropic(r, model) {
  return { id: rid('msg_'), type: 'message', role: 'assistant', model,
    content: r.content.map(b => b.type === 'text' ? { type: 'text', text: b.text }
      : { type: 'tool_use', id: rid('toolu_'), name: b.name, input: (b.input && typeof b.input === 'object' && !Array.isArray(b.input)) ? b.input : {} }),
    stop_reason: r.stop_reason, stop_sequence: null,
    usage: { input_tokens: n(r.input_tokens), output_tokens: n(r.output_tokens) } };
}

function streamOf(a) {
  const parts = [], send = (event, data) => parts.push(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`);
  send('message_start', { type: 'message_start', message: { ...a, content: [], stop_reason: null,
    usage: { input_tokens: a.usage.input_tokens, output_tokens: 0 } } });
  a.content.forEach((b, i) => {
    const start = b.type === 'text' ? { type: 'text', text: '' } : { type: 'tool_use', id: b.id, name: b.name, input: {} };
    const delta = b.type === 'text' ? { type: 'text_delta', text: b.text } : { type: 'input_json_delta', partial_json: JSON.stringify(b.input) };
    send('content_block_start', { type: 'content_block_start', index: i, content_block: start });
    send('content_block_delta', { type: 'content_block_delta', index: i, delta });
    send('content_block_stop', { type: 'content_block_stop', index: i });
  });
  send('message_delta', { type: 'message_delta', delta: { stop_reason: a.stop_reason, stop_sequence: null },
    usage: { output_tokens: a.usage.output_tokens } });
  send('message_stop', { type: 'message_stop' });
  return parts.join('');
}

// ── Upstream (buffered, capped, timed, pinned) ─────────
// Every TLS connection names its trust explicitly: the bundled roots plus daemon.json's ca_file. No environment
// variable (NODE_EXTRA_CA_CERTS, SSL_CERT_FILE) changes it, a redirect is never followed, and the host is the template's.
function tlsOptions(P) {
  const host = new URL(P.base).hostname.replace(/^\[|\]$/g, '');
  const pin = P.spki ? { checkServerIdentity: (h, cert) => { // the usual name check first, then the pinned public key
    const bad = tls.checkServerIdentity(h, cert);
    if (bad) return bad;
    const got = cert && cert.pubkey ? crypto.createHash('sha256').update(cert.pubkey).digest('base64') : '';
    return P.spki.includes(got) ? undefined : new Error('the upstream key is not one the template pins');
  } } : {};
  return { ca: [...tls.rootCertificates, ...(CONFIG?.ca ? [CONFIG.ca] : [])], rejectUnauthorized: true,
    ...(net.isIP(host) ? {} : { servername: host }), ...pin };
}
// The explicit upstream proxy: CONNECT host:port (never an absolute URI), then TLS to the template host over that socket
// with the same trust and pin. Proxy-Authorization (from the key store) goes on the CONNECT only. A loopback template
// never uses it. Whatever the proxy answers instead of 200 is dropped: our own text only (error code 'proxy').
function tunnel(P, u, done) {
  const px = new URL(CONFIG.upstream_proxy), target = `${u.hostname}:${u.port || 443}`;
  const req = http.request({ host: px.hostname, port: px.port, method: 'CONNECT', path: target, agent: false,
    headers: { host: target, ...(PROXY_AUTH ? { 'proxy-authorization': PROXY_AUTH } : {}) } });
  const fail = () => { const e = new Error('proxy'); done(e); };
  req.on('connect', (res, socket) => {
    if (res.statusCode !== 200) { socket.destroy(); return fail(); }
    done(null, tls.connect({ socket, host: u.hostname.replace(/^\[|\]$/g, ''), ...tlsOptions(P) })); // identity: the template host
  });
  req.on('response', res => { res.resume(); fail(); });
  req.on('error', fail);
  req.setTimeout(30000, () => { req.destroy(); fail(); });
  req.end();
}
function fetchUpstream(P, url, headers, body, client, hold, method = 'POST', ctype = 'application/json') { // hold: the request's reservation, charged for the answer
  return new Promise((resolve0, reject0) => {
    const gone = () => req.destroy(new Error('client gone')); // the client went: the provider call goes too
    const resolve = v => { client?.off('close', gone); resolve0(v); }, reject = e => { client?.off('close', gone); reject0(e); };
    const u = new URL(url);
    // whatever started this process: nothing reaches openrouter.ai without the blocked-provider list
    if (OPENROUTER_HOST.test(u.hostname) && !P.ignore?.length) { client?.off('close', gone); return reject0(new Error('no list')); }
    const buf = Buffer.from(body, 'utf8');
    const proxied = u.protocol === 'https:' && CONFIG?.upstream_proxy && !loopback(u.hostname);
    // no agent at all when tunnelled: Node uses createConnection only then (agent:false makes a fresh agent, which ignores it)
    const opts = { method, headers: method === 'GET' ? { ...headers } : { ...headers, 'content-type': ctype, 'content-length': buf.length },
      ...(u.protocol === 'https:' ? tlsOptions(P) : {}), ...(proxied ? { createConnection: (o, cb) => { tunnel(P, u, cb); } } : { agent: false }) };
    const req = (u.protocol === 'https:' ? https : http).request(u, opts, res => {
      const chunks = []; let size = 0;
      res.on('data', c => {
        size += c.length;
        if (size > CAP) { req.destroy(); reject(new Error('too large')); }
        else if (hold && !hold.grow(c.length * ANSWER_FACTOR)) { req.destroy(); reject(new Error('budget')); }
        else chunks.push(c);
      });
      res.on('end', () => resolve({ status: res.statusCode, body: Buffer.concat(chunks).toString() }));
      res.on('error', reject);
    });
    const timer = setTimeout(() => req.destroy(new Error('timeout')), TIMEOUT_MS);
    req.on('close', () => clearTimeout(timer));
    req.on('error', reject);
    client?.on('close', gone);
    if (method === 'GET') req.end(); else req.end(buf);
  });
}

// Wire formats an entry's `shape` can name.
const SHAPES = {
  openai: { tokenParam: true, body: ['provider', 'reasoning_effort', 'metadata', 'seed', 'user'], path: () => '/chat/completions', auth: { header: 'authorization', scheme: 'Bearer' }, to: toOpenAI, from: fromOpenAI,
    names: j => Array.isArray(j.models) ? j.models.filter(m => m && m.visibility === 'list').map(m => String(m.slug || '')) // a ChatGPT-plan list
      : (Array.isArray(j.data) ? j.data : []).map(m => String(m.id || '')) },
  gemini: { body: ['safetySettings'], path: m => `/models/${encodeURIComponent(m)}:generateContent`, auth: { header: 'x-goog-api-key', scheme: '' }, to: toGemini, from: fromGemini,
    names: j => (Array.isArray(j.models) ? j.models : []).filter(m => !Array.isArray(m.supportedGenerationMethods) || m.supportedGenerationMethods.includes('generateContent')).map(m => String(m.name || '').replace(/^models\//, '')).filter(n => !/tts|image|transcribe|embed|robotics|computer-use/i.test(n)) },
};

// ── Templates ──────────────────────────────────────────
const me = st => !process.getuid || st.uid === process.getuid();
// Every file the translator opens: O_NOFOLLOW refuses a symlink, O_NONBLOCK makes a FIFO open at once (and fail
// isFile) instead of hanging, nlink 1 means no second name is read, chmodded or written.
function openOwn(file, flags, mode) {
  const C = fs.constants, bad = why => new Error(`${q(file)} ${why}; remove it and run again`);
  let fd;
  try { fd = fs.openSync(file, flags | (C.O_NOFOLLOW || 0) | (C.O_NONBLOCK || 0), mode); } catch { throw bad('is not a regular file of this user'); }
  const st = fs.fstatSync(fd);
  if (st.isFile() && st.nlink === 1 && me(st)) return [fd, st];
  fs.closeSync(fd); throw bad(st.isFile() && me(st) ? 'has more than one link (a hard link): keep one name' : 'is not a regular file of this user');
}
const isObj = o => !!o && typeof o === 'object' && !Array.isArray(o);
const must = (ok, why) => { if (!ok) throw new Error(why); };
function fields(o, where, req, opt = []) { // strict: exactly these fields (the `opt` ones may be missing)
  must(isObj(o), `${where} must be an object`);
  for (const k of req) must(Object.hasOwn(o, k), `${where}.${k} is missing`);
  for (const k of Object.keys(o)) must(req.includes(k) || opt.includes(k), `${q(k)} is not a field of ${where}`);
  return o;
}
const NO_HEADER = ['host', 'content-length', 'content-type', 'transfer-encoding', 'connection', 'origin', 'cookie', 'authorization',
  'proxy-authorization', 'expect', 'accept-encoding', 'upgrade', 'te', 'keep-alive', 'trailer', 'constructor', 'prototype', 'tostring', 'hasownproperty'];
const header = k => typeof k === 'string' && /^[A-Za-z][A-Za-z0-9-]{0,40}$/.test(k) && !NO_HEADER.includes(k.toLowerCase());
// `*` the only wildcard, anchored, every other character literal; pieces matched in order, so linear (no regex)
function glob(g, m) {
  const p = g.split(/\*+/), last = p.pop();
  if (!p.length) return m === g;
  if (!m.startsWith(p[0]) || !m.endsWith(last) || m.length < p[0].length + last.length) return false;
  let i = p[0].length;
  for (const piece of p.slice(1)) { i = m.indexOf(piece, i); if (i < 0 || i + piece.length > m.length - last.length) return false; i += piece.length; }
  return true;
}
const keysIn = v => v && typeof v === 'object' ? Object.keys(v).flatMap(k => [k, ...keysIn(v[k])]) : [];
const depth = v => v && typeof v === 'object' ? 1 + Math.max(0, ...Object.values(v).map(depth)) : 0;
function template(t, shipped) { // the whole template, or a throw with the reason: never half of one; reads no environment
  fields(t, 'template', ['provider', 'llm']);
  const p = fields(t.provider, 'provider', ['name', 'shape', 'keyVar', 'exclude'], ['base', 'auth', 'headers', 'spki_sha256', 'tokenSource', 'issuer', 'atRun']);
  const x = fields(p.exclude, 'provider.exclude', ['body', 'features']);
  must(typeof p.name === 'string' && /^[a-z][a-z0-9-]{0,30}$/.test(p.name) && !(p.name in {}), 'provider.name must match ^[a-z][a-z0-9-]{0,30}$');
  must(!Object.hasOwn(PROVIDERS, p.name), `provider.name ${p.name} is already taken`);
  must(p.atRun === undefined || shipped, 'provider.atRun is only for a shipped template');
  const atRun = p.atRun ?? [], named = atRun.length > 0, baseLater = atRun.includes('base');
  must(Array.isArray(atRun) && atRun.every(x => x === 'model' || x === 'base') && (!named || atRun.includes('model')), 'provider.atRun may hold only "model" and "base", the model always');
  must(baseLater ? p.base === undefined && p.keyVar === null : Object.hasOwn(p, 'base'), 'provider.base is missing');
  let u; try { u = new URL(p.base); } catch { }
  if (!baseLater) {
    must(typeof p.base === 'string' && u && !p.base.endsWith('/') && p.base === (u.origin + u.pathname).replace(/\/$/, '')
      && (u.protocol === 'https:' || (u.protocol === 'http:' && loopback(u.hostname))),
      'provider.base must be an https URL (http only on a loopback address) with no user, query, fragment or trailing slash');
    must(!u.hostname.endsWith('.'), 'provider.base may not end its host name in a dot');
    must(!ANTHROPIC_HOST.test(u.hostname.replace(/\.+$/, '')), 'provider.base may not be on anthropic.com or claude.ai: Claude never goes through the translator');
    must(shipped || !OPENROUTER_HOST.test(u.hostname), 'provider.base on openrouter.ai is only for the shipped openrouter provider (it carries the blocked-provider list)');
  }
  must(p.spki_sha256 === undefined || (Array.isArray(p.spki_sha256) && p.spki_sha256.length >= 1 && p.spki_sha256.length <= 8
    && p.spki_sha256.every(x => typeof x === 'string' && /^[A-Za-z0-9+/]{43}=$/.test(x)) && u?.protocol === 'https:'),
    'provider.spki_sha256 must be 1 to 8 base64 SHA-256 hashes of the upstream\'s public key (SPKI), on an https base');
  must(typeof p.shape === 'string' && Object.hasOwn(SHAPES, p.shape), `provider.shape must be one of ${Object.keys(SHAPES).join(', ')}`);
  // tokenSource "chatgpt-plan" (design 24): the bearer is the owner's ChatGPT-plan access token, not a key. Shipped (hash-checked) templates only, no
  // keyVar, an https base, and an issuer (an https origin): checked, but this file no longer refreshes at it (gt_chatgpt_login.py does).
  must(p.tokenSource === undefined || (shipped && p.tokenSource === 'chatgpt-plan' && p.keyVar === null && u.protocol === 'https:'),
    'provider.tokenSource may only be "chatgpt-plan", on a shipped template with keyVar null and an https base');
  must(p.tokenSource === undefined ? p.issuer === undefined : (typeof p.issuer === 'string' && /^https:\/\/[a-z0-9.\-\[\]:]+$/.test(p.issuer) && !/\/$/.test(p.issuer)),
    'provider.issuer is required with a tokenSource (and only then): an https origin with no path');
  const own = `GT_AI_${envName(p.name)}_KEY`;
  must(p.keyVar === null ? (baseLater || loopback(u.hostname) || p.tokenSource === 'chatgpt-plan') : (shipped ? /^[A-Z]+_API_KEY$/.test(p.keyVar) || p.keyVar === own : p.keyVar === own),
    `provider.keyVar must be GT_AI_${envName(p.name)}_KEY (from the name), or null on a loopback base`);
  must(p.keyVar === null || u?.protocol === 'https:', // a key never goes in cleartext to a port any local user could bind
    'provider.base must be https on a provider with a keyVar (plain http to a loopback address only with keyVar null)');
  const auth = p.auth === undefined ? SHAPES[p.shape].auth : fields(p.auth, 'provider.auth', ['header', 'scheme']);
  must(p.auth === undefined || (p.keyVar !== null && (header(auth.header) || /^authorization$/i.test(auth.header)) && (auth.scheme === 'Bearer' || auth.scheme === '')),
    'provider.auth must be {"header": a header name, "scheme": "Bearer" or ""} on a provider with a keyVar');
  const H = p.headers === undefined ? {} : p.headers, low = Object.keys(isObj(H) ? H : {}).map(k => k.toLowerCase());
  must(isObj(H) && low.length <= 8 && new Set([...low, auth.header.toLowerCase()]).size === low.length + 1
    && Object.entries(H).every(([k, v]) => header(k) && typeof v === 'string' && /^[\x20-\x7e]{0,200}$/.test(v)),
    'provider.headers must be at most 8 fixed headers: allowed names, not the auth header, printable values of at most 200 characters');
  must(isObj(x.body) && JSON.stringify(x.body).length <= 4096 && depth(x.body) <= 4, 'provider.exclude.body must be an object of at most 4 KiB, depth 4');
  const odd = Object.keys(x.body).find(k => !SHAPES[p.shape].body.includes(k));
  must(odd === undefined, `provider.exclude.body may not set ${q(odd)}: the ${p.shape} shape allows only ${SHAPES[p.shape].body.join(', ')}`);
  must(!keysIn(x.body).some(k => ['__proto__', 'constructor', 'prototype'].includes(k)), 'provider.exclude.body may not hold __proto__, constructor or prototype');
  must(Array.isArray(x.features) && x.features.every(f => f === 'images' || f === 'documents'), 'provider.exclude.features may hold only "images", "documents"');
  must(Array.isArray(t.llm) && t.llm.length >= 1 && t.llm.length <= 32, 'llm must be a list of 1 to 32 entries');
  const S = SHAPES[p.shape], aliases = {};
  const llm = t.llm.map((l, i) => {
    // a provider whose model is named at start has one entry that only says what that model supports
    const w = `llm[${i}]`, s = fields(fields(l, w, named ? ['supports'] : ['owns', 'supports'], named ? [] : ['map', 'default', 'api']).supports, `${w}.supports`,
      ['tools', 'maxTools', 'parallelToolCalls', 'images', ...(S.tokenParam ? ['tokenParam'] : [])]);
    must(named || Array.isArray(l.owns) && l.owns.length && l.owns.every(g => typeof g === 'string' && /^[\w.:/*-]{1,128}$/.test(g)
      && g.split(/\*+/).length <= 5), `${w}.owns must be a non-empty list of model globs ([A-Za-z0-9_.:/*-], * the only wildcard, at most 4 runs of *)`);
    const reaches = l.owns?.find(g => CLAUDE_NAME.test(g) || CLAUDE_PROBES.some(x => glob(g.toLowerCase(), x)));
    must(reaches === undefined, `${w}.owns ${q(reaches)} could match a Claude model (claude or anthropic in it, or a probe such as claude or anthropic/claude-sonnet-4): Claude never goes through the translator`);
    for (const m of [l.default, ...Object.values(isObj(l.map) ? l.map : {})]) {
      must(!(typeof m === 'string' && CLAUDE_NAME.test(m)), `${w} names the model ${q(m)}: Claude never goes through the translator`);
    }
    const owned = m => typeof m === 'string' && /^[\x21-\x7e]{1,128}$/.test(m) && l.owns.some(g => glob(g, m));
    must([s.tools, s.parallelToolCalls, s.images].every(b => typeof b === 'boolean') && Number.isInteger(s.maxTools) && s.maxTools >= 1
      && s.maxTools <= 256 && (!S.tokenParam || ['max_tokens', 'max_completion_tokens'].includes(s.tokenParam)), `${w}.supports holds a wrong value`);
    must(l.api === undefined || (l.api === 'responses' && S.tokenParam), `${w}.api may only be "responses", on a chat-completions provider`);
    must(!Object.hasOwn(l, 'default') || owned(l.default), `${w}.default must be a model name its own owns matches`);
    for (const [a, m] of Object.entries(l.map === undefined ? {} : fields(l.map, `${w}.map`, [], ['opus', 'sonnet', 'haiku']))) {
      must(owned(m) && !aliases[a], `${w}.map.${a} must be a model name its own owns matches, once per template`); aliases[a] = m;
    }
    return { owned: named ? () => false : owned, serves: l.owns ?? [], tools: s.tools ? s.maxTools : 0, parallel: s.parallelToolCalls, tokenParam: s.tokenParam,
      strip: [...x.features, ...(s.images ? [] : ['images'])].map(f => f.slice(0, -1)), dflt: l.default, api: l.api === 'responses' ? 'responses' : 'chat' };
  });
  const d = llm.filter(l => l.dflt !== undefined);
  must(named ? llm.length === 1 : d.length === 1, named ? 'a provider whose model is named at start has one llm entry' : 'exactly one llm entry must carry "default"');
  return { name: p.name, base: p.base ?? null, host: u ? u.host : '(named at start)', shape: p.shape, keyVar: p.keyVar, auth, headers: H, body: x.body, llm, aliases,
    model: d[0]?.dflt ?? '', atRun: named ? atRun : null, spki: p.spki_sha256 || null, tokenSource: p.tokenSource || null, issuer: p.issuer || null };
}
// No passthrough to Claude, enforced at the model name, not the host (a reseller or a cloud gateway can serve Claude):
// a template glob, map value or default with claude or anthropic in it, or a glob matching one of these probes (any
// case), is refused; so is a request naming such a model, or a router model that may pick one.
const CLAUDE_NAME = /claude|anthropic/i;
const CLAUDE_PROBES = ['claude', 'claude-opus-4', 'anthropic/claude-sonnet-4', 'us.anthropic.claude-3-5', 'anthropic.claude-v2',
  'publishers/anthropic/models/claude-x'];
const ROUTER_MODEL = /(^|\/)auto([:@].*)?$/i;
const ANTHROPIC_HOST = /(^|\.)(anthropic\.com|claude\.ai)$/i;
const OPENROUTER_HOST = /(^|\.)openrouter\.ai$/i;

// ── The providers whose model (and address) the caller names at start: openrouter, localengine ──
// openrouter: every request carries the owner's blocked-provider list as provider.ignore (--ignore-providers, which
// gt_provider.py reads from gt-farm) with provider.data_collection "deny"; no request or template can set or clear them,
// and nothing goes to openrouter.ai without the list (template, start and wire). localengine: --base on this machine,
// no key. Both are `run` only: the daemon holds neither a list nor an address.
const NEEDS_LIST = 'openrouter needs --ignore-providers (the blocked-provider list): start it through gt (gt_provider.py run translator-openrouter)';
const LOCAL_BASE = /^https?:\/\/(?:127\.\d{1,3}\.\d{1,3}\.\d{1,3}|\[::1\]):([1-9]\d{0,4})(?:\/[a-z0-9._~-]+)*$/;
const SLUG = /^[a-z0-9][a-z0-9._-]{0,39}$/;
const NAMED_MODEL = /^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,79}$/;
const TIERS = ['haiku', 'sonnet', 'opus', 'fable']; // a bare Claude tier word: a run of letters that is one
const namedModelRefused = m => !NAMED_MODEL.test(m) || CLAUDE_NAME.test(m) || ROUTER_MODEL.test(m) || /^openrouter\/|@preset\//i.test(m)
  || m.toLowerCase().split(/[^a-z]+/).some(w => TIERS.includes(w));
function ignoreList(text) { // -> the names ([] when none was given: the wire check then refuses every request)
  if (text === undefined) return [];
  const list = text.split(',');
  must(list.length <= 64 && new Set(list).size === list.length && list.every(x => SLUG.test(x)),
    '--ignore-providers is not a list of provider names (lower case, digits and . _ -, each once, separated by commas, at most 64)');
  return list;
}
function nameAtStart(name, flags) { // `run` only; throws why it must not start. Before any key is read.
  const P = PROVIDERS[name], baseLater = !!P.atRun?.includes('base');
  must(flags.base === undefined || baseLater, `--base is only for a provider whose address is named at start (${name} has its own)`);
  if (baseLater) {
    must(flags.base !== undefined, `${name} needs --base: the address of an engine on this machine`);
    const m = LOCAL_BASE.exec(flags.base);
    must(m && Number(m[1]) <= 65535, '--base must be http or https to 127.x or [::1] with a port, a plain lower-case path and no trailing slash');
    P.base = flags.base; P.host = new URL(P.base).host;
  }
  const openrouter = OPENROUTER_HOST.test(new URL(P.base).hostname);
  must(flags.ignore === undefined || openrouter, '--ignore-providers is only for the openrouter provider');
  if (openrouter) {
    must(flags.ignore !== undefined, NEEDS_LIST);
    P.ignore = ignoreList(flags.ignore);
  }
  if (!P.atRun) return;
  const v = `GT_AI_${envName(name)}_MODEL`, m = SNAP.settings[v];
  must(typeof m === 'string' && m, `name the model in ${v}: the ${name} provider has none of its own`);
  must(!namedModelRefused(m), `the model named in ${v} cannot be used: a plain model name, never a Claude, tier-word, router or preset id`);
  P.llm = [{ ...P.llm[0], owned: x => x === m, serves: [m] }]; P.model = m;
}
function readTemplate(file, shipped) {
  const [fd, st] = openOwn(file, fs.constants.O_RDONLY);
  try {
    must(!(st.mode & 0o022) && st.size <= 16384, `${q(file)} must be at most 16 KiB and not group- or other-writable`);
    let t; try { t = JSON.parse(fs.readFileSync(fd, 'utf8')); } catch { throw new Error('not valid JSON'); } // no fragment of the file
    return template(t, shipped);
  } finally { fs.closeSync(fd); }
}
function folder(d, bits) {
  const st = fs.lstatSync(d); // lstat: a symlinked folder is refused, not followed
  must(st.isDirectory() && me(st) && !(st.mode & bits), `${d} must be a folder of this user${bits === 0o077 ? ', mode 700' : ', not group- or other-writable'}`);
}
// Shipped templates (one per shape, named for it) load first and cannot be replaced; a bad one stops the translator.
// Then the user's, each loaded whole or refused whole with a reason. Read once, from main: no reload.
const PROVIDERS = Object.create(null), REFUSED_T = [];
const SHIPPED_EXTRA = ['chatgpt', 'openrouter', 'localengine'];
function loadTemplates() { // -> '' or why a shipped template stops the translator
  try {
    const T = path.join(__dirname, '..', 'templates');
    folder(T, 0o022);
    for (const s of Object.keys(SHAPES)) {
      const P = readTemplate(path.join(T, s + '.json'), true);
      must(P.name === s, `${s}.json must name the provider ${s}`); PROVIDERS[s] = P;
    }
    for (const s of SHIPPED_EXTRA) { // more shipped providers on a wire shape already served (the ChatGPT plan rides the chat shape's Responses entry)
      const P = readTemplate(path.join(T, s + '.json'), true);
      must(P.name === s, `${s}.json must name the provider ${s}`); PROVIDERS[s] = P;
    }
  } catch (e) { return `a shipped template is missing or invalid: ${e.message}`; }
  try {
    const T = path.join(DIR, 'templates');
    if (fs.lstatSync(T, { throwIfNoEntry: false })) {
      folder(DIR, 0o022); folder(T, 0o077);
      const ok = [];
      fs.readdirSync(T).filter(f => f.endsWith('.json')).sort().forEach((f, i) => {
        try { must(i < 16, 'more than 16 templates'); ok.push(Object.assign(readTemplate(path.join(T, f)), { file: f })); }
        catch (e) { REFUSED_T.push([f, e.message]); }
      });
      for (const P of ok) { // a name or keyVar two files share refuses both, whatever their order
        const twin = ok.find(Q => Q !== P && Q.name === P.name); // keyVar follows the name, so names cover both
        if (twin) REFUSED_T.push([P.file, `provider.name is also in ${q(twin.file)}`]);
        else PROVIDERS[P.name] = P;
      }
    }
  } catch (e) { REFUSED_T.push(['templates', e.message]); }
  return '';
}

// ── daemon.json ────────────────────────────────────────
// Written by `daemon install`, read by `run` too when present; unknown fields are refused. Otherwise the defaults.
const CONFIG_DEFAULTS = { v: 1, port: DEFAULT_PORT, upstream_proxy: null, ca_file: null, models: {}, upstream_timeout_seconds: 600,
  windows_session: false, socket: false, pause_limit_minutes: 10 };
function readConfig() {
  const f = path.join(DIR, 'daemon.json'), c = { ...CONFIG_DEFAULTS, ca: null };
  if (!fs.lstatSync(f, { throwIfNoEntry: false })) return c;
  folder(DIR, 0o077);
  const [fd, st] = openOwn(f, fs.constants.O_RDONLY);
  let v;
  try {
    must(!(st.mode & 0o077) && st.size <= 16384, `${q(f)} must be mode 600 and at most 16 KiB`);
    try { v = JSON.parse(fs.readFileSync(fd, 'utf8')); } catch { throw new Error(`${q(f)} is not valid JSON`); }
  } finally { fs.closeSync(fd); }
  fields(v, 'daemon.json', ['v'], Object.keys(CONFIG_DEFAULTS).filter(k => k !== 'v'));
  Object.assign(c, v);
  must(c.v === 1, 'daemon.json v must be 1');
  must(Number.isInteger(c.port) && c.port >= 1024 && c.port <= 65535, 'daemon.json port must be a whole number from 1024 to 65535');
  must(c.upstream_proxy === null || (typeof c.upstream_proxy === 'string' && /^http:\/\/[A-Za-z0-9.-]{1,253}:[1-9][0-9]{0,4}$/.test(c.upstream_proxy)),
    'daemon.json upstream_proxy must be null or http://host:port');
  must(c.ca_file === null || (typeof c.ca_file === 'string' && path.isAbsolute(c.ca_file)), 'daemon.json ca_file must be null or an absolute path');
  must(isObj(c.models) && Object.entries(c.models).every(([p, m]) => /^[a-z][a-z0-9-]{0,30}$/.test(p) && typeof m === 'string' && /^[\x21-\x7e]{1,128}$/.test(m)),
    'daemon.json models must map provider names to model names');
  must(typeof c.upstream_timeout_seconds === 'number' && c.upstream_timeout_seconds >= 5 && c.upstream_timeout_seconds <= 86400,
    'daemon.json upstream_timeout_seconds must be a number from 5 to 86400');
  must([c.windows_session, c.socket].every(b => typeof b === 'boolean'), 'daemon.json windows_session and socket must be true or false');
  must(Number.isInteger(c.pause_limit_minutes) && c.pause_limit_minutes >= 1 && c.pause_limit_minutes <= 1440, 'daemon.json pause_limit_minutes must be 1 to 1440');
  if (c.ca_file) { // trusted by design once named: read whole, at most 1 MiB, certificates only
    let pem;
    try {
      const fd2 = fs.openSync(c.ca_file, fs.constants.O_RDONLY | (fs.constants.O_NONBLOCK || 0));
      try { const s2 = fs.fstatSync(fd2); must(s2.isFile() && s2.size <= 1 << 20, 'x'); pem = fs.readFileSync(fd2, 'utf8'); } finally { fs.closeSync(fd2); }
    } catch { throw new Error(`daemon.json ca_file ${q(c.ca_file)} is not a readable file of at most 1 MiB`); }
    must(pem.includes('-----BEGIN CERTIFICATE-----') && !/PRIVATE KEY-----/.test(pem), `daemon.json ca_file ${q(c.ca_file)} must hold certificates only`);
    c.ca = pem;
  }
  return c;
}

// ── Keys ───────────────────────────────────────────────
// The one place a provider key is read: from a key store, once, at start, after daemon.json and the templates are checked
// (run's settings refusal comes after it, and a refused start drops the key with the process), never from this
// process's environment (`ps -E` shows an environment to every process of this user). The rules:
// service gt-aiproxy, account = the key variable's name, in the macOS Keychain, the Linux Secret Service or (Windows) a
// DPAPI file; else, on macOS and Linux only, the file ~/.config/gt-aiproxy/keys/NAME (mode 600, this user's, no link in
// it or above it; used with a warning). The old ~/.claude/gt-aiproxy/keys is never read: one warning names the move.
const SECURITY = '/usr/bin/security', SECRET_TOOL = 'secret-tool', SERVICE = 'gt-aiproxy', KEY_SHAPE = /^[\x21-\x7e]{1,4096}$/, KEY_NAME = /^[A-Z][A-Z0-9_]{0,63}$/;
const KEY_ROOT = path.join(os.homedir(), '.config', 'gt-aiproxy'), KEY_DIR = path.join(KEY_ROOT, 'keys');
const OLD_KEY_DIR = path.join(os.homedir(), '.claude', 'gt-aiproxy', 'keys');
const KEYSTORE_HELPER = path.join(os.homedir(), '.claude', 'golden-thread', 'hooks', 'gt_keystore.py');
const POSIX = ['darwin', 'linux', 'freebsd', 'openbsd', 'netbsd', 'sunos', 'aix'];
const STORE_HOW = name => process.platform === 'darwin' ? `\`security add-generic-password -s ${SERVICE} -a ${name} -w\` (it asks for the value)`
  : process.platform === 'win32' ? `\`gt_keystore.py put ${name}\` from gt's hooks folder (it asks for the value)`
  : `\`secret-tool store --label=${SERVICE} service ${SERVICE} account ${name}\` (it asks for the value)`;
// Exit status 44 is "not in the Keychain": the next store is asked. A timeout or any other failure throws: the provider
// is unusable and no later store is asked (a hung Keychain never falls through to a file).
function keychainKey(name) {
  let out;
  try { out = execFileSync(SECURITY, ['find-generic-password', '-s', SERVICE, '-a', name, '-w'], { stdio: ['ignore', 'pipe', 'ignore'], timeout: KEY_HELPER_MS }); } catch (e) {
    if (e.status === 44) return null;
    throw new Error(e.code === 'ETIMEDOUT' ? `the Keychain did not answer within ${KEY_HELPER_MS / 1000} s` : 'the Keychain lookup failed');
  }
  const k = out.toString('latin1').replace(/\n$/, '');
  return k || null;
}
function fileKey(name) { // null when there is no file; throws when there is one that must not be used
  for (const d of [path.dirname(KEY_ROOT), KEY_ROOT, KEY_DIR]) { // a link as a folder of the key path (~/.config included) would redirect the read
    let st; try { st = fs.lstatSync(d); } catch (e) { if (e.code === 'ENOENT') return null; throw new Error(`${q(d)} cannot be inspected`); }
    if (!st.isDirectory() || !me(st)) throw new Error(`${q(d)} is not a real folder of this user (a link is never followed)`);
  }
  const C = fs.constants, f = path.join(KEY_DIR, name); let fd;
  try { fd = fs.openSync(f, C.O_RDONLY | (C.O_NOFOLLOW || 0) | (C.O_NONBLOCK || 0)); } catch (e) {
    if (e.code === 'ENOENT') return null;
    throw new Error('the key file cannot be opened (a link is never followed)');
  }
  try {
    const st = fs.fstatSync(fd);
    if (!st.isFile()) throw new Error('the key file is not a regular file');
    if (process.platform !== 'win32' && (!me(st) || st.mode & 0o077)) throw new Error('the key file must be mode 600 and yours: chmod 600 it');
    const b = Buffer.alloc(4099), got = fs.readSync(fd, b, 0, 4099, 0);
    return b.subarray(0, got).toString('latin1').replace(/\n$/, '').replace(/\r$/, '') || null;
  } finally { fs.closeSync(fd); }
}
// The Linux Secret Service through secret-tool, spawned with the base set plus the D-Bus and runtime-folder variables
// from the start-up snapshot (for this helper only; they are never put back into process.env). No D-Bus session: not
// asked (the file store is then used, with its warning). secret-tool missing, or exit 1 with nothing said: not here.
// A timeout or any other failure throws.
function secretToolKey(name) {
  if (!SNAP.helper.DBUS_SESSION_BUS_ADDRESS) { say(`warning: no D-Bus session (DBUS_SESSION_BUS_ADDRESS is not set): the Secret Service is not asked for ${name}`); return null; }
  let out;
  try {
    out = execFileSync(SECRET_TOOL, ['lookup', 'service', SERVICE, 'account', name], { stdio: ['ignore', 'pipe', 'pipe'], timeout: KEY_HELPER_MS,
      env: { ...process.env, ...SNAP.helper } });
  } catch (e) {
    if (e.code === 'ENOENT') return null;
    if (e.code === 'ETIMEDOUT') throw new Error(`the Secret Service did not answer within ${KEY_HELPER_MS / 1000} s`);
    if (e.status === 1 && !String(e.stdout || '').trim() && !String(e.stderr || '').trim()) return null;
    throw new Error('the Secret Service lookup failed');
  }
  return out.toString('latin1').replace(/\n$/, '') || null;
}
// Windows: %APPDATA%\gt-aiproxy\keys\NAME.dpapi, decrypted by gt core's gt_keystore.py (ctypes CryptUnprotectData, no
// PowerShell), run with -I by the interpreter the caller handed over; NAME on stdin, the value on stdout. Exit 3 is "no
// such key": not here. Without a handoff, or on a timeout or any other failure, it throws.
function winDpapiKey(name) {
  const py = SNAP.handoff && SNAP.handoff.python;
  if (!py) throw new Error('no interpreter handed over: start it through gt');
  let out;
  try {
    out = execFileSync(py, ['-I', '-S', KEYSTORE_HELPER, 'get'], { input: name + '\n', stdio: ['pipe', 'pipe', 'ignore'], timeout: KEY_HELPER_MS,
      env: process.env, windowsHide: true });
  } catch (e) {
    if (e.status === 3) return null;
    throw new Error(e.code === 'ETIMEDOUT' ? `the DPAPI key helper did not answer within ${KEY_HELPER_MS / 1000} s` : 'the DPAPI key helper failed');
  }
  return out.toString('latin1').replace(/\r?\n$/, '') || null;
}
// The key-store interface: each store is { name, os (platforms it serves), fallback (a warning when used),
// get(variable) -> the key, null when it holds none, or a throw when what it holds must not be used (the provider is
// then unusable: later stores are not asked) }. Asked in order; the first that holds the key wins. Never the environment.
const KEY_STORES = [
  { name: 'keychain', os: ['darwin'], fallback: false, get: keychainKey },
  { name: 'secretService', os: ['linux', 'freebsd', 'openbsd', 'netbsd'], fallback: false, get: secretToolKey },
  { name: 'dpapi', os: ['win32'], fallback: false, get: winDpapiKey },
  { name: 'file', os: POSIX, fallback: true, get: fileKey },
];
let OLD_SAID = false;
function loadKey(name, optional = false) { // -> the key, or '' with a warning naming the variable (never the value)
  try {
    must(KEY_NAME.test(name), 'not a key name');
    if (!OLD_SAID && fs.lstatSync(OLD_KEY_DIR, { throwIfNoEntry: false })) { // looked at, never opened
      OLD_SAID = true;
      say(`warning: ~/.claude/gt-aiproxy/keys is no longer read (gt 0.23 moved the file store to ~/.config/gt-aiproxy/keys): store each key there, mode 600, or better in the OS key store with ${STORE_HOW('NAME')}, then delete the old folder`);
    }
    let k = null, file = false;
    for (const S of KEY_STORES) {
      if (S.os && !S.os.includes(process.platform)) continue;
      k = S.get(name);
      if (k !== null) { file = S.fallback; break; }
    }
    if (k === null && optional) return '';
    if (k === null) { say(`warning: ${name} is in no key store: ${name} requests will be refused; store it with ${STORE_HOW(name)}${WIN ? '' : `, or in ~/.config/gt-aiproxy/keys/${name}, mode 600`}`); return ''; }
    if (!KEY_SHAPE.test(k)) { say(`warning: the key ${name} is not a key of the expected shape (printable ASCII, no space); ignored`); return ''; }
    if (file) say(`warning: the key ${name} comes from a file (~/.config/gt-aiproxy/keys/${name}), not the OS key store; move it with ${STORE_HOW(name)}, then delete the file`);
    return k;
  } catch (e) { say(`warning: the key ${name} is not used: ${e.message}`); return ''; }
}
const KEYS = Object.create(null);
let PROXY_AUTH = ''; // 'Basic <base64 of user:password>' from GT_AI_UPSTREAM_PROXY_AUTH, only when daemon.json names a proxy
const keyOf = name => KEYS[name] || '';
function loadKeys(names) { // only the providers this process serves; a template can never write a key into a fixed header
  for (const nm of names) KEYS[nm] = PROVIDERS[nm].keyVar ? loadKey(PROVIDERS[nm].keyVar) : '';
  for (const nm of names) {
    const P = PROVIDERS[nm];
    if (Object.values(P.headers).some(v => Object.values(KEYS).some(k => k.length >= 8 && v.includes(k)))) {
      delete PROVIDERS[nm]; delete KEYS[nm]; REFUSED_T.push([P.file, 'provider.headers holds the value of a provider key']);
    }
  }
  for (const nm of names) { // only a template that loaded: its variable is named, its value never read out
    const P = PROVIDERS[nm];
    if (P?.keyVar && SNAP.names.includes(P.keyVar)) say(`warning: ${P.keyVar} is set in the environment and ignored: a key is read only from a key store`);
  }
}
function applyModels(names) { // GT_AI_<NAME>_MODEL from the settings snapshot, else daemon.json's models
  for (const nm of names) {
    const P = PROVIDERS[nm], v = `GT_AI_${envName(nm)}_MODEL`, fromEnv = Object.hasOwn(SNAP.settings, v);
    if (P.atRun) continue; // nameAtStart set it
    const o = fromEnv ? SNAP.settings[v] : Object.hasOwn(CONFIG.models, nm) ? CONFIG.models[nm] : undefined;
    if (o !== undefined && P.llm.some(l => l.owned(o))) P.model = o;
    else if (o !== undefined) say(`${fromEnv ? v : `daemon.json models.${nm}`}=${q(o)} is not a model ${nm} owns; using ${P.model}`);
  }
}
const usable = nm => PROVIDERS[nm].tokenSource ? cgSignedIn() : (!PROVIDERS[nm].keyVar || keyOf(nm)); // a plan provider is usable when signed in
// ── The ChatGPT-plan token (design 24, PREVIEW) ────────
// OpenAI's own "Sign in with ChatGPT" path for local tools: gt_chatgpt_login.py signs in (browser, PKCE) and keeps {client_id, access_token,
// refresh_token, expires_at} in the macOS Keychain (service gt-chatgpt, account tokens) or a mode-600 file ~/.config/gt-chatgpt/tokens.json.
// It is also the ONE refresher (the refresh token rotates, so two refreshers would kill each other). This process only READS the pair
// (cgRead); when the access token ends within 120 s, or the endpoint refused it, it runs gt_chatgpt_login.py `token --fd 3` from gt's
// hooks folder with the interpreter gt handed over (-I -S, the scrubbed base environment) and takes the access token from that pipe
// (cgRefresh). That script takes the lock, refreshes, keeps or clears the pair, logs the attempt and words any refusal; this process
// never writes the store, never takes the lock and never sees a refresh token. The token goes to the provider's base (api.openai.com or
// this machine) and nowhere else; it is never logged and never put in an error.
const CG_SERVICE = 'gt-chatgpt', CG_ACCOUNT = 'tokens', CG_DIR = path.join(os.homedir(), '.config', 'gt-chatgpt');
const CG_HELPER = path.join(os.homedir(), '.claude', 'golden-thread', 'hooks', 'gt_chatgpt_login.py');
// gt_chatgpt_login.py bounds itself: a first store read (60 s), the lock wait (30 s) and its hold of the lock (45 s). This backstop sits
// above all three, so it never cuts off a run that holds the lock (an answer could then go unkept); it only ends a hung interpreter.
const CG_HELPER_MS = 150000;
const CG_PAUSE_MS = 30000; // a failed refresh run is not repeated for this long
const CG_DROP = ['background', 'conversation', 'max_output_tokens', 'max_tool_calls', 'metadata', 'moderation', 'multi_agent', 'prompt',
  'prompt_cache_retention', 'safety_identifier', 'temperature', 'top_logprobs', 'top_p', 'truncation', 'user', 'previous_response_id'];
const CG_PLAIN = { subscription_sharing_user_not_eligible: 'this ChatGPT account is not eligible for plan usage in other apps',
  subscription_sharing_usage_limit_exceeded: "your ChatGPT plan's usage limit is used up (chatgpt.com/settings/usage); try later",
  subscription_sharing_usage_unavailable: 'plan usage is unavailable right now; try again shortly',
  subscription_sharing_unsupported_capability: 'the request used a feature plan usage does not support',
  subscription_sharing_route_not_supported: 'that endpoint or method is not allowed with plan usage',
  subscription_sharing_invalid_user: 'the ChatGPT sign-in is no longer valid: run gt_chatgpt_login.py login' };
let CG = { rec: null, pending: null, failed: null }; // the pair last read while fresh; the one gt_chatgpt_login.py run in flight
function cgRead() { // -> the record, null when not signed in; throws when what is there must not be used
  if (process.platform === 'win32') throw new Error('ChatGPT plan sign-in is not available on Windows in this release');
  let raw;
  if (process.platform === 'darwin') {
    try { raw = execFileSync(SECURITY, ['find-generic-password', '-s', CG_SERVICE, '-a', CG_ACCOUNT, '-w'], { stdio: ['ignore', 'pipe', 'ignore'], timeout: KEY_HELPER_MS }).toString('utf8').trim(); } catch (e) {
      if (e.status === 44) return null;
      throw new Error('the Keychain lookup for the ChatGPT sign-in failed');
    }
  } else {
    const f = path.join(CG_DIR, 'tokens.json'); let fd;
    try { fd = fs.openSync(f, fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW || 0)); } catch (e) { if (e.code === 'ENOENT') return null; throw new Error('the ChatGPT token file cannot be opened'); }
    try { const st = fs.fstatSync(fd); if (!st.isFile() || !me(st) || st.mode & 0o077) throw new Error('the ChatGPT token file must be a regular file, mode 600 and yours'); raw = fs.readFileSync(fd, 'utf8'); } finally { fs.closeSync(fd); }
  }
  let r; try { r = JSON.parse(raw); } catch { throw new Error('the stored ChatGPT sign-in is not readable: run gt_chatgpt_login.py login'); }
  const ok = v => typeof v === 'string' && v.length > 0 && v.length <= 8192;
  if (!r || typeof r !== 'object' || !ok(r.client_id)) throw new Error('the stored ChatGPT sign-in is incomplete: run gt_chatgpt_login.py login');
  if (!ok(r.access_token) || !ok(r.refresh_token)) return null; // cleared after a failed refresh: sign in again
  return r;
}
function cgSignedIn() { try { return cgRead() !== null; } catch { return false; } }
const cgPlain = v => typeof v === 'string' && /^[\x20-\x7e]{1,500}$/.test(v) ? v : '';
// what gt_chatgpt_login.py is handed, nothing else: HOME (its store), PATH, the user, locale, temp folder and time zone, and
// daemon.json's ca_file as SSL_CERT_FILE when one is named (the trust this file uses; never the caller's SSL_CERT_FILE, which
// the translator refuses to trust)
const CG_ENV = /^(HOME|PATH|USER|LOGNAME|LANG|LC_[A-Z_]+|TMPDIR|TZ)$/;
function cgRun() { // -> a promise of the access token from one gt_chatgpt_login.py `token --fd 3` run, or a rejection with a plain reason
  return new Promise((resolve, reject) => {
    const py = SNAP.handoff && SNAP.handoff.python;
    if (!py) return reject(new Error("the ChatGPT sign-in needs a refresh, which only gt_chatgpt_login.py makes, and this translator was not handed gt's Python: start it through gt (gt_provider.py run, or the daemon), or run gt_chatgpt_login.py keepalive"));
    let st = null; try { st = fs.lstatSync(CG_HELPER); } catch { }
    if (!st || !st.isFile()) return reject(new Error("gt_chatgpt_login.py is not in gt's hooks folder (~/.claude/golden-thread/hooks): re-run gt's install.sh; the ChatGPT sign-in was not refreshed"));
    const env = Object.fromEntries(Object.entries(process.env).filter(([k, v]) => CG_ENV.test(k) && typeof v === 'string'));
    env.HOME = os.homedir();
    if (CONFIG && typeof CONFIG.ca_file === 'string') env.SSL_CERT_FILE = CONFIG.ca_file;
    let c;
    try { c = spawn(py, ['-I', '-S', CG_HELPER, 'token', '--fd', '3'], { env, cwd: os.homedir(), stdio: ['ignore', 'ignore', 'pipe', 'pipe'], windowsHide: true }); }
    catch { return reject(new Error(`gt's Python (${q(py)}) could not be run to refresh the ChatGPT sign-in`)); }
    let tok = '', err = '', over = false, late = false, failed = false;
    const timer = setTimeout(() => { // settles here too: a child it forked may hold the pipes open, so 'close' may never come
      late = true; c.kill('SIGKILL'); c.stderr.destroy(); c.stdio[3].destroy();
      reject(new Error(`gt_chatgpt_login.py did not finish the ChatGPT sign-in refresh within ${CG_HELPER_MS / 1000} s and was stopped; try again, or run gt_chatgpt_login.py status`));
    }, CG_HELPER_MS);
    c.stdio[3].on('data', d => { if (tok.length + d.length > 8200) over = true; else tok += d.toString('latin1'); });
    c.stderr.on('data', d => { if (err.length < 16384) err += d.toString('utf8'); });
    for (const p of [c.stdio[3], c.stderr]) p.on('error', () => { });
    c.on('error', () => { failed = true; }); // spawn failure (no such interpreter): 'close' follows
    c.on('close', (code, sig) => {
      clearTimeout(timer);
      const lines = err.split('\n').map(l => l.replace(/\r$/, ''));
      if (failed) return reject(new Error(`gt's Python (${q(py)}) could not be run to refresh the ChatGPT sign-in`));
      if (late) return; // the timer settled it
      const t = tok.replace(/\n$/, '');
      if (code === 0 && !over && /^[\x21-\x7e]{1,8192}$/.test(t)) {
        for (const l of lines) { const w = /^warning: (.*)$/.exec(l); if (w && cgPlain(w[1])) console.error(`[chatgpt] ${w[1]}`); }
        return resolve(t);
      }
      for (const l of lines) { const m = /^(?:failed|refused): (.*)$/.exec(l); if (m && cgPlain(m[1])) return reject(new Error(m[1])); }
      reject(new Error(code === 0 ? 'gt_chatgpt_login.py handed over no usable access token' : `the ChatGPT sign-in refresh failed (gt_chatgpt_login.py ${code === null ? `ended by ${sig}` : `exit ${code}`})`));
    });
  });
}
function cgRefresh() { // one gt_chatgpt_login.py run at a time in this process: requests that need one meanwhile share it; a failed
  // run is answered again for CG_PAUSE_MS without a new run (no back-to-back retries against the issuer or a locked store)
  if (CG.failed && Date.now() < CG.failed.until) return Promise.reject(CG.failed.e);
  if (!CG.pending) {
    CG.pending = cgRun().then(t => { CG.failed = null; return t; }, e => { CG.failed = { e, until: Date.now() + CG_PAUSE_MS }; throw e; })
      .finally(() => { CG.pending = null; });
  }
  return CG.pending;
}
// -> the access token, or throws a plain reason. rejected: the token the endpoint just refused; then the answer is what the store or a
// refresh gives now (the caller asks again only when it differs). The near end is judged here; gt_chatgpt_login.py judges it again.
async function cgToken(P, rejected = null) {
  const rec = CG.rec && !rejected ? CG.rec : cgRead();
  if (!rec) throw new Error('not signed in with your ChatGPT plan: run gt_chatgpt_login.py login');
  if (!rejected && rec.expires_at - Date.now() / 1000 > 120) { CG.rec = rec; return rec.access_token; }
  CG.rec = null;
  const tok = await cgRefresh();
  try { const now = cgRead(); if (now && now.access_token === tok) CG.rec = now; } catch { } // kept only as the store holds it
  return tok;
}
function cgBody(o) { // what plan usage accepts: store false, stream true, none of the refused fields, instructions not a system item
  for (const k of CG_DROP) delete o[k];
  o.store = false; o.stream = true;
  if (typeof o.instructions !== 'string' || !o.instructions) o.instructions = 'You are a helpful assistant.';
  return o;
}
function cgStream(r) { // the SSE answer -> the completed response as plain JSON, so the one non-streaming path reads it
  let done = null, failed = '';
  for (const line of String(r.body).split('\n')) {
    if (!line.startsWith('data:')) continue;
    let ev; try { ev = JSON.parse(line.slice(5)); } catch { continue; }
    if ((ev.type === 'response.completed' || ev.type === 'response.incomplete') && ev.response) done = ev.response;
    else if (ev.type === 'response.failed') failed = ev.response?.error?.code || 'failed';
  }
  if (done) return { status: 200, body: JSON.stringify(done) };
  return { status: failed === 'subscription_sharing_usage_limit_exceeded' ? 429 : 502, body: '', code: failed || 'the stream ended without a completed response' };
}
const cgCode = (bodyText, code) => { let c = code; if (!c) { try { c = JSON.parse(bodyText)?.error?.code; } catch { } } return c; };
function cgWhy(status, bodyText, code) { // our own sentence for a refusal: only a documented code's plain text, never the upstream's words
  const c = cgCode(bodyText, code);
  if (typeof c === 'string' && Object.hasOwn(CG_PLAIN, c)) return CG_PLAIN[c];
  return status === 401 ? 'the ChatGPT sign-in was not accepted: run gt_chatgpt_login.py login' : status === 403 ? 'plan usage is not allowed here (policy or region)' : `the plan endpoint answered with status ${status}`;
}
const ROUTE = /^\/([a-z][a-z0-9-]{0,30})\/v1\/messages$/;

// ── The per-account usage ledger (gt core's gt_accounts.py reads it) ──
// One line per ChatGPT-plan call, in the shapes gt_accounts.line_for writes: counts only (never content, a token, a header or
// a key), a fixed field set, the status, whether it hit the plan's limit (a 429 or subscription_sharing_usage_limit_exceeded),
// tokens from the response's own usage (else estimated from lengths, marked estimated). Write-only (this file never reads
// it) and failure-silent: a ledger that cannot be written is skipped, never a reason a request fails. Never through a link or
// into a FIFO (O_NOFOLLOW|O_NONBLOCK), only a regular file of this user with one link, mode 600. At 256 KiB it is renamed to a
// new generation accounts.jsonl.<UTC ns>-<pid>-<random> (as gt_accounts.py does: a name no file has, so a rotation never lands on
// another file and two writers rotating at once lose nothing), and the oldest generations are removed once all of them pass 8 x
// 256 KiB.
const ACCT_CAP = 256 * 1024, ACCT_KEEP = 8;
const ACCT_GEN = /^accounts\.jsonl\.[0-9]{20}-[0-9]{1,10}-[0-9a-f]{8}$/;
const ACCT_NAME = /^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,63}$/, ACCT_LABEL = /^[A-Za-z0-9._-]{1,64}$/;
const acctName = v => typeof v === 'string' && ACCT_NAME.test(v) && !/[A-Za-z0-9]{20}/.test(v) ? v : 'other'; // never a key-shaped name
const acctCount = v => Number.isSafeInteger(v) && v >= 0 && v <= 1e9 ? v : null;
function acctOpen(f) {
  const C = fs.constants, fd = fs.openSync(f, C.O_WRONLY | C.O_CREAT | C.O_APPEND | (C.O_NOFOLLOW || 0) | (C.O_NONBLOCK || 0), 0o600);
  const st = fs.fstatSync(fd);
  if (st.isFile() && st.nlink === 1 && me(st)) return [fd, st]; // a hard link is another file's second name: never written
  fs.closeSync(fd); return [null, null];
}
function acctRotate(f) { // f -> a new generation name, then the oldest generations past ACCT_KEEP x ACCT_CAP bytes go
  const ns = BigInt(Date.now()) * 1000000n + process.hrtime.bigint() % 1000000n;
  try { fs.renameSync(f, `${f}.${ns.toString().padStart(20, '0')}-${process.pid}-${crypto.randomBytes(4).toString('hex')}`); } catch { return; }
  const dir = path.dirname(f), gens = [];
  for (const n of fs.readdirSync(dir).filter(x => ACCT_GEN.test(x)).sort()) { // oldest first: the UTC ns leads each name
    try { const s = fs.lstatSync(path.join(dir, n)); if (s.isFile() && me(s)) gens.push([n, s.size]); } catch { }
  }
  let total = gens.reduce((a, g) => a + g[1], 0);
  while (gens.length > 1 && total > ACCT_KEEP * ACCT_CAP) { const [n, z] = gens.shift(); try { fs.unlinkSync(path.join(dir, n)); } catch { } total -= z; }
}
function acctRecord(engine, model, status, usage, estimate, limit) {
  try {
    const dir = path.join(os.homedir(), '.claude', 'golden-thread', 'usage');
    fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
    const dst = fs.lstatSync(dir); if (!dst.isDirectory() || !me(dst)) return;
    const u = isObj(usage) ? usage : {};
    let i = acctCount(u.input_tokens), o = acctCount(u.output_tokens), est = false;
    if (status === 200 && (i === null || o === null)) { est = true; i = i ?? estimate[0]; o = o ?? estimate[1]; }
    const st0 = Number.isInteger(status) && status >= 0 && status <= 999 ? status : 0;
    const line = { time: new Date().toISOString().replace(/\.\d{3}Z$/, 'Z'), account: 'chatgpt-plan', engine: acctName(engine),
      model: acctName(model), input_tokens: acctCount(i) ?? 0, output_tokens: acctCount(o) ?? 0, estimated: est,
      status: st0, limit_hit: limit === true || st0 === 429, usd: null, source: 'translator' };
    for (const [k, v] of [['workflow', 'GT_WORKFLOW'], ['run', 'GT_RUN'], ['step', 'GT_STEP']]) {
      const x = SNAP.settings[v]; if (typeof x === 'string' && ACCT_LABEL.test(x) && !/[A-Za-z0-9]{20}/.test(x)) line[k] = x;
    }
    const f = path.join(dir, 'accounts.jsonl');
    let [fd, st] = acctOpen(f); if (fd === null) return;
    try {
      if (st.size >= ACCT_CAP) { // rotated only while the name is still this file (another writer may have rotated it
        // already); then the name is opened again and the line appended, whether or not the rename worked: a file is never emptied
        let now = null; try { now = fs.lstatSync(f); } catch { }
        if (now && now.ino === st.ino && now.dev === st.dev) { try { acctRotate(f); } catch { } }
        fs.closeSync(fd); fd = null; [fd, st] = acctOpen(f); if (fd === null) return;
      }
      try { fs.fchmodSync(fd, 0o600); } catch { }
      fs.writeSync(fd, JSON.stringify(line) + '\n');
    } finally { if (fd !== null) fs.closeSync(fd); }
  } catch { }
}

// ── Server ─────────────────────────────────────────────
function reply(res, status, type, message) {
  res.writeHead(status, { 'content-type': 'application/json' });
  res.end(JSON.stringify({ type: 'error', error: { type, message } }));
}
const sha = s => crypto.createHash('sha256').update(String(s)).digest();
function authorized(req, token) {
  const a = req.headers.authorization || '';
  const bearer = a.startsWith('Bearer ') ? a.slice(7) : '';
  return [req.headers['x-api-key'], bearer].some(v => v && crypto.timingSafeEqual(sha(v), sha(token)));
}

const deny = res => reply(res, 401, 'authentication_error', 'missing or wrong token'); // the one fixed 401
// auth(req) -> null (refused: one fixed 401 that names nothing) or { provider }: the one provider this token serves.
// routes (the daemon's): { '/hello': fn, ... } answered after the Host/Origin checks and before any bearer check; with
// routes, /health is one of them (a proof, never a bearer).
async function handle(req, res, auth, port, budget, routes) {
  const host = req.headers.host;
  if (req.headers.origin !== undefined || (host !== `127.0.0.1:${port}` && host !== `localhost:${port}`)) {
    return reply(res, 403, 'permission_error', 'refused: bad Host or an Origin header');
  }
  const url = new URL(req.url, `http://127.0.0.1:${port}`);
  if (routes && req.method === 'GET' && Object.hasOwn(routes, url.pathname)) return routes[url.pathname](req, res);
  const who = auth(req);
  if (!who) return deny(res);
  if (!routes && req.method === 'GET' && url.pathname === '/health') {
    res.writeHead(200, { 'content-type': 'application/json' });
    return res.end(JSON.stringify({ status: 'ok', proxy: 'gt-ai-translator', version: VERSION, provider: who.provider,
      usable: Object.hasOwn(PROVIDERS, who.provider) && !!usable(who.provider) }));
  }
  const m = ROUTE.exec(url.pathname);
  if (!m || !Object.hasOwn(PROVIDERS, m[1]) || req.method !== 'POST') return reply(res, 404, 'not_found_error', 'not handled');
  if (m[1] !== who.provider) return reply(res, 403, 'permission_error', 'this token serves another provider');
  if (!/^application\/json\b/.test(req.headers['content-type'] || '')) {
    return reply(res, 415, 'invalid_request_error', 'content-type must be application/json');
  }
  let counted = 0; // bytes of this body held against the body budget until its reservation
  const raw = await new Promise(resolve => {
    const chunks = []; let size = 0, done = false;
    const end = v => { if (!done) { done = true; resolve(v); } };
    req.on('data', c => {
      if (done) return;
      size += c.length;
      if (size > CAP) { req.pause(); return end(null); }
      if (!budget.body(c.length)) { req.pause(); return end('busy'); }
      counted += c.length; chunks.push(c);
    });
    req.on('end', () => end(Buffer.concat(chunks)));
    req.on('error', () => end(null));
    req.on('close', () => end(null)); // gone before the end (a timeout or a hang-up): nothing to read
  });
  budget.unbody(counted);
  if (raw === null || raw === 'busy') {
    res.setHeader('connection', 'close');
    res.on('finish', () => req.destroy());
    return raw === 'busy' ? reply(res, 503, 'overloaded_error', 'the translator is reading too many request bodies at once: try again later')
      : reply(res, 413, 'request_too_large', 'request body over 32 MiB');
  }
  // after the body: a slow sender holds no reservation; held until the answer is sent or the client has gone
  const hold = await budget.reserve(Math.max(RESERVE_MIN, RESERVE_FACTOR * raw.length), RESERVE_FACTOR * raw.length, res);
  if (!hold) return res.destroyed ? undefined : reply(res, 503, 'overloaded_error', 'the translator is busy: try again later');
  try { return await translate(req, res, raw, m, hold); } finally { hold.release(); }
}

// The memory budget of one process (see BUDGET above). reserve(n, spent, res) -> a hold { grow(k), release() } or null
// (it did not fit within QUEUE_WAIT_MS, or the client went while it waited). FIFO: a new request queues behind any
// waiter. A hold starts with `spent` of its n used by the request itself (8 times the body); grow(k) charges the answer
// to what is left of n first, then takes more from the budget, or answers false when the budget has no more.
function makeBudget() {
  let used = 0, bodies = 0;
  const queue = [];
  const hold = (n, spent) => {
    let held = n, done = false;
    return { grow: k => {
      if (done) return false;
      const extra = Math.max(0, spent + k - held);
      if (used + extra > BUDGET) return false;
      used += extra; held += extra; spent += k; return true;
    }, release: () => { if (!done) { done = true; used -= held; pump(); } } };
  };
  const pump = () => {
    while (queue.length && used + queue[0].n <= BUDGET) { const w = queue.shift(); w.settle(); used += w.n; w.resolve(hold(w.n, w.spent)); }
  };
  return {
    body: k => { if (bodies + k > BODY_BUDGET) return false; bodies += k; return true; },
    unbody: k => { bodies -= k; },
    reserve: (n, spent, res) => new Promise(resolve => {
      if (n > BUDGET) return resolve(null);
      if (!queue.length && used + n <= BUDGET) { used += n; return resolve(hold(n, spent)); }
      const w = { n, spent, resolve };
      const drop = () => { const i = queue.indexOf(w); if (i >= 0) { queue.splice(i, 1); w.settle(); resolve(null); pump(); } };
      const timer = setTimeout(drop, QUEUE_WAIT_MS);
      w.settle = () => { clearTimeout(timer); res.off('close', drop); };
      res.on('close', drop); // a waiter whose client has gone is dropped
      queue.push(w);
    }),
    state: () => ({ used, bodies, waiting: queue.length }),
  };
}

async function translate(req, res, raw, m, hold) {
  let body;
  try { body = JSON.parse(raw.toString()); } catch { }
  if (!body || typeof body !== 'object' || Array.isArray(body)) return reply(res, 400, 'invalid_request_error', 'the body must be a JSON object');
  const name = m[1], P = PROVIDERS[name];
  let S = SHAPES[P.shape];
  const given = String(body.model || ''), cut = given.lastIndexOf('['); // the length cap comes before any other work on it
  if (given.length > 128) return reply(res, 400, 'invalid_request_error', 'the model name is longer than 128 characters');
  const model = given.endsWith(']') && cut >= 0 ? given.slice(0, cut) : given; // a Claude Code suffix such as [1m]
  if (CLAUDE_NAME.test(model) || ROUTER_MODEL.test(model)) {
    return reply(res, 400, 'invalid_request_error', `model ${q(model)} is refused: claude and router models never go through the translator (use Claude Code without it)`);
  }
  const L = P.llm.find(l => l.api === 'responses' && l.owned(model)) || P.llm.find(l => l.owned(model)); // a Codex entry is the more specific one
  const key = `${name}\u0000${model}`, base = SHAPES[P.shape];
  S = (LEARNED.get(key) || (L && L.api)) === 'responses' ? { ...base, ...RESPONSES } : base; // what this process has learned of a model, else its entry
  if (!L) return reply(res, 400, 'invalid_request_error', `model ${q(model)} is not a model of the ${name} provider (${name} serves ${P.llm.flatMap(l => l.serves).join(', ')}): start a new session with run and the provider that serves it, or use gt-farm`);
  if (!P.tokenSource && !usable(name)) return reply(res, 400, 'invalid_request_error', `${P.keyVar} is in no key store`);
  const headers = { ...P.headers };
  if (P.keyVar) headers[P.auth.header] = (P.auth.scheme && P.auth.scheme + ' ') + keyOf(name);
  if (P.tokenSource) { // the ChatGPT plan's access token (refreshed by gt_chatgpt_login.py when it ends soon)
    try { headers[P.auth.header] = 'Bearer ' + await cgToken(P); } catch (e) { return reply(res, 401, 'authentication_error', e.message); }
  }
  const nt = Array.isArray(body.tools) ? body.tools.length : 0, nm = Array.isArray(body.messages) ? body.messages.length : 0;
  const build = (shape, isResp) => { // the upstream URL and body for one wire format
    const o = { ...(isResp ? {} : P.body), ...shape.to(body, model, L, name) };
    if (P.ignore) o.provider = { data_collection: 'deny', ignore: [...P.ignore] }; // written whole, over anything else
    return [P.base + shape.path(model), P.tokenSource ? cgBody(o) : o];
  };
  const outside = refuseRequest(body);
  if (outside) return reply(res, 400, 'invalid_request_error', outside);
  const capped = capTools(body, L.tools);
  if (capped.refused) { console.error(`[${name}] ${capped.refused}`); return reply(res, 400, 'invalid_request_error', capped.refused); }
  if (capped.dropped.length) console.error(`[${name}] ${capped.dropped.length} tools dropped by the ${L.tools}-tool cap: ${capped.dropped.slice(0, SHOWN_TOOLS).map(q).join(', ')}`);
  let url2, out;
  try { strip(body, [...new Set([...L.strip, 'document'])]); [url2, out] = build(S, S !== base); } catch (e) {
    return reply(res, 400, 'invalid_request_error', e instanceof TypeError ? 'the request holds a block this translator cannot read' : e.message);
  }
  console.error(`[${name}] ${q(model)} stream=${!!body.stream} tools=${nt} msgs=${nm}`);
  const failure = e => {
    const why = e.message === 'too large' ? `the ${name} upstream answer was over 32 MiB`
      : e.message === 'budget' ? `the ${name} upstream answer did not fit the translator's memory budget: try again later`
      : e.message === 'timeout' ? `the ${name} upstream gave no answer within ${TIMEOUT_MS / 1000} seconds`
      : e.message === 'proxy' ? `the ${name} upstream could not be reached through the upstream proxy`
      : e.message === 'no list' ? `the translator sends nothing to openrouter.ai without the blocked-provider list`
      : `the ${name} upstream could not be reached`;
    console.error(`[${name}] ${why}`);
    if (P.tokenSource) acctRecord(name, model, 0, null, [0, 0], false);
    return reply(res, 502, 'api_error', why);
  };
  let r;
  try { r = await fetchUpstream(P, url2, headers, JSON.stringify(out), res, hold); } catch (e) { return failure(e); }
  if (P.tokenSource && r.status === 401) { // the access token aged or was replaced: ask once more, only with a different token
    const sent = headers[P.auth.header].slice(7);
    let tok2;
    try { tok2 = await cgToken(P, sent); } catch (e) { return reply(res, 401, 'authentication_error', e.message); }
    if (tok2 !== sent) {
      headers[P.auth.header] = 'Bearer ' + tok2;
      try { r = await fetchUpstream(P, url2, headers, JSON.stringify(out), res, hold); } catch (e) { return failure(e); }
    }
  }
  if (P.tokenSource && r.status === 200) r = cgStream(r);
  // A model the name rules sent to chat completions may be one only the Responses API serves: when this provider declares
  // that API and the chat call was refused as a bad request, ask once on /responses, and remember the answer for this process.
  if ((r.status === 400 || r.status === 404) && S === base && base.tokenParam && P.llm.some(l => l.api === 'responses')) {
    const alt = { ...base, ...RESPONSES };
    let u3, o3;
    try { [u3, o3] = build(alt, true); } catch { u3 = null; }
    if (u3) {
      let r3 = null;
      try { r3 = await fetchUpstream(P, u3, headers, JSON.stringify(o3), res, hold); } catch (e) { if (e.message === 'timeout') return failure(e); }
      if (r3 && r3.status === 200) { LEARNED.set(key, 'responses'); console.error(`[${name}] ${q(model)} is served by the responses API`); r = r3; S = alt; }
    }
  }
  if (r.status !== 200) {
    if (P.tokenSource) acctRecord(name, model, r.status, null, [0, 0], cgCode(r.body, r.code) === 'subscription_sharing_usage_limit_exceeded');
    // our own text only: the upstream's text is never passed on or logged
    const client = r.status >= 400 && r.status < 500;
    const why = P.tokenSource ? cgWhy(r.status, r.body, r.code) : `the ${name} upstream answered with status ${r.status}`
      + (r.status === 401 || r.status === 403 ? `: check the ${P.keyVar} key in its key store` : '');
    console.error(`[${name}] ${why}`);
    // OpenRouter's answers when no host may serve the request: said in our words, as a 400 shown at once and not retried
    if (P.ignore && (r.status === 404 || r.status === 503)) {
      return reply(res, 400, 'invalid_request_error', `${why}: most likely no OpenRouter host for this model passes both rules every request carries, no data collection (provider.data_collection deny) and the blocked-provider list (provider.ignore). Pick another model, or check the model name`);
    }
    if (r.status === 429) return reply(res, 429, 'rate_limit_error', why); // a provider's limit: the client backs off, not "bad request"
    return reply(res, client ? 400 : 502, client ? 'invalid_request_error' : 'api_error', why);
  }
  let parsed = null, done = null;
  try { done = JSON.parse(r.body); parsed = S.from(done, L); } catch { }
  // a call the session gets names a tool this turn allowed (those sent, after the cap, narrowed by tool_choice) and
  // carries an object
  const sent = L.tools && Array.isArray(body.tools) ? body.tools.map(t => t?.name) : [], tc = body.tool_choice;
  const allowed = new Set(tc?.type === 'none' ? [] : tc?.type === 'tool' ? sent.filter(n => n === tc.name) : sent);
  if (parsed && !parsed.content.every(b => b.type !== 'tool_use' || (allowed.has(b.name) && isObj(b.input ?? {})))) parsed = null;
  if (P.tokenSource) acctRecord(name, model, 200, isObj(done) ? done.usage : null, [Math.ceil(JSON.stringify(out).length / 4), Math.ceil(String(r.body).length / 4)], false);
  if (!parsed) {
    const why = `the ${name} upstream answer had an unexpected shape`; // our text only, as above
    console.error(`[${name}] ${why}`);
    return reply(res, 502, 'api_error', why);
  }
  const a = anthropic(parsed, body.model);
  parsed.content.forEach((b, i) => { if (b.sig) sigKeep(name, a.content[i].id, b.sig); }); // thought signatures, by fresh id
  let answer;
  try { answer = body.stream ? streamOf(a) : JSON.stringify(a); } catch { } // built before the 200: a failure is still a 502
  if (typeof answer !== 'string' || Buffer.byteLength(answer) > ANSWER_CAP) {
    return reply(res, 502, 'api_error', `the ${name} upstream answer had an unexpected shape`);
  }
  if (hold && !hold.grow(2 * Buffer.byteLength(answer))) { // the built answer, and its copy in the socket's buffer
    return reply(res, 502, 'api_error', `the ${name} upstream answer did not fit the translator's memory budget: try again later`);
  }
  res.writeHead(200, body.stream ? { 'content-type': 'text/event-stream', 'cache-control': 'no-cache' } : { 'content-type': 'application/json' });
  res.end(answer);
}

// The one server, with every cap, for `run` and the daemon: a connection that has not sent its headers (and so the
// token) within 10 s is cut, a whole request within 30 s, at most MAX_CONNECTIONS open, memory within the budget.
function makeServer(auth, routes) {
  const budget = makeBudget();
  const server = http.createServer({ headersTimeout: 10000, requestTimeout: 30000, connectionsCheckingInterval: 1000 }, (req, res) => {
    handle(req, res, auth, server.address().port, budget, routes).catch(() => { if (!res.headersSent) reply(res, 500, 'api_error', 'internal error'); else res.end(); });
  });
  server.maxConnections = MAX_CONNECTIONS;
  return server;
}

// ── Session settings files ─────────────────────────────
// Claude Code lays a settings file's `env` block over the environment it was started with, so a settings file could
// send the session (and its token) to another URL, swap its auth, or route it through a proxy: `run` refuses to start
// while any settings file Claude Code may read, or any `--settings` value in the child's argv (a file or inline JSON,
// also after /usr/bin/env), sets one of these. Names are printed, values never.
const MANAGED_SETTINGS = { darwin: '/Library/Application Support/ClaudeCode/managed-settings.json',
  linux: '/etc/claude-code/managed-settings.json', win32: 'C:\\Program Files\\ClaudeCode\\managed-settings.json' }[process.platform];
// CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS too: the translator sets it to 1 (unknown model ids would get betas the
// upstream refuses), so a settings file must not turn it off (kept from the frozen tree's list)
const MANAGED_VAR = /^(ANTHROPIC_\w*|CLAUDE_CODE_USE_\w*|CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS|CLAUDE_CONFIG_DIR|(HTTPS?|ALL|NO)_PROXY)$/i;
const MANAGED_KEY = ['apiKeyHelper']; // a top-level setting that replaces the session's auth
const USER_SETTINGS = path.join(os.homedir(), '.claude', 'settings.json');
function settingsFiles(cwd) { // the user's, every project folder from cwd up to the root, then the managed file
  const out = [USER_SETTINGS, path.join(os.homedir(), '.claude', 'settings.local.json')];
  for (let d = path.resolve(cwd); ; d = path.dirname(d)) {
    out.push(path.join(d, '.claude', 'settings.json'), path.join(d, '.claude', 'settings.local.json'));
    if (path.dirname(d) === d) break;
  }
  if (MANAGED_SETTINGS) out.push(MANAGED_SETTINGS);
  return [...new Set(out)];
}
function readSettings(file) { // undefined when there is no file; a throw when there is one that cannot be checked
  const C = fs.constants; let fd;
  try { fd = fs.openSync(file, C.O_RDONLY | (C.O_NONBLOCK || 0)); } catch (e) {
    if (e.code === 'ENOENT' || e.code === 'ENOTDIR') return undefined;
    throw new Error('cannot be read, so it cannot be checked');
  }
  try {
    const st = fs.fstatSync(fd);
    must(st.isFile() && st.size <= 4 * 1024 * 1024, 'is not a regular file of at most 4 MiB, so it cannot be checked');
    let v; try { v = JSON.parse(fs.readFileSync(fd, 'utf8')); } catch { throw new Error('is not valid JSON, so it cannot be checked'); }
    return v;
  } finally { fs.closeSync(fd); }
}
function overridesOf(v) {
  if (!isObj(v)) return ['is not a JSON object, so it cannot be checked'];
  const why = MANAGED_KEY.filter(k => Object.hasOwn(v, k)).map(k => `sets ${q(k)}`);
  if (isObj(v.env)) for (const k of Object.keys(v.env)) if (MANAGED_VAR.test(k)) why.push(`env sets ${q(k)}`);
  return why;
}
function overrides(file) {
  const v = readSettings(file);
  return v === undefined ? [] : overridesOf(v);
}
// Each `--settings X` / `--settings=X` anywhere in the child's argv: X is inline JSON (it starts with "{") or a file,
// relative to cwd. A file that is not there cannot be checked, so it blocks too. -> [[what, why], ...]
function argvOverrides(argv, cwd) {
  const out = [];
  // an `env` in the child's argv: a NAME=VALUE it sets is laid over the session's own settings, -C moves it to a folder
  // whose project settings were not checked, -S hides words from this scan: all refused (names only)
  let envAt = -1;
  for (let i = 0; i < argv.length; i++) {
    const a = String(argv[i]);
    if (/(^|[\\/])env$/.test(a)) envAt = i;
    const nv = /^([A-Za-z_][A-Za-z0-9_]*)=/.exec(a);
    if (nv && MANAGED_VAR.test(nv[1])) { out.push([`argv ${q(nv[1] + '=')}`, 'sets a session variable for the child']); continue; }
    // after an env: -C/-S (also attached: -C/dir, -SNAME=x, -iC...) move the folder or hide words; -i/-u and their long
    // forms run the child without the translator's settings (-u ANTHROPIC_BASE_URL)
    if (envAt >= 0 && i > envAt && (/^-[a-zA-Z0-9]*[CSiu]/.test(a) || /^--(chdir|split-string|unset|ignore-environment)(=|$)/.test(a) || a === '-')) {
      out.push([`argv env ${q(a.replace(/^(--?[a-zA-Z-]*?)(=.*|[^a-zA-Z-].*)?$/, '$1').slice(0, 24))}`, 'changes the folder, splits words or drops the session\'s settings, so the child\'s settings cannot be checked']); continue;
    }
    const x = a === '--settings' ? argv[++i] : a.startsWith('--settings=') ? a.slice(11) : undefined;
    if (x === undefined && a !== '--settings') continue;
    const s = String(x ?? '');
    if (s.trim().startsWith('{')) {
      let v; try { v = JSON.parse(s); } catch { out.push(['--settings (inline JSON)', 'is not valid JSON, so it cannot be checked']); continue; }
      for (const why of overridesOf(v)) out.push(['--settings (inline JSON)', why]);
      continue;
    }
    const f = path.resolve(cwd, s);
    try {
      const v = s ? readSettings(f) : undefined;
      if (v === undefined) out.push([`--settings ${q(f)}`, 'is not there, so it cannot be checked']);
      else for (const why of overridesOf(v)) out.push([`--settings ${q(f)}`, why]);
    } catch (e) { out.push([`--settings ${q(f)}`, e.message]); }
  }
  return out;
}
// What Claude Code's /model saves: its pick goes to `model` in the user's settings.json, where a later session without
// the translator would send that name to Anthropic. The value is compared before and after; a change is reported.
function userModel() {
  try { const v = readSettings(USER_SETTINGS); return isObj(v) && Object.hasOwn(v, 'model') ? JSON.stringify(v.model) : undefined; } catch { return undefined; }
}
function startChecks(cmd) { // -> why `run` refuses to start the child (names, never values)
  const blocked = [];
  for (const f of settingsFiles(process.cwd())) {
    try { for (const why of overrides(f)) blocked.push(`${q(f)} ${why}`); } catch (e) { blocked.push(`${q(f)} ${e.message}`); }
  }
  for (const [what, why] of argvOverrides(cmd, process.cwd())) blocked.push(`${what} ${why}`);
  return blocked;
}

// ── run: one proxy for one session ─────────────────────
const cannotRun = e => e.code === 'ENOENT' ? 127 : 126; // no such command, else one that cannot run (as a shell says it)
// Its own ephemeral port, a token that lives in memory only (no file) and serves this one provider, the provider key
// stays here, no idle exit: it ends when the child ends. The child gets only the CHILD_ENV snapshot plus the settings
// for its provider: no key, no other variable of ours.
async function run(name, cmd) {
  if (!usable(name)) { console.error(PROVIDERS[name].tokenSource ? `not signed in with your ChatGPT plan: run gt_chatgpt_login.py login; ${name} requests would be refused` : `${PROVIDERS[name].keyVar} is in no key store; ${name} requests would be refused`); process.exit(1); }
  for (const [f, why] of REFUSED_T) console.error(`template ${q(f)} refused: ${why}`);
  const blocked = startChecks(cmd);
  if (blocked.length) {
    console.error(`refusing to start: Claude Code would let these settings override what the translator sets for the session (remove them, or run without the translator):\n  ${blocked.join('\n  ')}`);
    process.exit(1);
  }
  console.error(`provider ${name}: ${PROVIDERS[name].host}`);
  const token = crypto.randomBytes(32).toString('hex');
  const server = makeServer(req => authorized(req, token) ? { provider: name } : null);
  server.maxConnections = RUN_CONNECTIONS;
  server.on('error', e => { console.error(e.message); process.exit(1); });
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const env = { ...SNAP.child, ...settingsEnv(name, server.address().port, token) };
  const model = userModel();
  const child = spawn(cmd[0], cmd.slice(1), { env, stdio: 'inherit' });
  child.on('error', e => { console.error(`cannot run ${q(cmd[0])}: ${e.code || e.message}`); server.close(); process.exit(cannotRun(e)); });
  for (const sig of ['SIGINT', 'SIGTERM', 'SIGHUP']) process.on(sig, () => child.kill(sig));
  child.on('exit', (code, sig) => {
    server.close(); server.closeAllConnections();
    const now = userModel();
    if (now !== model) console.error(`warning: "model" in ${q(USER_SETTINGS)} changed during the session from ${model ?? '(unset)'} to ${now ?? '(unset)'} (Claude Code's /model saves its pick there); a session without the translator would ask Anthropic for that model: set it back with /model`);
    process.exit(code ?? 128 + (os.constants.signals[sig] || 0));
  });
}

// Claude Code assumes 1M tokens for a model it does not know, so it would compact far too late. The ChatGPT plan's /models
// reports each model's real `context_window` (read 2026-11-21 through the signed-in route: 500000 for the three models
// below, 272000 for every other listed model). Auto-compact is set to that window; an unlisted model gets the lower value.
const CHATGPT_WINDOWS = { 'gpt-6.2-sol': 500000, 'gpt-6.1-terra': 500000, 'gpt-6.1-sol': 500000 };
const CHATGPT_WINDOW_DEFAULT = 272000;
function compactWindow(name, m) {
  if (PROVIDERS[name].tokenSource !== 'chatgpt-plan') return {};
  return { CLAUDE_CODE_AUTO_COMPACT_WINDOW: String(CHATGPT_WINDOWS[m] || CHATGPT_WINDOW_DEFAULT) };
}

function settingsEnv(name, port, token) {
  const { model: m, aliases: a } = PROVIDERS[name];
  return { ANTHROPIC_BASE_URL: `http://127.0.0.1:${port}/${name}`, ANTHROPIC_AUTH_TOKEN: token,
    ANTHROPIC_MODEL: m, ANTHROPIC_DEFAULT_OPUS_MODEL: a.opus || m, ANTHROPIC_DEFAULT_SONNET_MODEL: a.sonnet || m, ANTHROPIC_DEFAULT_HAIKU_MODEL: a.haiku || m,
    CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS: '1', ...compactWindow(name, m) };
}

// Every configuration read, template load and key read happens here, after cleanStart: none at the top of this file.
// keys: false for `session` and the management commands (only the daemon and `run` hold a key). The daemon takes its
// settings from daemon.json alone: GT_AI_* variables are honoured by `session` and `run` only.
const RUN_ONLY = new Set(); // providers named at start, taken out of every mode but `run`
function prepare(pick, { keys = true, daemon = false, flags = null } = {}) {
  SAYS = true;
  if (daemon) SNAP.settings = {};
  try { CONFIG = readConfig(); } catch (e) { console.error(`gt-ai-translator: ${e.message}`); process.exit(1); }
  const t = SNAP.settings.GT_AI_UPSTREAM_TIMEOUT_SECONDS;
  TIMEOUT_MS = t !== undefined ? seconds(t, 'GT_AI_UPSTREAM_TIMEOUT_SECONDS', 600, 5) : CONFIG.upstream_timeout_seconds * 1000;
  const err = loadTemplates();
  if (err) { console.error(`gt-ai-translator: ${err}`); process.exit(1); }
  if (!flags) for (const [k, P] of Object.entries(PROVIDERS)) if (P.atRun) { RUN_ONLY.add(k); delete PROVIDERS[k]; }
  const want = pick(Object.keys(PROVIDERS));
  if (flags) for (const nm of want) { try { nameAtStart(nm, flags); } catch (e) { console.error(`gt-ai-translator: ${e.message}`); process.exit(1); } }
  if (keys) readKeys(want);
  applyModels(want.filter(x => Object.hasOwn(PROVIDERS, x)));
}
function readKeys(want) { // at start, and again on the daemon's reload (SIGHUP): never at any other time
  loadKeys(want);
  if (CONFIG.upstream_proxy && want.length) { // optional: a proxy may need no credential
    const pa = loadKey('GT_AI_UPSTREAM_PROXY_AUTH', true);
    PROXY_AUTH = pa ? 'Basic ' + Buffer.from(pa, 'latin1').toString('base64') : '';
  }
}

// ── Clients: clients.json and the daemon's table ───────
// clients.json (mode 600 in the mode-700 config folder, at most 64 KiB and 64 rows) holds one row per session: an id,
// the sha256 of its token (never the token), its provider and when it was made or last re-stamped (epoch seconds; a
// live session re-stamps it every 12 h). Only `session`, `clients revoke` and `daemon status` write it, under the
// clients.lock mutex (takeLock: a file naming its holder's pid and start time; taken over only from a dead holder), a new
// file then a rename; every writer prunes rows over 48 h old, which only a dead session's row can be. The daemon only
// reads it.
const CLIENTS_FILE = path.join(DIR, 'clients.json'), CLIENTS_LOCK = path.join(DIR, 'clients.lock');
const CLIENT_ID = /^c_[0-9a-f]{16}$/, H64 = /^[0-9a-f]{64}$/, H32 = /^[0-9a-f]{32}$/;
const hmac = (key, s) => crypto.createHmac('sha256', key).update(s).digest('hex');
const sameStr = (a, b) => typeof a === 'string' && typeof b === 'string' && a.length === b.length
  && crypto.timingSafeEqual(Buffer.from(a, 'latin1'), Buffer.from(b, 'latin1'));
const sleepSync = ms => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);
const sleep = ms => new Promise(r => setTimeout(r, ms));
function readClients() { // -> the rows ([] when there is no file); a throw naming the file when it must not be used
  if (!fs.lstatSync(CLIENTS_FILE, { throwIfNoEntry: false })) return [];
  folder(DIR, 0o077);
  const [fd, st] = openOwn(CLIENTS_FILE, fs.constants.O_RDONLY);
  let v;
  try {
    must(!(st.mode & 0o077) && st.size <= CLIENTS_MAX_BYTES, `${q(CLIENTS_FILE)} must be mode 600 and at most 64 KiB`);
    try { v = JSON.parse(fs.readFileSync(fd, 'utf8')); } catch { throw new Error(`${q(CLIENTS_FILE)} is not valid JSON`); }
  } finally { fs.closeSync(fd); }
  must(isObj(v) && Object.keys(v).length === 2 && v.v === 1 && Array.isArray(v.clients) && v.clients.length <= MAX_ROWS,
    `${q(CLIENTS_FILE)} is not a clients file of at most ${MAX_ROWS} rows`);
  const ids = new Set();
  for (const r of v.clients) {
    must(isObj(r) && Object.keys(r).length === 4 && typeof r.id === 'string' && CLIENT_ID.test(r.id) && !ids.has(r.id)
      && typeof r.h === 'string' && H64.test(r.h) && typeof r.provider === 'string' && /^[a-z][a-z0-9-]{0,30}$/.test(r.provider)
      && Number.isInteger(r.created) && r.created > 0, `${q(CLIENTS_FILE)} holds a row of the wrong shape`);
    ids.add(r.id);
  }
  return v.clients;
}
function ensureDir() { // the config folder: made mode 700 when it is missing, else it must be this user's and mode 700
  if (!fs.lstatSync(DIR, { throwIfNoEntry: false })) fs.mkdirSync(DIR, { recursive: true, mode: 0o700 });
  folder(DIR, 0o077);
}
// clients.lock: a file made whole by link() (so it always names its holder), holding {v, pid, start, n}: this process's
// pid, its start time as ps prints it ('' where ps cannot tell, e.g. Windows) and a random n. Its holder removes it.
// Another writer takes it over only when the holder is dead: its pid is gone, or alive with another start time (a reused
// pid). How old the file is never decides, so a writer that is merely slow (or stopped) keeps its lock. The takeover is
// made once per dead holder: under a marker named for that holder's exact lock (mkdir: only one process makes it), the
// lock is read again and removed only if it is still that holder's. Nobody else ever removes a dead holder's lock, so
// two writers never both get in. A marker is kept REAP_KEEP_MS (a writer stalled longer than that with a stale view
// still reads the lock again under the marker), then pruned.
// Residual: a writer that crashes inside the takeover itself (after the marker, before the removal) leaves the lock to
// its marker's expiry: an hour of "held by another writer", never two writers.
let MY_START = null, MY_N = null;
// -> the OS's start time of pid as ps prints it, or '' when it cannot be told. ps runs with LC_ALL=C and TZ=UTC: it
// prints lstart in the caller's zone and language, and two writers in different ones (a launchd job in C, a German
// terminal, TZ=Asia/Tokyo) must print the same start for the same process (review K1).
function startOf(pid) {
  const ps = PS();
  if (!ps || WIN) return '';
  try {
    return execFileSync(ps, ['-o', 'lstart=', '-p', String(pid)], { encoding: 'latin1', timeout: 10000, stdio: ['ignore', 'pipe', 'ignore'],
      env: { PATH: '/usr/bin:/bin', LC_ALL: 'C', TZ: 'UTC' } }).trim();
  } catch { return ''; }
}
const pidAlive = p => { try { process.kill(p, 0); return true; } catch (e) { return e.code === 'EPERM'; } };
function lockOwner() { // -> null (no lock), { raw, pid, start } (a lock file of ours), or a throw naming the file
  const C = fs.constants, bad = () => new Error(`${q(CLIENTS_LOCK)} is not a clients.json lock of this user's (remove it by hand when no writer runs)`);
  let fd, raw;
  try { fd = fs.openSync(CLIENTS_LOCK, C.O_RDONLY | (C.O_NOFOLLOW || 0) | (C.O_NONBLOCK || 0)); } catch (e) {
    if (e.code === 'ENOENT') return null;        // released in between
    throw bad();
  }
  try {
    const st = fs.fstatSync(fd);                 // nlink 2 for an instant: takeLock links its whole temp file, then unlinks it
    if (!st.isFile() || !me(st) || st.nlink > 2 || st.size > 1024) throw bad();
    raw = fs.readFileSync(fd, 'latin1');
  } finally { fs.closeSync(fd); }
  let v = null; try { v = JSON.parse(raw); } catch { }
  must(isObj(v) && Object.keys(v).sort().join() === 'n,pid,start,v' && v.v === 1 && Number.isInteger(v.pid) && v.pid > 0
    && typeof v.start === 'string' && v.start.length <= 64 && typeof v.n === 'string' && H32.test(v.n),
    `${q(CLIENTS_LOCK)} is not a clients.json lock (remove it by hand when no writer runs)`);
  return { raw, pid: v.pid, start: v.start };
}
function holderDead(o) { // the pid is gone, or it is alive with another start time (a reused pid)
  if (!pidAlive(o.pid)) return true;
  if (!o.start) return false;
  const now = startOf(o.pid);
  return !!now && now !== o.start;
}
function pruneReapers() {
  let names = []; try { names = fs.readdirSync(DIR); } catch { }
  for (const n of names) {
    if (!/^clients\.lock\.reap-[0-9a-f]{32}$/.test(n)) continue;
    const st = fs.lstatSync(path.join(DIR, n), { throwIfNoEntry: false });
    if (st && st.isDirectory() && Date.now() - st.mtimeMs > REAP_KEEP_MS) { try { fs.rmdirSync(path.join(DIR, n)); } catch { } }
  }
}
function reap(o) { // take over a dead holder's lock, once: -> nothing (the caller tries to take the lock again)
  const mark = `${CLIENTS_LOCK}.reap-${crypto.createHash('sha256').update(o.raw).digest('hex').slice(0, 32)}`;
  try { fs.mkdirSync(mark, { mode: 0o700 }); } catch (e) { if (e.code === 'EEXIST') return; throw new Error(`${q(mark)} cannot be made`); }
  const again = lockOwner();                     // under the marker: removed only if it is still that dead holder's
  if (again && again.raw === o.raw) fs.unlinkSync(CLIENTS_LOCK);
}
function takeLock() { // -> true when this process now holds clients.lock, false when another holder has it
  if (MY_START === null) MY_START = startOf(process.pid);
  const tmp = `${CLIENTS_LOCK}.${process.pid}.${crypto.randomBytes(4).toString('hex')}.tmp`, C = fs.constants;
  const fd = fs.openSync(tmp, C.O_WRONLY | C.O_CREAT | C.O_EXCL | (C.O_NOFOLLOW || 0), 0o600);
  MY_N = crypto.randomBytes(16).toString('hex');
  try { fs.writeSync(fd, JSON.stringify({ v: 1, pid: process.pid, start: MY_START, n: MY_N })); } finally { fs.closeSync(fd); }
  try { fs.linkSync(tmp, CLIENTS_LOCK); return true; } catch (e) {
    if (e.code === 'EEXIST') return false;
    throw new Error(`${q(CLIENTS_LOCK)} cannot be made`);
  } finally { try { fs.unlinkSync(tmp); } catch { } }
}
// fn(rows) -> the rows to write (undefined: as they are, pruned). Refuses, naming the file, when clients.json is a link,
// another user's, the wrong mode, corrupt or full, or when a live writer holds the lock for 10 s.
function withClients(fn) {
  ensureDir();
  pruneReapers();
  let got = false;
  const judged = new Map();                      // a lock's raw text -> dead or not (ps is asked once per holder)
  for (let i = 0; i < 400 && !got; i++) {
    if (takeLock()) { got = true; break; }
    const o = lockOwner();
    if (!o) continue;                            // released in between: try again at once
    if (!judged.has(o.raw)) judged.set(o.raw, holderDead(o));
    if (judged.get(o.raw)) { reap(o); continue; }
    sleepSync(25);
  }
  must(got, `${q(CLIENTS_LOCK)} is held by another writer`);
  let tmp = null;
  try {
    const now = Date.now(), rows = readClients().filter(r => now - r.created * 1000 < ROW_TTL_MS);
    const next = fn(rows), out = next === undefined ? rows : next;
    must(out.length <= MAX_ROWS, `${q(CLIENTS_FILE)} is full (${MAX_ROWS} sessions): end one, or run node proxy.js clients revoke --all`);
    tmp = `${CLIENTS_FILE}.${process.pid}.${crypto.randomBytes(4).toString('hex')}.tmp`;
    const C = fs.constants, fd = fs.openSync(tmp, C.O_WRONLY | C.O_CREAT | C.O_EXCL | (C.O_NOFOLLOW || 0), 0o600);
    try { fs.writeSync(fd, JSON.stringify({ v: 1, clients: out })); fs.fsyncSync(fd); } finally { fs.closeSync(fd); }
    fs.renameSync(tmp, CLIENTS_FILE); tmp = null;
    return out;
  } finally {
    if (tmp) { try { fs.unlinkSync(tmp); } catch { } }
    try { const o = lockOwner(); if (o && JSON.parse(o.raw).n === MY_N) fs.unlinkSync(CLIENTS_LOCK); } catch { }
  }
}
function mintRow(provider) { // a session's token (memory and the child only), its id, h = sha256(token) and its row
  const token = crypto.randomBytes(32).toString('hex'), id = 'c_' + crypto.randomBytes(8).toString('hex');
  const h = crypto.createHash('sha256').update(token).digest();
  return { token, id, h, row: { id, h: h.toString('hex'), provider, created: Math.floor(Date.now() / 1000) } };
}
// The daemon's view of clients.json, re-read when its inode, size or mtime changes: looked at (a stat) every second and
// on every miss, and read again only when it changed, so a revoke reaches the daemon within a second (a revoked row's
// lease is cut) and a new session's row is seen at its first hello. A bearer is accepted only for a known row (stamped
// under 48 h ago: a live launcher re-stamps it every 12 h; not dropped) whose lease is connected, or, for the first GRACE_MS after the start, a row that was in the
// file at the start (launchers reconnecting after a restart; a row first seen later needs its lease); when the grace
// ends every such row without a lease is dropped for good. A file that must not be used: no token at all, one log line.
function clientTable() {
  let rows = new Map(), byHash = new Map(), sig = null, bad = false, graceOver = false;
  const dead = new Set(), leases = new Map(), graced = new Set();
  function load() {
    let st = null; try { st = fs.lstatSync(CLIENTS_FILE, { throwIfNoEntry: false }); } catch { }
    const s = st ? [st.ino, st.size, st.mtimeMs, st.mode, st.nlink, st.uid].join(':') : '-';
    if (s === sig) return;
    sig = s;
    let list = [];
    try { list = readClients(); if (bad) console.error('clients.json can be used again'); bad = false; } catch (e) {
      if (!bad) console.error(`${e.message}: no client token is accepted until it is fixed`);
      bad = true; list = [];
    }
    rows = new Map(list.map(r => [r.id, { id: r.id, h: Buffer.from(r.h, 'hex'), provider: r.provider, created: r.created * 1000 }]));
    byHash = new Map(list.map(r => [r.h, r.id]));
    for (const [id, res] of leases) if (!rows.has(id)) res.destroy(); // a revoked session's lease ends: its token is dead
  }
  const known = id => { const r = rows.get(id); return r && Date.now() - r.created < ROW_TTL_MS && !dead.has(id) ? r : null; };
  load();
  for (const id of rows.keys()) graced.add(id);
  setInterval(load, 1000).unref();
  setTimeout(() => { graceOver = true; for (const id of graced) if (!leases.has(id)) dead.add(id); graced.clear(); }, GRACE_MS).unref();
  return {
    leases,
    row: id => known(id) || (load(), known(id)),
    bearer(req) { // -> { provider } for a live session's token, else null
      const a = req.headers.authorization || '', v = a.startsWith('Bearer ') ? a.slice(7) : req.headers['x-api-key'];
      if (typeof v !== 'string' || !v || v.length > 512) return null;
      const hx = crypto.createHash('sha256').update(v).digest('hex');
      if (!byHash.has(hx)) load();
      const id = byHash.get(hx), r = id && known(id);
      return r && (leases.has(id) || (!graceOver && graced.has(id))) ? { provider: r.provider } : null;
    },
  };
}

// ── Hello, lease, health: the daemon proves itself first; the token is never sent ──
// hello: the client sends its id and Nc; the daemon answers a fresh Nd (single use, 30 s, at most 256 outstanding),
// `boot` (random per start) and proof = HMAC(h, d|boot|Nc|Nd|port); an unknown id gets the one fixed 401. lease and
// health then carry HMAC(h, <kind>|boot|Nd|Nc), which consumes Nd. One lease per session (a second: 409), at most
// MAX_LEASES (then 503); it beats one byte every 30 s and the token is live while it is connected.
let BOOT = '';
function daemonRoutes(T, portOf) {
  const nonces = new Map();
  const json = (res, v) => { res.writeHead(200, { 'content-type': 'application/json', 'cache-control': 'no-store' }); res.end(JSON.stringify(v)); };
  const consume = (req, kind) => {
    const id = req.headers['x-gt-client'], nd = req.headers['x-gt-nd'], mac = req.headers['x-gt-mac'];
    if (typeof nd !== 'string' || !H32.test(nd)) return null;
    const n = nonces.get(nd);
    nonces.delete(nd); // used once, whatever the outcome
    if (!n || n.id !== id || Date.now() - n.t > NONCE_MS) return null;
    const r = T.row(id);
    return r && sameStr(mac, hmac(r.h, `${kind}|${BOOT}|${nd}|${n.nc}`)) ? r : null;
  };
  return {
    '/hello': (req, res) => {
      const id = req.headers['x-gt-client'], nc = req.headers['x-gt-cn'];
      const r = typeof id === 'string' && CLIENT_ID.test(id) && typeof nc === 'string' && H32.test(nc) ? T.row(id) : null;
      if (!r) return deny(res);
      const now = Date.now();
      for (const [k, n] of nonces) if (now - n.t > NONCE_MS) nonces.delete(k);
      if (nonces.size >= MAX_NONCES) return reply(res, 503, 'overloaded_error', 'too many hellos outstanding: try again later');
      const nd = crypto.randomBytes(16).toString('hex');
      nonces.set(nd, { id, nc, t: now });
      json(res, { boot: BOOT, nd, proof: hmac(r.h, `d|${BOOT}|${nc}|${nd}|${portOf()}`) });
    },
    '/lease': (req, res) => {
      const r = consume(req, 'lease');
      if (!r) return deny(res);
      if (T.leases.has(r.id)) return reply(res, 409, 'conflict_error', 'this session already holds a lease');
      if (T.leases.size >= MAX_LEASES) return reply(res, 503, 'overloaded_error', `more than ${MAX_LEASES} sessions at once: end one first`);
      res.writeHead(200, { 'content-type': 'application/octet-stream', 'cache-control': 'no-store' });
      res.write('.');
      const beat = setInterval(() => res.write('.'), LEASE_BEAT_MS);
      T.leases.set(r.id, res);
      res.on('close', () => { clearInterval(beat); if (T.leases.get(r.id) === res) T.leases.delete(r.id); });
    },
    '/health': (req, res) => {
      const r = consume(req, 'health');
      if (!r) return deny(res);
      json(res, { status: 'ok', proxy: 'gt-ai-translator', version: VERSION, provider: r.provider,
        usable: Object.hasOwn(PROVIDERS, r.provider) && !!usable(r.provider) });
    },
  };
}
// The client half (session, daemon status, daemon install's proof). get -> { status, body } (at most 4 KiB), or with
// keep and a 200 the open response (a lease).
function get(port, p, headers, keep = false) {
  return new Promise((resolve, reject) => {
    const req = http.request({ host: '127.0.0.1', port, path: p, method: 'GET', agent: false,
      headers: { host: `127.0.0.1:${port}`, ...headers } }, res => {
      if (keep && res.statusCode === 200) return resolve({ status: 200, req, res });
      let body = ''; res.setEncoding('latin1');
      res.on('data', c => { body += c; if (body.length > 4096) req.destroy(new Error('too long')); });
      res.on('end', () => resolve({ status: res.statusCode, body }));
      res.on('error', reject);
    });
    req.on('error', reject);
    req.setTimeout(10000, () => req.destroy(new Error('timeout')));
    req.end();
  });
}
// hello -> { boot, nd, nc } once the answer proves the daemon holds h; anything else throws (nothing more is sent)
async function hello(port, id, h) {
  const nc = crypto.randomBytes(16).toString('hex');
  const r = await get(port, '/hello', { 'x-gt-client': id, 'x-gt-cn': nc });
  let v = null; try { v = JSON.parse(r.body); } catch { }
  if (r.status !== 200 || !isObj(v) || Object.keys(v).length !== 3 || typeof v.boot !== 'string' || !H32.test(v.boot)
    || typeof v.nd !== 'string' || !H32.test(v.nd) || !sameStr(v.proof, hmac(h, `d|${v.boot}|${nc}|${v.nd}|${port}`))) {
    throw Object.assign(new Error('no proof'), { code: 'NOPROOF' });
  }
  return { boot: v.boot, nd: v.nd, nc };
}
const macOf = (id, h, kind, x) => ({ 'x-gt-client': id, 'x-gt-nd': x.nd, 'x-gt-mac': hmac(h, `${kind}|${x.boot}|${x.nd}|${x.nc}`) });
async function health(port, id, h) { // -> { provider, usable } from a daemon that proved itself
  const x = await hello(port, id, h);
  const r = await get(port, '/health', macOf(id, h, 'health', x));
  let v = null; try { v = JSON.parse(r.body); } catch { }
  if (r.status !== 200 || !isObj(v) || typeof v.provider !== 'string' || typeof v.usable !== 'boolean') throw Object.assign(new Error('no health'), { code: 'NOPROOF' });
  return v;
}
async function lease(port, id, h) {
  const x = await hello(port, id, h);
  const r = await get(port, '/lease', macOf(id, h, 'lease', x), true);
  if (r.status !== 200) throw Object.assign(new Error(`lease ${r.status}`), { code: r.status === 409 ? 'TAKEN' : 'NOPROOF' });
  return r;
}

// ── daemon: the service ────────────────────────────────
// Started only by gt_translator_exec.py (its supervising parent), on 127.0.0.1 and daemon.json's port, or on the socket
// systemd holds (--listen-fd 3). Reads clients.json and the keys; writes nothing but its log (stderr). Exits 3 when the
// port is held by another process (the service retries), when its parent's pipe (--parent-fd) reaches end of file (the
// supervisor is gone) or when it is reparented. SIGHUP reads the keys again; SIGTERM ends it.
async function daemon(opt) {
  BOOT = crypto.randomBytes(16).toString('hex');
  if (opt.parentFd !== null) { // first: a supervisor that is gone ends the daemon, whatever happens below
    const bye = () => { console.error('the supervisor is gone: exiting'); process.exit(0); };
    const s = new net.Socket({ fd: opt.parentFd, readable: true, writable: false });
    s.on('end', bye); s.on('close', bye); s.on('error', bye); s.resume();
  }
  const pp = process.ppid;
  setInterval(() => { if (process.ppid !== pp) { console.error('reparented (the supervisor is gone): exiting'); process.exit(0); } }, 1000).unref();
  prepare(all => all, { daemon: true });
  for (const [f, why] of REFUSED_T) console.error(`template ${q(f)} refused: ${why}`);
  const said = () => { for (const nm of Object.keys(PROVIDERS)) console.error(`provider ${nm}: ${PROVIDERS[nm].host}${usable(nm) ? '' : `: unusable (${PROVIDERS[nm].tokenSource ? 'not signed in: gt_chatgpt_login.py login' : `${PROVIDERS[nm].keyVar} is in no key store`})`}`); };
  said();
  const T = clientTable();
  let port = CONFIG.port;
  const server = makeServer(req => T.bearer(req), daemonRoutes(T, () => port));
  server.on('error', e => {
    if (e.code === 'EADDRINUSE') { console.error(`127.0.0.1:${CONFIG.port} is held by another process: exiting 3 (the service starts again later)`); process.exit(3); }
    console.error(`the daemon cannot listen: ${e.code || e.message}`); process.exit(1);
  });
  await new Promise(r => opt.listenFd !== null ? server.listen({ fd: opt.listenFd }, r) : server.listen(CONFIG.port, '127.0.0.1', r));
  const a = server.address();
  if (!a || a.address !== '127.0.0.1') { console.error('the socket handed over is not on 127.0.0.1: refusing'); process.exit(2); }
  port = a.port;
  console.error(`gt-ai-translator ${VERSION} daemon on 127.0.0.1:${port}`);
  process.on('SIGHUP', () => { console.error('reload: reading the provider keys again'); readKeys(Object.keys(PROVIDERS)); said(); });
  for (const sig of ['SIGTERM', 'SIGINT']) process.on(sig, () => { server.close(); process.exit(0); });
}

// ── session: a client of the daemon ────────────────────
// Mints a token (memory and the child only) and writes its hash to clients.json, proves the daemon (hello, /health: the
// provider must be usable), takes a lease, then runs the child as `run` does: the same settings checks, the same
// environment. It refuses when the daemon is down or does not prove itself, naming `run` and `daemon install`; it never
// falls back. When the lease drops it stops the child and every descendant (SIGSTOP; POSIX) so nothing sends the
// bearer while the port may be another's, retries hello with backoff, and continues after a proof; after
// pause_limit_minutes, a revoke or Ctrl-C it removes its row, then SIGTERMs the stopped tree, SIGCONTs it and
// SIGKILLs survivors after 10 s. While it lives it re-stamps its row every 12 h (the 48 h TTL is for dead sessions). The
// row is removed when the child exits; the exit code is the child's.
const PS = () => ['/bin/ps', '/usr/bin/ps'].find(p => fs.existsSync(p));
const signal = (p, s) => { try { process.kill(p, s); return true; } catch { return false; } };
function pauseTree(root) { // -> the pids stopped, the child first; descendants found by walking ps (never a PATH lookup)
  const stopped = [];
  if (signal(root, 'SIGSTOP')) stopped.push(root);
  for (let pass = 0; pass < 5 && stopped.length; pass++) {
    let kids = new Map();
    try {
      for (const l of execFileSync(PS(), ['-A', '-o', 'pid=,ppid='], { encoding: 'latin1', timeout: 10000, stdio: ['ignore', 'pipe', 'ignore'] }).split('\n')) {
        const [p, pp] = l.trim().split(/\s+/).map(Number);
        if (p > 0 && pp >= 0) kids.set(pp, [...(kids.get(pp) || []), p]);
      }
    } catch { kids = new Map(); }
    const seen = new Set(stopped), todo = [...stopped];
    let added = 0;
    while (todo.length) {
      for (const k of kids.get(todo.pop()) || []) {
        if (!seen.has(k)) { seen.add(k); todo.push(k); if (signal(k, 'SIGSTOP')) { stopped.push(k); added++; } }
      }
    }
    if (!added) break;
  }
  return stopped;
}
async function session(name, cmd) {
  for (const [f, why] of REFUSED_T) console.error(`template ${q(f)} refused: ${why}`);
  const blocked = startChecks(cmd);
  if (blocked.length) {
    console.error(`refusing to start: Claude Code would let these settings override what the translator sets for the session (remove them, or run without the translator):\n  ${blocked.join('\n  ')}`);
    process.exit(1);
  }
  const port = CONFIG.port, s = mintRow(name);
  try { withClients(rows => [...rows, s.row]); } catch (e) { console.error(`gt-ai-translator: ${e.message}`); process.exit(1); }
  const revoke = () => { try { withClients(rows => rows.filter(r => r.id !== s.id)); } catch (e) { console.error(`gt-ai-translator: the session's row could not be removed: ${e.message}`); } };
  const refuse = why => {
    revoke();
    console.error(`refusing to start: ${why}. Without the daemon: node proxy.js run ${name} -- <command>; to install it: node proxy.js daemon install`);
    process.exit(1);
  };
  let hl, L;
  try { hl = await health(port, s.id, s.h); } catch { return refuse(`the translator daemon on 127.0.0.1:${port} is not running or did not prove itself`); }
  if (hl.provider !== name) return refuse('the translator daemon answered for another provider');
  if (!hl.usable) return refuse(`the translator daemon has no usable key for ${name} (store it, then run node proxy.js daemon reload)`);
  try { L = await lease(port, s.id, s.h); } catch { return refuse(`the translator daemon on 127.0.0.1:${port} gave no lease`); }
  console.error(`provider ${name}: through the translator daemon on 127.0.0.1:${port}`);
  const env = { ...SNAP.child, ...settingsEnv(name, port, s.token) };
  const model = userModel();
  const child = spawn(cmd[0], cmd.slice(1), { env, stdio: 'inherit' });
  let state = 'live', stopped = [], exited = false, cur = null;
  child.on('error', e => { console.error(`cannot run ${q(cmd[0])}: ${e.code || e.message}`); revoke(); process.exit(cannotRun(e)); });
  const rowHere = () => { try { return readClients().some(r => r.id === s.id); } catch { return true; } };
  const endTree = why => {
    if (state === 'ending') return;
    state = 'ending';
    revoke(); // first: a bearer a process sends after SIGCONT is dead, even inside a restart grace
    const pids = stopped.length ? stopped : [child.pid];
    for (const p of pids) signal(p, 'SIGTERM');
    for (const p of [...pids].reverse()) signal(p, 'SIGCONT');
    console.error(why);
    setTimeout(() => { for (const p of pids) signal(p, 'SIGKILL'); }, 10000).unref();
    stopped = pids;
  };
  async function lost() {
    if (exited || state !== 'live') return;
    state = 'paused';
    stopped = WIN ? [] : pauseTree(child.pid);
    console.error(WIN ? 'translator lost: waiting for it to return (Windows cannot pause the session)' : 'translator lost: session paused until it returns');
    const limit = CONFIG.pause_limit_minutes, deadline = Date.now() + limit * 60000;
    for (let wait = 1000; state === 'paused' && !exited; wait = Math.min(wait * 2, 30000)) {
      if (!rowHere()) return endTree('the session was revoked: session ended');
      const left = deadline - Date.now();
      if (left <= 0) return endTree(`translator did not return within ${limit} min: session ended`);
      await sleep(Math.min(wait, left));
      if (state !== 'paused' || exited) return;
      try {
        const L2 = await lease(port, s.id, s.h);
        if (state !== 'paused' || exited) { L2.req.destroy(); return; }
        watch(L2); state = 'live';
        for (const p of [...stopped].reverse()) signal(p, 'SIGCONT');
        stopped = [];
        console.error('translator back: session resumed');
        return;
      } catch { }
    }
  }
  function watch(l) {
    cur = l;
    let gone = false;
    const drop = () => { if (!gone) { gone = true; if (cur === l) lost(); } };
    l.req.setTimeout(LEASE_BEAT_MS * 2.5, () => l.req.destroy()); // beats stopped (a wedged daemon): the lease is lost
    l.res.on('data', () => { }); l.res.on('close', drop); l.res.on('error', drop); l.req.on('error', drop); l.req.on('close', drop);
  }
  watch(L);
  // D1: the row's `created` is re-stamped every RESTAMP_MS while this launcher lives, so ROW_TTL_MS bounds a dead session
  // (killed with -9, its row never removed), never a live one. A revoked row is not put back (only an existing row is
  // re-stamped); a write that fails is said and tried again at the next tick.
  let stamped = Date.now();
  setInterval(() => {
    if (state === 'ending' || exited || Date.now() - stamped < RESTAMP_MS) return;
    try {
      withClients(rows => rows.map(r => r.id === s.id ? { ...r, created: Math.floor(Date.now() / 1000) } : r));
      stamped = Date.now();
    } catch (e) { console.error(`gt-ai-translator: the session's row could not be re-stamped (tried again in a minute): ${e.message}`); }
  }, RESTAMP_TICK_MS).unref();
  for (const sig of ['SIGINT', 'SIGTERM', 'SIGHUP']) process.on(sig, () => {
    if (state === 'paused') return endTree(`${sig === 'SIGINT' ? 'Ctrl-C' : sig} while paused: session ended`);
    if (state === 'live') child.kill(sig);
  });
  child.on('exit', (code, sig) => {
    exited = true;
    if (cur) { const c = cur; cur = null; c.req.destroy(); }
    const rc = code ?? 128 + (os.constants.signals[sig] || 0);
    const finish = () => {
      if (state !== 'ending') revoke();
      const now = userModel();
      if (now !== model) console.error(`warning: "model" in ${q(USER_SETTINGS)} changed during the session from ${model ?? '(unset)'} to ${now ?? '(unset)'} (Claude Code's /model saves its pick there); a session without the translator would ask Anthropic for that model: set it back with /model`);
      process.exit(rc);
    };
    if (state !== 'ending') return finish();
    const t0 = Date.now(), pids = stopped.filter(p => p !== child.pid); // the tree is ending: wait for it, then go
    const poll = setInterval(() => {
      const alive = pids.filter(p => signal(p, 0));
      if (!alive.length || Date.now() - t0 > 10000) { for (const p of alive) signal(p, 'SIGKILL'); clearInterval(poll); finish(); }
    }, 100);
  });
}

// ── clients: list and revoke sessions (the CLI writes rows; the daemon never does) ──
function clientsCmd(args) {
  if (args.length === 1 && args[0] === 'list') {
    const rows = readClients(), now = Date.now();
    if (!rows.length) console.log('no sessions');
    for (const r of rows) console.log(`${r.id}  ${r.provider}  ${Math.round((now - r.created * 1000) / 60000)} min`);
    return 0;
  }
  if (args.length === 2 && args[0] === 'revoke' && (args[1] === '--all' || CLIENT_ID.test(args[1]))) {
    let n = 0;
    withClients(rows => { const keep = rows.filter(r => !(args[1] === '--all' || r.id === args[1])); n = rows.length - keep.length; return keep; });
    console.log(`${n} session(s) revoked${n ? ': their tokens are dead within a second' : ''}`);
    return 0;
  }
  return 2;
}

// ── daemon install | uninstall | status | reload | restart: the service, per platform ──
// install: gt's recorded interpreter (interpreter.json) runs the hooks-folder gt_translator_check.py, which checks the
// interpreter (`interpreter --stable`: the path the unit names, unresolved, so an upgrade that moves the real file does
// not break the unit; its target and every link to it checked) and the translator (`verify`: node and proxy.js against
// the MANIFEST); then the old unit is kept, the new one written atomically and loaded, and proved (a temporary row per
// provider, hello, /health, revoked); on any failure the old unit is put back and loaded again. The unit runs
// `<python> -I -S ~/.claude/golden-thread/hooks/gt_translator_exec.py daemon` (no PATH lookup), which verifies again at each
// start. --refresh (install.sh, after an upgrade) does the same when a unit exists, and nothing otherwise.
const HOOKS = path.join(os.homedir(), '.claude', 'golden-thread', 'hooks');
const LABEL = 'com.golden-thread.ai-translator', UNIT = 'gt-ai-translator';
const LAUNCHCTL = '/bin/launchctl', SYSTEMCTL = '/usr/bin/systemctl';
const firstLine = s => String(s || '').trim().split('\n').pop().slice(0, 300);
function schtasks() { // Windows: the system's own, never a PATH lookup
  return path.join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'schtasks.exe');
}
function tool(argv) { // a service-manager command: -> true when it exited 0; nothing it prints is passed on
  const r = spawnSync(argv[0], argv.slice(1), { encoding: 'utf8', timeout: 60000, stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true });
  return r.status === 0;
}
function gtPython() { // gt's recorded interpreter, checked by the rules node can apply (gt_translator_check makes the full check)
  const f = path.join(os.homedir(), '.claude', 'golden-thread', 'interpreter.json');
  let v = null;
  try { const [fd] = openOwn(f, fs.constants.O_RDONLY); try { v = JSON.parse(fs.readFileSync(fd, 'utf8')); } finally { fs.closeSync(fd); } } catch { }
  const py = isObj(v) && typeof v.python === 'string' ? v.python : '';
  must(py && path.isAbsolute(py), `${q(f)} records no interpreter: re-run gt's install.sh`);
  let real = ''; try { real = fs.realpathSync(py); } catch { }
  const why = real ? interpreterProblem(real) : 'does not exist';
  must(!why, `the interpreter interpreter.json records (${q(py)}) ${why}`);
  return py;
}
// A gt core helper from the hooks folder, run by gt's interpreter with -I -S: no user site, no PYTHON* variable, and no
// site-packages (-I alone still runs a venv's .pth lines; gt's helpers are standard library only, so -S costs nothing).
function pyHelper(py, script, args) {
  return spawnSync(py, ['-I', '-S', path.join(HOOKS, script), ...args], { encoding: 'utf8', timeout: 120000, stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true });
}
const xml = s => String(s).replace(/[<>&"']/g, c => ({ '<': '&lt;', '>': '&gt;', '&': '&amp;', '"': '&quot;', "'": '&apos;' })[c]);
const sdq = s => `"${String(s).replace(/\\/g, '\\\\').replace(/"/g, '\\"').replace(/%/g, '%%').replace(/\$/g, '$$$$')}"`;
const unitDir = () => process.platform === 'darwin' ? path.join(os.homedir(), 'Library', 'LaunchAgents')
  : WIN ? DIR : path.join(os.homedir(), '.config', 'systemd', 'user');
function unitFiles() { // every file a unit of this platform can have
  if (process.platform === 'darwin') return [path.join(unitDir(), LABEL + '.plist')];
  if (WIN) return [path.join(DIR, UNIT + '.task.xml')];
  return [path.join(unitDir(), UNIT + '.service'), path.join(unitDir(), UNIT + '.socket')];
}
// -> { file: text } for this platform: the interpreter's stable path, gt's exec helper, and PATH = node's folder first
function serviceUnit(py, nodeDir) {
  const exec = path.join(HOOKS, 'gt_translator_exec.py');
  if (process.platform === 'darwin') {
    return { [unitFiles()[0]]: `<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>${LABEL}</string>
  <key>ProgramArguments</key><array><string>${xml(py)}</string><string>-I</string><string>-S</string><string>${xml(exec)}</string><string>daemon</string></array>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>${xml(nodeDir + ':/usr/bin:/bin')}</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>10</integer>
</dict>
</plist>
` };
  }
  if (WIN) { // UTF-16 with a BOM, as schtasks /XML reads it; the user's own logon, limited rights (the user's DPAPI scope)
    const user = os.userInfo().username;
    return { [unitFiles()[0]]: '\ufeff' + `<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>gt-ai-translator daemon (gt)</Description></RegistrationInfo>
  <Triggers><LogonTrigger><Enabled>true</Enabled><UserId>${xml(user)}</UserId></LogonTrigger></Triggers>
  <Principals><Principal id="Author"><UserId>${xml(user)}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <RestartOnFailure><Interval>PT1M</Interval><Count>999</Count></RestartOnFailure>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>true</Hidden>
  </Settings>
  <Actions Context="Author"><Exec><Command>${xml(py)}</Command><Arguments>${xml(`-I -S "${exec}" daemon`)}</Arguments></Exec></Actions>
</Task>
` };
  }
  const [svc, sock] = unitFiles(), out = {};
  out[svc] = `[Unit]
Description=gt-ai-translator daemon (gt)

[Service]
Type=simple
ExecStart=${sdq(py)} -I -S ${sdq(exec)} daemon
Environment=${sdq('PATH=' + nodeDir + ':/usr/bin:/bin')}
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ReadWritePaths=%h/.config/gt-ai-translator
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX

[Install]
WantedBy=default.target
`;
  if (CONFIG.socket) out[sock] = `[Unit]
Description=gt-ai-translator socket (gt)

[Socket]
ListenStream=127.0.0.1:${CONFIG.port}
NoDelay=true

[Install]
WantedBy=sockets.target
`;
  return out;
}
function installed() { return WIN ? tool([schtasks(), '/Query', '/TN', UNIT]) : unitFiles().some(f => fs.existsSync(f)); }
function loadUnit() {
  if (process.platform === 'darwin') {
    const dom = `gui/${process.getuid()}`;
    tool([LAUNCHCTL, 'bootout', `${dom}/${LABEL}`]);
    for (let i = 0; i < 10; i++) { if (tool([LAUNCHCTL, 'bootstrap', dom, unitFiles()[0]])) return true; sleepSync(500); }
    return false;
  }
  if (WIN) {
    if (!tool([schtasks(), '/Create', '/XML', unitFiles()[0], '/TN', UNIT, '/F'])) return false;
    tool([schtasks(), '/End', '/TN', UNIT]);
    return tool([schtasks(), '/Run', '/TN', UNIT]);
  }
  const names = [UNIT + '.service', ...(fs.existsSync(unitFiles()[1]) ? [UNIT + '.socket'] : [])];
  return tool([SYSTEMCTL, '--user', 'daemon-reload']) && tool([SYSTEMCTL, '--user', 'enable', ...names])
    && tool([SYSTEMCTL, '--user', 'restart', ...names.reverse()]);
}
function unloadUnit() {
  if (process.platform === 'darwin') return tool([LAUNCHCTL, 'bootout', `gui/${process.getuid()}/${LABEL}`]);
  if (WIN) return tool([schtasks(), '/Delete', '/TN', UNIT, '/F']);
  const r = tool([SYSTEMCTL, '--user', 'disable', '--now', UNIT + '.socket', UNIT + '.service']);
  tool([SYSTEMCTL, '--user', 'daemon-reload']);
  return r;
}
function atomicWrite(f, text, mode) {
  fs.mkdirSync(path.dirname(f), { recursive: true, mode: 0o700 });
  const tmp = `${f}.${process.pid}.tmp`, C = fs.constants;
  const fd = fs.openSync(tmp, C.O_WRONLY | C.O_CREAT | C.O_TRUNC | (C.O_NOFOLLOW || 0), mode);
  try { fs.writeSync(fd, WIN && f.endsWith('.xml') ? Buffer.from(text, 'utf16le') : text); fs.fsyncSync(fd); } finally { fs.closeSync(fd); }
  fs.renameSync(tmp, f);
}
// a temporary row per provider: hello, /health, then revoked. -> { state: 'ours', usable: {provider: bool} } | 'down'
// (nothing listening) | 'foreign' (something answered without a proof) | 'error' (clients.json cannot be written)
async function probe(providers = Object.keys(PROVIDERS)) {
  const made = providers.map(p => mintRow(p));
  try { withClients(rows => [...rows, ...made.map(m => m.row)]); } catch (e) { return { state: 'error', why: e.message }; }
  try {
    const usable = {};
    for (const m of made) {
      try { usable[m.row.provider] = (await health(CONFIG.port, m.id, m.h)).usable; } catch (e) {
        return { state: e.code === 'ECONNREFUSED' ? 'down' : 'foreign' };
      }
    }
    return { state: 'ours', usable };
  } finally { try { withClients(rows => rows.filter(r => !made.some(m => m.id === r.id))); } catch { } }
}
function lastRefusal() { // the supervisor's last refusal in daemon.log, when no daemon started after it: '' or the line
  try {
    const [fd, st] = openOwn(path.join(DIR, 'daemon.log'), fs.constants.O_RDONLY);
    const b = Buffer.alloc(Math.min(st.size, 16384));
    try { fs.readSync(fd, b, 0, b.length, st.size - b.length); } finally { fs.closeSync(fd); }
    const lines = b.toString('utf8').split('\n'), i = lines.map(l => /gt_translator_exec: refused: /.test(l)).lastIndexOf(true);
    return i >= 0 && !lines.slice(i).some(l => /daemon on 127\.0\.0\.1:/.test(l)) ? lines[i].replace(/^.*gt_translator_exec: /, '').slice(0, 400) : '';
  } catch { return ''; }
}
function lockHeld() { // the supervisor's instance lock, asked of gt_translator_exec.py (node cannot take a flock)
  try { return pyHelper(gtPython(), 'gt_translator_exec.py', ['lock-held']).status === 1; } catch { return false; }
}
async function installService(refresh) {
  const had = installed();
  if (refresh && !had) { console.log('no translator daemon unit is installed: nothing to refresh'); return 0; }
  let py, stable, node;
  try {
    py = gtPython();
    const a = pyHelper(py, 'gt_translator_check.py', ['interpreter', '--stable']);
    must(a.status === 0, `the interpreter was refused: ${firstLine(a.stderr) || 'gt_translator_check.py did not run'}`);
    stable = a.stdout.trim().split('\n')[0];
    const v = pyHelper(py, 'gt_translator_check.py', ['verify']);
    must(v.status === 0, `the translator was refused: ${firstLine(v.stderr) || 'gt_translator_check.py did not run'}`);
    node = v.stdout.split('\n')[0].trim();
    must(path.isAbsolute(stable) && path.isAbsolute(node), 'the checks printed no absolute paths');
    must(fs.existsSync(path.join(HOOKS, 'gt_translator_exec.py')), 'gt_translator_exec.py is not in gt\'s hooks folder: re-run gt\'s install.sh');
    ensureDir();
    if (!fs.lstatSync(path.join(DIR, 'daemon.json'), { throwIfNoEntry: false })) {
      const { ca, ...defaults } = CONFIG; // written once; edited by hand afterwards (unknown fields are refused)
      atomicWrite(path.join(DIR, 'daemon.json'), JSON.stringify(defaults, null, 1) + '\n', 0o600);
    }
  } catch (e) { console.error(`daemon install refused: ${e.message}; nothing changed`); return 1; }
  const want = serviceUnit(stable, path.dirname(node)), old = {};
  for (const f of unitFiles()) old[f] = fs.existsSync(f) ? fs.readFileSync(f) : null;
  const restore = () => {
    for (const [f, b] of Object.entries(old)) { try { if (b === null) fs.rmSync(f, { force: true }); else atomicWrite(f, b, 0o644); } catch { } }
    if (had) loadUnit(); else unloadUnit();
  };
  try {
    for (const f of unitFiles()) if (!Object.hasOwn(want, f) && old[f] !== null) fs.rmSync(f);
    for (const [f, text] of Object.entries(want)) atomicWrite(f, text, 0o644);
  } catch (e) { restore(); console.error(`daemon install failed writing the unit (${e.code || e.message}); the old one is back`); return 1; }
  let p = { state: 'down' };
  if (loadUnit()) for (const t0 = Date.now(); Date.now() - t0 < 20000; await sleep(500)) { p = await probe(); if (p.state === 'ours') break; }
  if (p.state !== 'ours') {
    restore();
    const why = lastRefusal();
    console.error(`daemon install failed: the new daemon did not prove itself on 127.0.0.1:${CONFIG.port} (${p.state === 'foreign' ? 'something else holds the port' : p.state === 'error' ? p.why : 'nothing listening'}${why ? `; its start was ${why}` : ''}); the old unit is back`);
    return 1;
  }
  console.log(`translator daemon ${refresh ? 'refreshed' : 'installed'}: 127.0.0.1:${CONFIG.port}, run by ${stable}; ${Object.entries(p.usable).map(([k, u]) => `${k} ${u ? 'usable' : 'unusable (no key)'}`).join(', ')}`);
  return 0;
}
async function serviceStatus(quiet) {
  const say = m => { if (!quiet) console.log(m); };
  const unit = installed() ? 'installed' : 'not installed', p = await probe();
  if (p.state === 'ours') {
    say(`our daemon on 127.0.0.1:${CONFIG.port} (unit ${unit}); ${Object.entries(p.usable).map(([k, u]) => `${k} ${u ? 'usable' : PROVIDERS[k]?.tokenSource ? 'unusable (not signed in: gt_chatgpt_login.py login)' : 'unusable (no key: store it, then node proxy.js daemon reload)'}`).join('; ')}`);
    return 0;
  }
  if (p.state === 'error') { say(`cannot check: ${p.why}`); return 1; }
  const held = lockHeld();
  if (p.state === 'down') {
    const why = held ? '' : lastRefusal();
    say(held ? `lock held, health failing: the daemon is running but not answering on 127.0.0.1:${CONFIG.port}; node proxy.js daemon restart`
      : `nothing listening on 127.0.0.1:${CONFIG.port} (unit ${unit})${why ? `; the last start was ${why}` : ''}`);
    return 1;
  }
  say(`something else holds 127.0.0.1:${CONFIG.port}: not our daemon${held ? ' (ours is running and retries the port)' : ''}`);
  return 3;
}
// reload: SIGHUP through the service manager (Windows: a restart); restart. systemd: --kill-who (every release takes it;
// --kill-whom is only systemd 252 and newer).
function serviceSignal(kind) {
  if (process.platform === 'darwin') {
    const t = `gui/${process.getuid()}/${LABEL}`;
    return tool(kind === 'reload' ? [LAUNCHCTL, 'kill', 'SIGHUP', t] : [LAUNCHCTL, 'kickstart', '-k', t]);
  }
  if (WIN) { tool([schtasks(), '/End', '/TN', UNIT]); return tool([schtasks(), '/Run', '/TN', UNIT]); }
  return tool(kind === 'reload' ? [SYSTEMCTL, '--user', 'kill', '--kill-who=main', '-s', 'HUP', UNIT + '.service'] : [SYSTEMCTL, '--user', 'restart', UNIT + '.service']);
}
async function daemonCmd(args) {
  const [sub, ...rest] = args;
  if (sub === 'install' && (rest.length === 0 || (rest.length === 1 && rest[0] === '--refresh'))) return installService(rest[0] === '--refresh');
  if (sub === 'status' && (rest.length === 0 || (rest.length === 1 && rest[0] === '--quiet'))) return serviceStatus(rest[0] === '--quiet');
  if (rest.length) return 2;
  if (sub === 'uninstall') {
    const was = installed();
    unloadUnit();
    for (const f of unitFiles()) fs.rmSync(f, { force: true });
    console.log(was ? 'translator daemon uninstalled (daemon.json, clients.json and the keys are kept)' : 'no translator daemon unit was installed');
    return 0;
  }
  if (sub === 'reload' || sub === 'restart') {
    if (!installed()) { console.error('no translator daemon unit is installed: node proxy.js daemon install'); return 1; }
    const ok = serviceSignal(sub);
    console.log(ok ? `translator daemon: ${sub} sent` : `translator daemon: the service manager refused the ${sub}`);
    return ok ? 0 : 1;
  }
  return 2;
}
// The service's own arguments, from gt_translator_exec.py -> options, or null (usage). --job-object (no value) is the
// Windows supervisor's: node there runs inside its kill-on-close Job Object instead of holding a parent pipe, so it
// stands in for --parent-fd, and only when node itself runs on Windows (review W1); anywhere else it is refused.
function daemonArgs(rest) {
  const o = { listenFd: null, parentFd: null, handoff: null, job: false, jobElsewhere: false };
  for (let i = 0; i < rest.length; i += 2) {
    const a = rest[i], v = String(rest[i + 1]), fd = /^[3-9]$|^[1-9][0-9]$/.test(v) ? Number(v) : -1;
    if (a === '--job-object') {
      if (o.job || o.jobElsewhere) return null;
      if (a === '--job-object' && process.platform === 'win32') o.job = true; else o.jobElsewhere = true;
      i -= 1; continue;
    }
    if (a === '--listen-fd' && fd === 3 && o.listenFd === null) o.listenFd = 3;
    else if (a === '--parent-fd' && fd >= 3 && o.parentFd === null) o.parentFd = fd;
    else if (a === '--handoff-fd' && fd >= 3 && o.handoff === null) {
      try { o.handoff = readPipe(fd); must(handedOk(o.handoff), 'x'); } catch { return null; }
    } else if (a === '--handoff-path' && o.handoff === null && !interpreterProblem(v)) o.handoff = { python: v };
    else return null;
  }
  return o;
}

// `models <provider>`: the names of the models the provider offers THIS key, for the console's wizard. Names only, never the
// provider's own text; only names the provider's templates own (a model the translator would refuse is not offered); the key is
// read here, from the key store, and never printed. One JSON object on stdout: {ok, provider, models} or {ok:false, error, how}.
const MODELS_MAX = 500;
async function modelsCmd(args) {
  if (args[0] === '--handoff-fd') { // gt's checked Python, for the plan provider's sign-in refresh (gt_chatgpt_login.py), as `run` takes it
    const fd = /^[3-9]$|^[1-9][0-9]$/.test(String(args[1])) ? Number(args[1]) : -1;
    try { SNAP.handoff = readPipe(fd); must(handedOk(SNAP.handoff), 'x'); } catch { console.error('gt-ai-translator: --handoff-fd names no pipe holding {"python": "<absolute path>"} of an interpreter gt accepts'); process.exit(2); }
    args = args.slice(2);
  }
  const name = String(args[0] || '');
  prepare(all => all.includes(name) ? [name] : [], { keys: true });
  const say = (o, rc) => { process.stdout.write(JSON.stringify(o) + '\n'); process.exit(rc); };
  if (RUN_ONLY.has(name)) say({ ok: false, error: `${name}'s models are named at start; there is no list to read` }, 2);
  if (!Object.hasOwn(PROVIDERS, name)) say({ ok: false, error: `${q(name)} is not a provider of this translator`, providers: Object.keys(PROVIDERS) }, 2);
  const P = PROVIDERS[name];
  if (!usable(name)) say({ ok: false, error: `${P.keyVar} is in no key store`, how: STORE_HOW(P.keyVar) }, 3);
  const headers = { ...P.headers };
  if (P.keyVar) headers[P.auth.header] = (P.auth.scheme && P.auth.scheme + ' ') + keyOf(name);
  if (P.tokenSource) {
    try { headers[P.auth.header] = 'Bearer ' + await cgToken(P); } catch (e) { say({ ok: false, error: e.message, ...(/not signed in|run gt_chatgpt_login/.test(e.message) ? { how: 'gt_chatgpt_login.py login (a browser sign-in with your ChatGPT account)' } : {}) }, 3); }
  }
  let r;
  try { r = await fetchUpstream(P, P.base + '/models', headers, '', null, null, 'GET'); } catch (e) {
    say({ ok: false, error: e.message === 'timeout' ? `the ${name} upstream gave no answer within ${TIMEOUT_MS / 1000} seconds` : `the ${name} upstream could not be reached` }, 4);
  }
  if (r.status !== 200) {
    say({ ok: false, error: P.tokenSource ? cgWhy(r.status, r.body) : `the ${name} upstream answered with status ${r.status}` + (r.status === 401 || r.status === 403 ? `: check the ${P.keyVar} key in its key store` : '') }, 4);
  }
  let rows = [];
  try {
    const j = JSON.parse(r.body);
    rows = SHAPES[P.shape].names(j);
  } catch { say({ ok: false, error: `the ${name} upstream sent a model list this translator cannot read` }, 4); }
  const names = [...new Set(rows)].filter(m => /^[\x21-\x7e]{1,128}$/.test(m) && !CLAUDE_NAME.test(m) && P.llm.some(l => l.owned(m))).sort().slice(0, MODELS_MAX);
  say({ ok: true, provider: name, models: names, default: P.model || null }, 0);
}

const USAGE = () => `usage: node proxy.js run [--handoff-fd N | --handoff-path PYTHON] [--base URL] [--ignore-providers A,B] <${Object.keys(PROVIDERS).join('|') || 'provider'}> -- <command> [args]`
  + ` | session <provider> -- <command> [args] | daemon install [--refresh] | daemon uninstall | daemon status [--quiet]`
  + ` | daemon reload | daemon restart | clients list | clients revoke <id>|--all | models [--handoff-fd N] <provider> | templates`;
async function main(cmd) {
  if (cmd === 'run' || cmd === 'session') {
    await cleanStart(cmd);
    let args = process.argv.slice(3);
    const flags = {}, FLAG = { '--base': 'base', '--ignore-providers': 'ignore' };
    while (cmd === 'run' && Object.hasOwn(FLAG, args[0]) && args.length > 1 && !Object.hasOwn(flags, FLAG[args[0]])) {
      flags[FLAG[args[0]]] = args[1]; args = args.slice(2);
    }
    const dd = args.indexOf('--'), name = String(args[0]), cmdv = dd < 0 ? [] : args.slice(dd + 1);
    const ok = all => dd === 1 && all.includes(name) && cmdv.length > 0;
    prepare(all => ok(all) ? [name] : [], { keys: cmd === 'run', flags: cmd === 'run' ? flags : null });
    if (!ok(Object.keys(PROVIDERS))) {
      if (RUN_ONLY.has(name)) { console.error(`gt-ai-translator: ${name} runs only as \`run\`: its model is named at start`); process.exit(2); }
      for (const [f, why] of REFUSED_T) console.error(`template ${q(f)} refused: ${why}`);
      console.error(USAGE()); process.exit(2);
    }
    return cmd === 'run' ? run(name, cmdv) : session(name, cmdv);
  }
  if (cmd === 'daemon' && (process.argv[3] === undefined || process.argv[3].startsWith('--'))) { // the service itself
    await cleanStart('daemon');
    const o = daemonArgs(process.argv.slice(3));
    if (!o) { console.error('usage: node proxy.js daemon [--listen-fd 3] --parent-fd N [--handoff-fd N | --handoff-path PYTHON] (started by gt_translator_exec.py)'); process.exit(2); }
    if (o.jobElsewhere) { console.error("refusing to start the daemon: --job-object is the Windows supervisor's: refused here"); process.exit(2); }
    if (o.parentFd === null && !o.job) { // D2: by hand it would hold no instance lock and no parent pipe, and take the port
      console.error('refusing to start the daemon by hand: it is started only by gt_translator_exec.py (its service unit runs it; it holds the '
        + 'instance lock and the parent pipe). To install the service: node proxy.js daemon install; without it: node proxy.js run <provider> -- <command>');
      process.exit(2);
    }
    SNAP.handoff = o.handoff;
    return daemon(o);
  }
  if (cmd === 'models') { await cleanStart('cli'); return modelsCmd(process.argv.slice(3)); }
  if (cmd === 'daemon' || cmd === 'clients') {
    await cleanStart('cli');
    prepare(() => [], { keys: false });
    let rc;
    try { rc = cmd === 'daemon' ? await daemonCmd(process.argv.slice(3)) : clientsCmd(process.argv.slice(3)); } catch (e) { console.error(`gt-ai-translator: ${e.message}`); process.exit(1); }
    if (rc === 2) console.error(USAGE());
    process.exit(rc);
  }
  const err = loadTemplates();
  if (cmd === 'templates') {
    if (err) { console.error(`gt-ai-translator: ${err}`); process.exit(1); }
    for (const [p, P] of Object.entries(PROVIDERS)) console.log(`would load  ${p}  ${P.host}  key: ${P.keyVar || (P.tokenSource ? 'none (ChatGPT plan sign-in)' : 'none (loopback)')}`);
    for (const [f, why] of REFUSED_T) console.log(`refused ${q(f)}: ${why}`);
    return;
  }
  console.error(USAGE()); process.exit(2);
}

main(process.argv[2]).catch(e => { console.error(`gt-ai-translator: ${e.message}`); process.exit(1); });
