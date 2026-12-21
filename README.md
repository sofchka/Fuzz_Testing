# Project 30 · Deployed Fieldwork API checks

This Rust CLI checks the [deployed Fieldwork site](https://fieldwork-warehouse-inspection-workspace-q7m2x9k4.vercel.app)
and its API. It signs in through Keycloak, then makes only GET requests to
Fieldwork. No Docker stack or separate application checkout is required.

## Run

Install stable Rust and Cargo. Linux builds also need `pkg-config` and OpenSSL
development headers.

```sh
git clone https://github.com/sofchka/Fuzz_Testing.git
cd Fuzz_Testing
cp .env.example .env
# Set FIELDWORK_USER and FIELDWORK_PASSWORD in .env to an account
# that can read all five workspaces.
cargo run --locked
```

The CLI never prompts. It loads `FIELDWORK_USER` and `FIELDWORK_PASSWORD` from
the environment, falling back to `.env` in the repository root (ignored by
git). Both `bash project30.sh` and `bash fuzz-test.sh` run this same deployed
check. Missing credentials stop the run before any request is sent.

## Coverage and reports

The CLI checks 15 REST reads against the six embedded OpenAPI contracts
from ProjectS5 `7fa3cbf`, plus the public gateway health endpoint.

| Service | Reads |
| --- | --- |
| Workflow | List, detail, published version |
| Execution | Task list and detail |
| Assets | List, detail, code lookup, QR image |
| Identity | Directory and users |
| Collaboration | Directory, presence, task sessions |
| Reporting | Dashboard |

For full coverage the deployment needs an existing task, a published workflow,
a coded asset and the seeded `pallet-jack-qr.png`. Missing prerequisites leave
dependent checks skipped. Any failed or skipped check produces a nonzero exit.
No Fieldwork records are created, edited or deleted.

Results go to `reports/deployed.json`. To choose another path:

```sh
cargo run --locked -- --report reports/run.json
```

The CLI verifies the API and Keycloak origins in the site's `config.js` before
sending credentials. If a tunnel changes, verify its new HTTPS origin with the
deployment operator before setting `FIELDWORK_API` or `FIELDWORK_AUTH`.

## GitHub Actions

The workflow reads `FIELDWORK_USER` and `FIELDWORK_PASSWORD` from the
repository secrets of the same name. Both are configured on `sofchka/Fuzz_Testing`;
update them in **Settings → Secrets and variables → Actions** when the test
account changes. The workflow runs on pushes to `main` and manual dispatch.
Download `deployed-conformance` from the workflow run for the report.
