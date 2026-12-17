# Week 08: security review, release candidate and public demo

- Goal: check every route's access rules and the abuse paths, freeze v1 as a
  release candidate, and make the hosted stack runnable as a public demo.
- Delivered:
  - authorization audit: every route × every caller checked against
    [the matrix](../security/authorization-matrix.md); the AI client no longer
    follows redirects, ai-api refuses callers without the internal token before
    routing
  - OWASP-style abuse tests for statement uploads and prompt injection; fixes for
    oversized CSV cells, invisible characters in descriptions and model rationales
    with invented numbers or links
  - version `1.0.0-rc.1`, [v1 scope](../release/v1-scope.md) checked against the
    routes, `CHANGELOG.md` generated from the merges
  - [public demo](../ops/public-demo.md): Terraform `public_demo` mode with a
    nightly `reset_demo` cron job, generated demo password, failure notifications,
    HSTS on the web app, `scripts/demo_smoke.py` and a monitor workflow every
    30 minutes
- Tests added / CI result: 1326 core-api pytest on PostgreSQL 17 (1325 + 1 skip on
  SQLite), 376 ai-api pytest, 17 script unittests, `terraform test` 10/10. The
  demo reset and smoke ran on a local stack like the hosted one (PostgreSQL over TLS,
  staging settings, nginx with the web image's config behind a TLS edge). The CI
  runs are not observed.
- Security or reliability concerns: the reset deletes every row, so it refuses unless
  the deployment is a public demo and refuses while any non-demo organization
  exists; the demo password goes only to the reset job.
- Unfinished work: an applied deployment (no Render account), the v1.1 backlog in
  the scope document, the acceptance run and AI evaluation, the case study and the
  final v1.0.0 tag.
