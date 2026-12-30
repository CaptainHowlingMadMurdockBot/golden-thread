- **Added: console versions of Claude Code's terminal-only commands, so the prompt works like Claude's.** The console answers
  `/help`, `/keybindings`, `/theme`, `/resume`, `/export` (text or md), `/doctor`, `/memory`, `/permissions`, `/add-dir` and
  `/vim` itself, from what it already holds: none is sent to the model and none costs anything. Each is marked "console
  version" in the command list. Commands the headless session runs (`/model`, `/clear`, `/compact`, `/context`, `/cost`,
  `/config`, `/usage`, `/effort`, `/init`, `/review`...) are unchanged and never taken. Ctrl+R history search was already there.
- **Added: vim keys for the prompt**, off by default, on with `/vim` (it is a page preference, `vim`). Normal mode: h l 0 ^ $ w b
  e, x X D, dd, cc, i a I A o O, u, p; Enter still sends; any other plain key does nothing, so a stray letter never types. The
  mode is shown in the status strip (-- NORMAL -- / -- INSERT --). The rules are one pure function with tests.
