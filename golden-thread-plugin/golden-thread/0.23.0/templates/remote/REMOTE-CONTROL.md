# Remote control from your phone: the one piece you wire yourself

> **This is an optional workaround, not gt's own phone path.** gt has its own paired-phone path (`phone_relay`,
> `ui_phone_forever`). Use this file only if you already have a Claude subscription and want Claude's own Remote
> Control instead of, or beside, gt's.

gt ships everything for this except one small block, because gt cannot know your folders. That block is the top of
`remote-control.sh.template`: the folder sessions work in, a name for the phone, and how many sessions at once.

## What it is
`claude remote-control` is Claude Code's own feature. One server runs on this Mac and accepts sessions from
claude.ai/code and the Claude mobile app. Claude and its commands run on this Mac; the phone only shows and drives the
session. It needs a Claude account with a subscription. It is separate from gt's phone relay (`phone_relay`).

Each extra session is a "drone": start one from the phone, work in it, or leave it. Cap them with `CAPACITY`.

## Set it up
1. Copy the template and make it yours:
   `cp remote-control.sh.template ~/bin/gt-remote-control.sh && chmod 700 ~/bin/gt-remote-control.sh`
2. Edit YOUR PART: `WORKDIR` (a full path), `NAME`, and if you want, `SPAWN`, `CAPACITY`, `PERMISSION_MODE`.
   The script refuses to start while `EDIT-ME` is still there. Never use `bypassPermissions`.
3. Run it once in a terminal. It prints the risk and asks you to type `I ACCEPT THE RISK`. It records the date in
   `~/.claude/golden-thread/remote-control-ack`. Delete that file to be asked again.
4. Open claude.ai/code or the Claude app: the named session is there.
5. To keep it running, run it at login with launchd (a user agent). A minimal plist, saved as
   `~/Library/LaunchAgents/com.example.gt-remote-control.plist`, then `launchctl load` it:
   `Label` com.example.gt-remote-control; `ProgramArguments` /bin/sh and the full path of your copy; `RunAtLoad` true;
   `KeepAlive` true. (First run it by hand once, so the acknowledgment exists.)

## Turn it off, or take access away
- Stop the process (or `launchctl unload` the plist). Nothing runs after that.
- Sign out of Claude on the phone, or remove the session at claude.ai/code.
- Delete the copy of the script to remove the capability from this Mac.

## Keep in mind
- The mode you pick is what a phone can do without asking: `default` asks for each tool call. Prefer it.
- Keep the Mac awake and the command running, or the session stops (the script uses `caffeinate -i`).
- Facts here were read from `claude remote-control --help` on Claude Code 2.1.328. A later version may differ: run
  `claude remote-control --help` before you rely on a flag.
