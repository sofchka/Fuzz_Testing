# UFAR S5 · Project 30 — Fieldwork API testing

**Fieldwork** is a warehouse inspection application. A supervisor publishes instructions and assigns a task. A worker scans the assigned equipment, inspects a 3D model and records progress. The **Rust tester** checks two independent questions. Does the API return data in the documented format? Does the warehouse task actually advance when it should?

## Quick start

Run all commands from the outer folder containing this README and `ProjectS5-main/`. Start Docker with Compose v2.24 or later. Have Bash, Python 3.9+ and a browser available. The first build downloads images and packages. Docker supplies Rust and curl. No local `.env` file or existing Keycloak database is required.

With loopback ports 8081 and 5101–5103 free, run the demo and open its report on macOS.

```bash
bash scripts/project30.sh demo
open ProjectS5-main/reports/project30/index.html
```

On other systems, open [index.html](ProjectS5-main/reports/project30/index.html) directly in a browser. The page works offline. The demo starts Execution and its dependencies, runs four configurations, restores both defect flags to false and leaves the services running for replay. The default Compose project is `project30`. The [application README](ProjectS5-main/README.md) explains how to launch the complete interactive warehouse UI separately.

### Alongside an existing stack

Choose a new project name **and** four unused ports. A project name isolates volumes and containers, while the port settings avoid host conflicts. In a new Bash terminal run the following instead of the default quick start. Keep that terminal for all subsequent commands.

```bash
export COMPOSE_PROJECT_NAME="s5-$(date +%s)-$$"
export KEYCLOAK_PORT=28081 KEYCLOAK_PUBLIC_URL=http://localhost:28081
export WORKFLOW_PORT=25101 EXECUTION_PORT=25102 ASSET_PORT=25103
bash scripts/project30.sh demo
open ProjectS5-main/reports/project30/index.html
```

If changing the Keycloak port, also update its public URL. The demo creates assignments and temporarily reconfigures Execution. Use a dedicated local project for it. To remove **only the newly named demo containers and network** while retaining the volumes, run this in the same terminal after replay.

```bash
docker compose -p "${COMPOSE_PROJECT_NAME:?Set the isolated project name first}" -f ProjectS5-main/compose.yaml down
```

## How the checks work

1. **Docker Compose** builds the tester and starts the local services. Fieldwork uses a browser frontend, .NET APIs, PostgreSQL for stored state and Kafka for events. Workflow provides the published inspection and Asset identifies the equipment. Execution owns task progress.
2. **Keycloak** imports the supplied realm on first startup. The tester obtains access tokens for a responsible user who creates assignments and a worker who performs the steps.
3. **OpenAPI** describes the HTTP operations and JSON formats. The warehouse tester reads Execution’s live document and runs the four fixed [warehouse scenarios](ProjectS5-main/tests/contracts/scenarios.json). Each case gets a fresh assignment. For model completion it first scans the correct pallet jack.
4. **Rust** checks the response status and schema, then calls `GET /api/tasks/{id}` to compare saved progress with the scenario. A separate Rust executable starts a loopback fulfillment fixture and generates boundary cases and seeded samples from the [bundled order and quote contract](ProjectS5-main/schema-check/openapi.json).
5. **The offline dashboard** displays the recorded warehouse JSON and the results of the independent [expectation checks](ProjectS5-main/scripts/check-report.py). A matched row means that the observed outcomes, including any deliberate defects, agree with the configuration.

## Inputs, commands and evidence

The table uses **F** for `ProjectS5-main/reports/fuzz/` and **W** for `ProjectS5-main/reports/project30/`. Only the fulfillment fixture generates inputs from a seed. All warehouse runs use the same named scenarios and fresh task IDs.

| Check and exact command | Prerequisites and inputs | Terminal and exit code | Reports |
| --- | --- | --- | --- |
| Seeded fulfillment pair · `bash fuzz-test.sh 42 12` | Bash and Docker Compose. Seed 42, 12 extra samples per operation plus deterministic boundaries. No Fieldwork stack required. | Prints each mode’s counts, failures, categories and replay commands. Clean Rust exits 0, buggy Rust exits 1. The wrapper exits 0 for that pair and 2 for unexpected outcomes. | F · `clean-seed-42-samples-12.json` and `buggy-seed-42-samples-12.json` |
| Clean warehouse · `bash scripts/project30.sh clean` | Running demo dependencies in the selected project, Python and Compose. Four fixed scenarios, both flags off. | Prints counts, elapsed time and verified path. Expected 4 passed, 0 failed, exit 0. | W · `clean.json` |
| Four-mode demo · `bash scripts/project30.sh demo` | Quick-start prerequisites. Runs the fixed cases with neither defect, each separately and both together. | Prints each Rust result, findings, replay commands and dashboard path. Overall exit 0 when all expectations match, 2 on incomplete or unexpected evidence. | W · `clean.json`, `wrong-asset.json`, `string-index.json`, `buggy.json`, `index.html` |
| Warehouse replay · `bash scripts/project30.sh replay buggy complete-model-inspection` | Running demo dependencies, Python and Compose. Both defects enabled, one model case on a new task. | Prints `response_schema`, expected integer and actual `"2"`. Intentional exit 1. | W · `replay-buggy-complete-model-inspection.json` |

A single Rust run exits **0** for no findings, **1** for findings and **2** for setup or execution errors. The warehouse wrapper also returns 2 when report assertions fail. A successful matrix exits **0** even though three individual Rust runs exit 1. Repeating a command replaces its reports. A single clean run replaces `clean.json` without rebuilding the HTML. Rerun the demo for a synchronized set.

### Defense walkthrough

Open the dashboard and compare the four rows. Filter to **buggy** and **Failed**. Expand the rack scan to see an incorrect state transition. Expand model completion to see a response type error with correct saved progress. Replay that case, then check the 16 distinct matrix assignments, the new replay task, the repeated finding and both restored flags.

```bash
replay_exit=0
bash scripts/project30.sh replay buggy complete-model-inspection || replay_exit=$?
test "$replay_exit" -eq 1 && python3 ProjectS5-main/scripts/verify-demo.py
```

For the automated offline dashboard test, use Node 22 and npm. With Google Chrome installed, run the following after the demo.

```bash
(cd ProjectS5-main/tests/browser && npm ci --no-audit --no-fund)
BROWSER_CHANNEL=chrome node --test ProjectS5-main/tests/browser/project30.test.js
```

## Folder layout

```text
S5/
├── README.md                         Examiner handoff
├── .gitignore                        Local files and caches
├── .github/workflows/warehouse.yml    Active warehouse and Project 30 CI jobs
├── scripts/project30.sh              Root launcher for demo, clean, buggy, matrix and replay
├── fuzz-test.sh                      Runs both seeded fulfillment modes and saves JSON
└── ProjectS5-main/                   Fieldwork application and tester
```

Keep the nested directory together with the root launcher. It contains the Compose files and `.env.example`, frontend, services, infrastructure, contracts, Rust crate, scenario fixtures, verification scripts and [technical guide](ProjectS5-main/docs/PROJECT_GUIDE.md). Generated reports are local outputs. The [root workflow](.github/workflows/warehouse.yml) starts the demo from the outer root and uploads the HTML and warehouse JSON from the nested report directory.

## Final verdict

**The local submission checks passed.** The demo exited 0. Four fixed scenarios ran in each of four configurations on 16 distinct assignments. Two deliberate defects produced four findings because each defect also appeared in the combined run.

| Configuration | Passed | Failed | Findings | Rust exit |
| --- | ---: | ---: | --- | ---: |
| Clean | 4 | 0 | None | 0 |
| Wrong asset | 3 | 1 | `scenario` | 1 |
| String index | 3 | 1 | `response_schema` | 1 |
| Both defects | 2 | 2 | `scenario` and `response_schema` | 1 |

The rack QR should have returned HTTP 422 and left the task at step 0. The wrong-asset defect returned HTTP 200 and saved step 1. The string-index defect returned `"stepIndex": "2"` instead of `"stepIndex": 2` with HTTP 200 and saved step 2. Replay reproduced the schema error on a seventeenth task and exited 1. Both flags returned to false. A separate clean run passed all four cases.

- All nine Rust tests passed. With seed 42 and 12 samples per operation, the clean fixture passed 83/83 and the buggy fixture passed 77/83. The paired command exited 0.
- Offline Chrome verified the matrix, filters, keyboard expansion, comparison and layout at 1280 and 360 pixels. The workflow paths resolved to the HTML and five warehouse JSON files.
- TypeScript, six contract comparisons, six OpenAPI tests, both 14-test browser runs and duplicate Kafka delivery passed locally. The first concurrent startup exhausted Docker memory and stopped the second Keycloak container. Running the two stacks sequentially resolved it.
- The checks ran in disposable copies. Before-and-after inventories of the protected application matched across 1,552 file hashes, 240 directory entries and five symlink targets, including the pre-existing reports. The repository’s existing reports were left untouched. Run the demo to generate current evidence.
- Hosted GitHub Actions and artifact delivery remain unverified. The local browser checks used Chrome on macOS.
