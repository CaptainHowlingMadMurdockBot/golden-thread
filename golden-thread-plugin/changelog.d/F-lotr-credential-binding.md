- **BREAKING: `lotr add-http` with a credential and `lotr add-mcp --auth-ref` now need a person.** Before, any process
  could run them and point a stored credential at a new host: `call_read` then sent the token there, and `add-mcp`'s
  registration probe sent it straight away. They now go through the same person gate as `add-stdio --yes` (gt unlock's
  step-up when it is on, the code typed at your own terminal when it is off). The prompt names the hosts first, then
  the credential (`send to HOST: REF (add-http NAME)`), and `add-mcp` asks before its probe. gt unlock's dialog shows
  the first 160 characters of that text. `setup`, `setup-all --apply` and `pull --import` call these commands and
  ask once per run, not once per connection. `add-http --auth none` is unchanged. Scripts that ran these commands with
  no terminal on a real LOTR home stop with `oauth_not_a_terminal`. The farm's hosted setup runs `lotr add-http`, so it
  now shows the code prompt too, after its own.
- **Added: `lotr secret bind store:NAME --host H [--host H2]`.** It binds a stored credential to its hosts. The value is
  rewritten as `lotr-hosts-v1|H,H2|<value>`, and it needs a person. After that, every consumer refuses the credential for
  any other host and sends nothing (`secret_host_not_bound`): http and MCP connections, the hub client and the CLI. A
  stdio program and the OAuth paths refuse a bound value outright. A `file:...#field` pick on a bound value is refused
  (`secret_bound_field`). The same command migrates an existing plain ref and changes the host list of a bound one.
  `lotr secret put --force` keeps the hosts the old value had, and refuses (`secret_binding_unknown`) when the old
  value cannot be read. `sealed:` refs are supported. `keychain:` and plain `file:` refs cannot be bound in place: move
  the value with `lotr secret put` first. A `file:...#access_token` ref that `pull --import` or `setup-all` registers
  can never be bound (LOTR does not write that file). A binding names a host, not a port, so `secret bind` refuses
  loopback names and IP addresses.
- **Added: `lotr status` shows unbound credentials.** Plain (legacy) refs keep working as before. `lotr status` marks
  each one `credential.binding: "unbound"` and gives the bind command (`bind_command`), or says why it cannot be bound;
  a brokered ref is `"unknown"` (never resolved for a status line). `--table` shows a "credential unbound (legacy)"
  line, or "credential bound to H".
- **BREAKING: a secret reference must fully match its scheme's grammar.** Printable ASCII only, at most 1024
  characters; `store:`/`sealed:` one plain word; `file:` a normalised absolute path (no `.`, `..` or empty segment). Before,
  only the scheme prefix was checked, so a `file:` path through a folder whose name was terminal escape codes put those
  codes into the person-gate prompt and could hide the real host. A registry holding a ref outside the grammar no longer
  loads (`registry_invalid`); a `file:` path with non-ASCII characters must move to the store. A connection name is at
  most 100 characters.
- **BREAKING: a run whose hosts do not fit gt unlock's dialog is refused; apply it in parts.** With gt unlock on, a
  `setup-all --apply` or `pull --import` whose hosts and credential references would not fit the dialog's 160 characters
  stops with `gate_text_too_long` and changes nothing; run it in parts with `lotr setup-all --apply --only NAME` or one
  `lotr pull --import NAME` per run. It used to ask once per host, and gt unlock passed the second and later dialogs
  unshown when they came within its 60-second step-up window, so a host could be approved that the person never saw.
  Every action is now one dialog naming every host it sends to.
- **Changed (gt core): a LOTR credential or hub-admin gate always asks.** gt unlock asks a fresh factor for every
  request of scope `gt:hub:enroll`, even within `step_up.fresh_s` of another step-up (a `git push`, an earlier gate).
  The unlock that a request itself starts still counts as its one dialog.
- **BREAKING: a base URL's or endpoint's host must be plain ASCII.** A host name with non-ASCII characters (a look-alike
  such as `api.githuƅ.com`) or a control character is refused (`registry_invalid`); write an international name as
  `xn--`. A trailing dot is refused too.
- **BREAKING: secret references hold no whitespace and match whole.** A ref with a space, tab or trailing newline is
  refused (`store:legit\n` used to register); `keychain:` service and account are letters, digits, `. _ @ -`. A `file:`
  path with a space (a file under `Application Support`) or an `op:` item name with a space must move to the store.
- **Changed: a `file:` or `store:` secret is never read through a symbolic link** (lstat, then `O_NOFOLLOW`, at each use).
- **Changed: `lotr secret bind` lists every affected connection,** including a case variant of the store name
  (`store:Legit`) and the hub client's `hub.credential_ref`.
- **Changed: a `y` at the y/N of `add-stdio`, `setup` and `setup-all --apply` is followed by the person gate.** A y read
  from a stdin that is a terminal was enough, so `printf 'y\n' | script -q /dev/null lotr add-stdio ...` approved a program.
- **Fixed: on POSIX, whether a LOTR home is scratch is judged by its path alone.** `HOME=/x lotr --home <real home> ...`
  used to count as scratch and skip the person gate, and so did an owner's own `LOTR_HOME` outside
  `~/.config/gt-lotr`. Now only a home under a fixed system temp folder (`/tmp`, `/private/tmp`, `/var/tmp`,
  `/var/folders`, `/dev/shm`) is scratch. `secret bind` applies the same test to the store folder, never to `--home`.
  Windows keeps the previous rule, which reads `USERPROFILE`: setting it elsewhere makes the real home count as scratch.
- **Docs:** SECURITY.md and SPEC.md now say what binding covers. Editing `registry.json` cannot redirect a bound
  credential to a new host (it can move it to another port on the same host), but anyone who can write the registry
  can still redirect an unbound one. `add-http`, `add-mcp` and `secret bind` re-read what they change after the
  question.
