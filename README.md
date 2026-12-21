# Project 30 · Deployed Fieldwork checks

This Rust CLI checks the [deployed Fieldwork site](https://fieldwork-warehouse-inspection-workspace-q7m2x9k4.vercel.app),
its Keycloak realm and its API. It signs in through Keycloak, then verifies the
deployed frontend, OIDC, CORS, authentication and OpenAPI contracts. No Docker
stack or separate application checkout is required.

## Run

Install stable Rust and Cargo. Linux builds also need `pkg-config` and OpenSSL
development headers.

```sh
git clone https://github.com/sofchka/Fuzz_Testing.git
cd Fuzz_Testing
cp .env.example .env
# Set FIELDWORK_USER and FIELDWORK_PASSWORD in .env to an account
# with all five roles (admin, responsible, worker, creator, support).
cargo run --locked
```

The CLI never prompts. It loads credentials from the environment, falling back
to `.env` in the repository root (ignored by git). Both `bash project30.sh` and
`bash fuzz-test.sh` run the same deployed check and pass flags through. Missing
credentials stop the run before any request is sent.

## Default read-only coverage

The default run makes 163 checks and never creates, edits or deletes Fieldwork
records.

| Group | Checks | What is verified |
| --- | --- | --- |
| Frontend | 10 | Shell HTML, `config.js` pins and remotes, six module remotes (`studio`, `player`, `expert`, `guide`, `config`, `call`), SPA deep-link fallback, logo SVG |
| OIDC | 6 | Discovery issuer/endpoints and PKCE S256, JWKS RSA keys, PKCE login form, invalid authorization code rejected (`invalid_grant`), access-token claims and all five roles, Keycloak CORS preflight |
| CORS | 8 | Preflight for all six services (workflow, execution, asset, identity, collaboration, reporting), allowed headers/methods, no credentials wildcard, disallowed origin not echoed, authenticated GET origin echo |
| Auth | 76 | Every non-anonymous OpenAPI operation rejects a missing token and a bogus bearer with documented `401`; anonymous media success/404; `calls`, `guide`, `users` hub negotiate (missing token, bearer, query token); tampered bearer rejected |
| Validation | 47 | Non-mutating validation and error-envelope probes for every write route and several reads: malformed JSON, invalid draft/user/password/role/selection, unknown workflow/task/user/asset/media, unknown scan and step ids, attachment/asset upload type checks, session query validation |
| Reads | 16 | 15 GET operations from the six embedded OpenAPI contracts (`ProjectS5 7fa3cbf`) validated against their response schemas, plus `/health` |

All API error responses are checked for the documented status, JSON content
type and the `{"error":"..."}` envelope. Responses are validated against the
embedded Draft-4 OpenAPI schemas. Any failed or skipped check produces a nonzero
exit.

Dependent reads need an existing task, a published workflow, a coded asset and
the seeded `pallet-jack-qr.png`; missing prerequisites leave those rows skipped.

Results go to `reports/deployed.json`. To choose another path:

```sh
cargo run --locked -- --report reports/run.json
```

The CLI verifies the API, hub and Keycloak origins in the site's `config.js`
before sending credentials. If a tunnel changes, verify its new HTTPS origin
with the deployment operator before setting `FIELDWORK_SITE`, `FIELDWORK_API`
or `FIELDWORK_AUTH`.

## Opt-in write lifecycle (`--write`)

`--write` adds 49 checks that exercise every write operation against the
deployed demo, raising the total to 212:

- Identity: create temporary user, duplicate username `409`, update names,
  change password (and sign in with it), list user, delete user.
- Assets: register an asset with an image, duplicate code `409`, read/resolve it,
  fetch its media anonymously, upload and fetch step attachment media, soft
  delete the asset, confirm it stays addressable by ID and `DELETE` then
  returns `404`.
- Workflows: create draft, update draft, publish empty draft `422` and delete
  it, publish versions 1 and 2, verify version 1 stays immutable, delete the
  workflow and verify draft/version `404` and list removal.
- Tasks and execution: assign a task, reject an unmatched scan `422`, scan the
  bound asset, pause, resume, rewind with previous, scan again, complete the
  acknowledgement, reject a replay `409`; assign another task, reassign it to
  the temporary worker and delete it; cancel one task as responsible and one as
  the worker.

```sh
cargo run --locked -- --write
```

Write mode records results to `reports/deployed-write.json` unless `--report`
is given. Cleanup always runs at the end, even after a failed check, and deletes
the temporary user, workflow and asset. **Residue that cannot be removed through
the API:** completed and cancelled tasks stay in task history (one completed
and two cancelled tasks, titled `Conformance ...`), soft-deleted rows remain in
the database, uploaded attachment media (no delete endpoint) stays in
`step_media`, and outbox/audit events are appended. Run `--write` only against
a demo/test deployment.

## Coverage limits

- Real-time SignalR messaging (call/chat/screen-share signalling) is not
  driven beyond hub negotiation.
- `403` role-denial checks need non-privileged accounts, which are not
  configured; the suite verifies that the configured account carries all five
  realm roles.
- Unsupported non-multipart content types on asset uploads return framework
  `415` before authentication and are not part of the embedded contract; the
  suite covers documented multipart validation errors instead.
- The self-delete `400` guard is not probed to avoid any risk of deleting the
  configured account.
- Kafka replay and the opt-in `WRONG_ASSET` / `STRING_INDEX` faults are not
  exercised; the contract checks would flag the altered response shapes if
  those faults were enabled.

## GitHub Actions

The workflow reads `FIELDWORK_USER` and `FIELDWORK_PASSWORD` from the repository
secrets of the same name. Both are configured on `sofchka/Fuzz_Testing`; update
them in **Settings → Secrets and variables → Actions** when the test account
changes. The workflow runs the default read-only suite on pushes to `main` and
manual dispatch. Download `deployed-conformance` from the workflow run for the
report.
