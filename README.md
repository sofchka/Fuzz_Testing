# Project 30 · API Schema Conformance Tester

`fieldwork-check` is a Rust CLI. It embeds six Fieldwork OpenAPI 3.0 documents
from ProjectS5 `7fa3cbf` and a separate synthetic parcel contract. The three
modes below have different coverage. Only the in-memory fixture receives
mutations. Fieldwork runs check normal REST behavior.

## Quick start

With Rust and Cargo installed, run the offline checks from a fresh checkout:

```sh
git clone https://github.com/sofchka/Fuzz_Testing.git
cd Fuzz_Testing
cargo test --locked
cargo run --locked -- --fixture --seed 42 --rounds 12
```

The last command runs 264 cases without Docker or Fieldwork credentials.
Look for `{"matched": 264}` in the final line and `reports/fixture.json`
for the summary. To choose a different target, use the table below.

| Mode | Command | Scope | Report |
| --- | --- | --- | --- |
| Offline | `cargo run --locked -- --fixture` | 22 synthetic cases per round | `reports/fixture.json` |
| Deployed | `cargo run --locked` | 15 REST reads and gateway health | `reports/deployed.json` |
| Isolated | `cargo run --locked -- --isolated` | All 36 REST operations and gateway health in disposable Docker containers | `reports/isolated.json` |

The deployed checks are a subset of the isolated checks. Only the isolated
run creates, updates and deletes Fieldwork records. See the [CI runs](https://github.com/sofchka/Fuzz_Testing/actions/workflows/conformance.yml)
for test logs and downloadable reports.

## Build

Use a current stable Rust toolchain with Cargo. On Linux, install OpenSSL
development headers and pkg-config.

```sh
cargo build --locked --release
cargo test --locked
./target/release/fieldwork-check --help
```

The binary contains its schemas. You can copy it without the source files.
Reports default to `reports/` in the working directory. Override the JSON path
with `--report PATH`. Failed checks, missing required coverage and setup errors
return a nonzero exit status.

## Offline mutation exercise

```sh
bash fuzz-test.sh --seed 42 --rounds 12
cargo run --locked -- --fixture --seed 42 --rounds 0
cargo run --locked -- --fixture --seed 42 --demo-faults
```

The first command runs 12 rounds of 22 cases. The second runs continuously,
one round per second until a finding or Ctrl+C. Each round increments the seed.
Replay a round with `--fixture --seed NUMBER`. The third command deliberately
enables two fixture defects and should exit 1.

`src/fixture.rs` resolves the request model in `fixtures/parcel.json`, varies
the example one field at a time and compares an independent Rust handler with
the schema validator. Cases include omissions, nulls, incorrect types, extra
properties, length and numeric bounds, and seeded valid samples. The worker
counts matches, unexpected acceptance or rejection and caught handler panics.
`fixture.json` and `demo-faults.json` record totals and individual findings.
The demo uses an intentional panic and an extra-property mismatch. It does
not detect crashes in remote processes or assess the security of Fieldwork.

## Deployed Fieldwork: read-only

```sh
bash project30.sh
```

This runs `cargo run --locked --` and prompts for a Fieldwork test account
with access to all five workspaces. Alternatively supply `FIELDWORK_USER`
and `FIELDWORK_PASSWORD` via a secret store. Do not commit credentials.
The CLI checks the [deployed frontend](https://fieldwork-warehouse-inspection-workspace-q7m2x9k4.vercel.app)
configuration against pinned HTTPS origins before using the Keycloak direct
grant. After a tunnel change, verify the new origins with the operator before
setting `FIELDWORK_SITE`, `FIELDWORK_API` or `FIELDWORK_AUTH`.

`deployed.json` covers the gateway health check and 15 REST GET operations.
It needs an existing task, published workflow, coded asset and seeded QR image.
Writes are marked skipped. There is no live mutation or write option.

## Disposable Fieldwork lifecycle

```sh
S5_DIR=../S5 cargo run --locked -- --isolated
```

Requires Docker Compose, the trusted ProjectS5 checkout, its locally built
`fieldwork-*` images and dependency images, and free loopback ports 18080
and 18081. Build images in the S5 checkout with `docker compose build`.
The Rust CLI resolves Compose configuration, starts a unique project with fresh
volumes and runs the normal lifecycle with seeded local credentials. It
removes the disposable project and volumes on success or a returned error.
An abrupt process termination may require manual Docker cleanup.

`isolated.json` covers 36 method/path pairs plus gateway health:

| Service | Operations | Checks |
| --- | ---: | --- |
| Workflow | 7 | Draft, edit, publish, version lookup, list, detail, delete |
| Execution | 12 | Assignment, reassignment, navigation, QR, pause/resume, cancellation, deletion |
| Assets | 7 | Registration, attachment, media bytes, lookup, resolve, list, delete |
| Identity | 6 | Directory, user list, create, edit, password reset, delete |
| Collaboration | 3 | Directory, presence, session history |
| Reporting | 1 | Dashboard |

Checks include documented success codes, JSON request and response schemas,
OpenAPI nullable fields, selected step transitions and PNG round trips.
The gateway has a single health route. Per-container health routes, SignalR,
WebRTC and exhaustive error responses are outside the count.

## CI

`.github/workflows/conformance.yml` runs formatting, Rust tests, embedded
OpenAPI example validation and the offline seeded exercise on pushes, pull
requests and manual runs. It uploads JSON reports as artifacts. CI needs
no deployed credentials. Run the Docker lifecycle separately on a machine
with the S5 checkout and images.
