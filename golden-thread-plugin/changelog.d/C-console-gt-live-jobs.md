### GT Live: jobs show what was built, and the page no longer times out

- **New:** the Jobs table has an **item** column: each DART job's name, with its commit underneath. [tests: test_live_job_page_built_by]
- **Fixed:** with very many farm job records the page showed nothing (data timeout); it now reads the newest 1,000. [tests: test_live_jobs_limit]
