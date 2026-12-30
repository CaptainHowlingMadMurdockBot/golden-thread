- **BREAKING: an unlock grant needs a fresh touch or code at least every 2 hours, however busy the session** (review G7).
  Checks alone no longer keep a grant alive past `grant.keepalive_s` (default 7200 s); you unlock again after that, even
  inside the 8-hour `ttl_s`. Raise it with `grant.keepalive_s` in your user policy (up to `ttl_s`); an admin policy can only
  lower it.
  [tests: test_unlock_core.Grants.test_g7_checks_alone_cannot_keep_a_grant_past_the_keepalive_limit, test_unlock_core.Grants.test_g7_keepalive_is_a_policy_setting_the_user_can_raise_and_an_admin_can_only_lower]
- **The first enrolment with no Touch ID or Hello needs a terminal that has a login shell above it, and a refusal now says why.**
  When no platform factor is available (or you pass `--without-platform`), `gt_unlock.py enroll` is accepted only from a
  process with no Claude Code session above it, a controlling terminal and a login shell above it. A terminal that starts
  non-login shells (GNOME Terminal's default) is refused with the missing part named and the way out: run `bash -l` or
  `zsh -l` in it, then enrol (on Windows the advice is not shown, as there is no login shell). The rule is unchanged for a Claude session or a detached job: refused.
  [tests: test_unlock_usability.PlatformOptional.test_a_terminal_without_a_login_shell_is_refused_and_told_the_way_out, test_unlock_usability.PlatformOptional.test_first_enrolment_without_a_platform_factor_is_refused_from_a_script, test_unlock_usability.PlatformOptional.test_first_enrolment_without_a_platform_factor_is_allowed_from_a_terminal, test_unlock_usability.PlatformOptional.test_skip_platform_from_a_persons_terminal_enrols_totp, test_unlock_usability.PlatformOptional.test_the_refusal_names_the_actual_problem_and_the_login_shell_advice_is_not_for_windows, test_unlock_usability.PlatformOptional.test_skip_platform_from_a_terminal_without_a_login_shell_names_the_missing_part, test_unlock_usability.PlatformOptional.test_skip_platform_is_refused_from_a_claude_session]
- **Enrolled factors that are all unusable no longer let any caller enrol a new one unchecked.** When every enrolled factor
  is unavailable (a Touch ID whose sensor is gone, say), `enroll` used to skip its bootstrap check because something was
  enrolled; a Claude session could then enrol a TOTP it would answer itself. It now runs the same check as a first
  enrolment (a person's own terminal, or the platform factor).
  [tests: test_unlock_usability.PlatformOptional.test_enrolled_but_unusable_factors_still_need_a_terminal_to_enrol, test_unlock_usability.PlatformOptional.test_the_owners_own_terminal_still_enrols_when_the_enrolled_factors_are_unusable, test_unlock_usability.PlatformOptional.test_a_platform_factor_enrolled_but_excluded_by_policy_is_not_told_to_enrol_first]
- **Asking for gt's code manifest to be signed is rate limited.** `sign_code` takes at most 3 prompts a minute, the same
  limit and the same count as `confirm_action` and the farm-corpus signing, so a flood of prompts is cut off.
  [tests: test_gt_integrity.SignedManifest.test_sign_code_is_rate_limited_like_confirm_action, test_gt_integrity.SignedManifest.test_sign_code_shares_the_confirmation_counter_with_confirm_action]
- **Accepting a cut execution journal as "signed" is refused from a process that has a Claude Code session above it, and
  `accept_anchor` is now presence-checked and journaled.** A remote ("signed") approval is taken only from the phone relay's own
  process; if the process chain shows a Claude Code session above it, is empty, stops on a parent that cannot be read (POSIX), or is
  longer than the authority's limit, the call is refused with nothing changed. The message is short enough to reach the phone whole
  and says what to do: run `gt_ui.py stop`, then `gt_ui.py open` in a terminal. This is friction against a steered session, not a boundary against a detached same-user
  process. `accept_anchor` used to move the anchor with no check and no record; it is now the same presence-checked, journaled
  re-anchor as `accept_cut`.
  [tests: test_gt_exec_audit.AcceptNeedsPresenceTests.test_g6_a_signed_accept_is_refused_from_a_claude_session_and_nothing_moves, test_gt_exec_audit.AcceptNeedsPresenceTests.test_g6_the_real_under_claude_fails_closed_on_an_empty_or_cut_chain, test_gt_exec_audit.AcceptNeedsPresenceTests.test_g6_a_signed_accept_goes_through_the_real_check_and_the_message_says_what_to_do, test_gt_exec_audit.AcceptNeedsPresenceTests.test_g6_the_real_under_claude_treats_an_unreadable_parent_partway_up_as_cut, test_gt_exec_audit.AcceptNeedsPresenceTests.test_g6_the_public_re_anchor_needs_presence_and_leaves_a_record, test_gt_exec_audit.AcceptNeedsPresenceTests.test_g6_a_direct_call_cannot_claim_a_presence_approval, test_phone_accept_audit_cut.RealUnderClaudeCheck, test_gt_integrity_trip.Reports.test_the_phone_route_goes_through_the_real_under_claude_check]
- **The journal no longer records "touch-id" for a re-anchor it cannot tie to Touch ID.** The unlock check answers the same
  for a Touch ID, an authenticator code, a step-up still inside its window, so the record now says `confirm` with the
  check's own words (`owner at the Mac (gt unlock)`).
  [tests: test_gt_exec_audit.AcceptNeedsPresenceTests.test_g6_the_journal_records_the_method_the_check_found_not_the_one_claimed, test_gt_exec_audit.AcceptNeedsPresenceTests.test_accepted_with_presence_and_journaled_with_its_origin]
