### Approving farm engines: a numbered list, then "Ready to sign?"

- **Behavior change (owner, 2026-11-26).** The window `farm_review_open` opens now shows the engines numbered, asks
  which (Enter = all), then `Ready to sign? [y/N]`. Everything else is done for you: the chosen engines need no
  approval per packet, signed settings are kept, the published source root is the signed one or the folder gt is
  installed from, and no new or changed vault file is accepted (use `settings` for that).
- **Behavior change.** When the details do not fit the Touch ID box (500 characters), signing is no longer refused:
  gt's signing service first shows a window with everything, grouped by company in plain words, then Touch ID with
  the same reference. Cancel, or no window, signs nothing. The window is macOS only.
- On macOS the window opens in iTerm2 when it is installed.
