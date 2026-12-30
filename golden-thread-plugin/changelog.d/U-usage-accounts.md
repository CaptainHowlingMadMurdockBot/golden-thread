- **Added: the other hosted accounts on the usage line and the panel's allowance line.** The status line starts with
  the account that runs the session (`cl-usage: weekly .. context .. cache ..`; `GT_ACTIVE_ACCOUNT` names another)
  and follows with one short entry per other account: `ggl 30% | oai $0 | or $18.76`. An account with a monthly
  budget (`farm_budgets provider:NAME=dollars`) shows the share used; a prepaid one (OpenRouter) shows the dollars
  still available; one with no budget shows what it cost this month. When claude is not the active account its last
  weekly figure joins them. They show with the allowance alert, or always at `usage_alert always`; `usage_external
  off` hides the hosted ones. The panel's allowance line carries the same entries, read from the farm's glance file
  (this month's rows only). The dollar figures are estimates from the farm ledger, not a provider's balance. The
  farm segment now shows local engines only, and the old open/other cost split only when the glance file has no
  account rows. Not in this release: cache figures for the hosted accounts (the farm does not record them yet) and a
  real OpenRouter balance. [tests: test_usage_external, test_gt_home]
