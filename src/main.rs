use anyhow::{anyhow, bail, ensure, Context, Result};
use reqwest::{blocking::Client, redirect::Policy, Url};
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    env, fs,
    io::{self, IsTerminal},
    path::PathBuf,
    time::Duration,
};

const SITE: &str = "https://fieldwork-warehouse-inspection-workspace-q7m2x9k4.vercel.app";
const API: &str = "https://printable-gardens-supervision-floors.trycloudflare.com";
const AUTH: &str = "https://economics-utility-measurements-los.trycloudflare.com";

fn origin(key: &str, default: &str) -> Result<String> {
    let value = env::var(key).unwrap_or_else(|_| default.into());
    let url = Url::parse(&value)?;
    ensure!(
        url.scheme() == "https"
            && url.origin().ascii_serialization() == value.trim_end_matches('/'),
        "{key} must be a bare HTTPS origin"
    );
    Ok(url.origin().ascii_serialization())
}

fn login(http: &Client) -> Result<(String, String)> {
    let api = origin("FIELDWORK_API", API)?;
    let auth = origin("FIELDWORK_AUTH", AUTH)?;
    let raw = http
        .get(format!("{SITE}/config.js"))
        .send()?
        .error_for_status()?
        .text()?;
    let config: Value = serde_json::from_str(
        raw.trim()
            .strip_prefix("window.WAREHOUSE_CONFIG = ")
            .context("Unexpected Vercel config")?
            .trim_end_matches(';'),
    )?;
    ensure!(
        config["apiBase"] == api
            && config["keycloakUrl"] == auth
            && config["keycloakRealm"] == "fieldwork"
            && config["keycloakClientId"] == "fieldwork-web",
        "Deployment changed: verify API and Keycloak origins before updating pins"
    );
    let mut user = env::var("FIELDWORK_USER").unwrap_or_default();
    if user.is_empty() && io::stdin().is_terminal() {
        eprintln!("Fieldwork username:");
        io::stdin().read_line(&mut user)?;
    }
    let mut password = env::var("FIELDWORK_PASSWORD").unwrap_or_default();
    if password.is_empty() && io::stdin().is_terminal() {
        password = rpassword::prompt_password("Fieldwork password: ")?;
    }
    ensure!(
        !user.trim().is_empty() && !password.is_empty(),
        "Set FIELDWORK_USER and FIELDWORK_PASSWORD"
    );
    let login: Value = http
        .post(format!(
            "{auth}/realms/fieldwork/protocol/openid-connect/token"
        ))
        .form(&[
            ("client_id", "fieldwork-web"),
            ("grant_type", "password"),
            ("username", user.trim()),
            ("password", &password),
        ])
        .send()?
        .error_for_status()
        .context("Keycloak sign-in failed")?
        .json()?;
    Ok((
        api,
        login["access_token"]
            .as_str()
            .context("Missing token")?
            .into(),
    ))
}

// OpenAPI 3.0 extends Draft 4 with nullable fields.
fn normalize(value: &mut Value) {
    match value {
        Value::Object(map) => {
            let nullable = map.remove("nullable") == Some(json!(true));
            map.values_mut().for_each(normalize);
            if nullable {
                let schema = value.take();
                *value = json!({"anyOf":[schema,{"type":"null"}]});
            }
        }
        Value::Array(list) => list.iter_mut().for_each(normalize),
        _ => {}
    }
}

struct Suite {
    http: Client,
    api: String,
    token: String,
    schemas: BTreeMap<String, Value>,
    results: BTreeMap<String, Value>,
}

impl Suite {
    fn new() -> Result<Self> {
        let http = Client::builder()
            .timeout(Duration::from_secs(30))
            .redirect(Policy::none())
            .build()?;
        let mut schemas = BTreeMap::new();
        let mut results = BTreeMap::new();
        for (service, raw) in [
            ("asset", include_str!("../contracts/asset.json")),
            ("workflow", include_str!("../contracts/workflow.json")),
            ("identity", include_str!("../contracts/identity.json")),
            ("execution", include_str!("../contracts/execution.json")),
            (
                "collaboration",
                include_str!("../contracts/collaboration.json"),
            ),
            ("reporting", include_str!("../contracts/reporting.json")),
        ] {
            let mut spec: Value = serde_json::from_str(raw)?;
            normalize(&mut spec);
            for (path, methods) in spec["paths"].as_object().context("Missing paths")? {
                if path == "/health" || methods.get("get").is_none() {
                    continue;
                }
                let mut schema = methods["get"]["responses"]["200"]["content"]["application/json"]
                    ["schema"]
                    .clone();
                if path != "/api/assets/media/{file}" {
                    ensure!(schema.is_object(), "Missing GET schema: {path}");
                    schema["components"] = spec["components"].clone();
                }
                ensure!(
                    schemas.insert(path.clone(), schema).is_none(),
                    "Duplicate GET route: {path}"
                );
                results.insert(
                    format!("GET {path}"),
                    json!({"service":service,"status":"skipped"}),
                );
            }
        }
        results.insert(
            "GET /health".into(),
            json!({"service":"gateway","status":"skipped"}),
        );
        Ok(Self {
            http,
            api: String::new(),
            token: String::new(),
            schemas,
            results,
        })
    }

    fn request(&self, path: &str, params: &[(&str, &str)]) -> Result<Value> {
        if path == "/health" {
            let r = self.http.get(format!("{}/health", self.api)).send()?;
            ensure!(
                r.status() == 200 && r.text()?.trim() == "ok",
                "Gateway unhealthy"
            );
            return Ok(Value::Null);
        }
        let schema = self.schemas.get(path).context("Unknown GET route")?;
        let mut route = path.to_owned();
        let mut query = vec![];
        for &(key, value) in params {
            let placeholder = format!("{{{key}}}");
            if route.contains(&placeholder) {
                ensure!(
                    !value.is_empty()
                        && !matches!(value, "." | "..")
                        && value
                            .bytes()
                            .all(|c| c.is_ascii_alphanumeric() || b"-_.".contains(&c)),
                    "Invalid path value"
                );
                route = route.replace(&placeholder, value);
            } else {
                query.push((key, value));
            }
        }
        ensure!(!route.contains('{'), "Missing path parameter");
        let mut req = self
            .http
            .get(format!("{}{route}", self.api))
            .bearer_auth(&self.token);
        if !query.is_empty() {
            req = req.query(&query);
        }
        let response = req.send().map_err(|e| e.without_url())?;
        ensure!(
            response.status() == 200,
            "Unexpected HTTP {}",
            response.status()
        );
        if path == "/api/assets/media/{file}" {
            ensure!(
                response
                    .headers()
                    .get("content-type")
                    .is_some_and(|v| v.as_bytes().starts_with(b"image/png")),
                "Expected PNG"
            );
            ensure!(
                response.bytes()?.starts_with(b"\x89PNG\r\n\x1a\n"),
                "Invalid PNG"
            );
            return Ok(Value::Null);
        }
        let data: Value = response.json().context("Invalid JSON response")?;
        let validator = jsonschema::options()
            .with_draft(jsonschema::Draft::Draft4)
            .should_validate_formats(true)
            .build(schema)
            .map_err(|_| anyhow!("Invalid contract schema"))?;
        validator
            .validate(&data)
            .map_err(|e| anyhow!("Schema mismatch at {} ({})", e.instance_path, e.schema_path))?;
        Ok(data)
    }

    // Continue independent reads after failures; dependent routes remain skipped.
    fn get(&mut self, path: &str, params: &[(&str, &str)]) -> Value {
        let result = self.request(path, params);
        let row = self
            .results
            .get_mut(&format!("GET {path}"))
            .expect("GET missing from contracts");
        match result {
            Ok(data) => {
                row["status"] = json!("passed");
                data
            }
            Err(e) => {
                row["status"] = json!("failed");
                row["error"] = json!(e.to_string());
                Value::Null
            }
        }
    }

    fn execute(&mut self) -> Result<()> {
        (self.api, self.token) = login(&self.http)?;
        for path in [
            "/health",
            "/api/identity/directory",
            "/api/identity/users",
            "/api/collaboration/directory",
            "/api/collaboration/presence",
            "/api/reporting/dashboard",
        ] {
            self.get(path, &[]);
        }
        let tasks = self.get("/api/tasks", &[]);
        if let Some(id) = tasks[0]["id"].as_str() {
            self.get("/api/tasks/{id}", &[("id", id)]);
            self.get("/api/collaboration/sessions", &[("executionId", id)]);
        }
        let workflows = self.get("/api/workflows", &[]);
        if let Some(id) = workflows[0]["id"].as_str() {
            self.get("/api/workflows/{id}", &[("id", id)]);
        }
        if let Some(w) = workflows
            .as_array()
            .into_iter()
            .flatten()
            .find(|w| w["version"].as_u64().unwrap_or(0) > 0)
        {
            if let Some(id) = w["id"].as_str() {
                self.get(
                    "/api/workflows/{id}/versions/{version}",
                    &[("id", id), ("version", &w["version"].to_string())],
                );
            }
        }
        let assets = self.get("/api/assets", &[]);
        if let Some(id) = assets[0]["id"].as_str() {
            self.get("/api/assets/{id}", &[("id", id)]);
        }
        if let Some(code) = assets
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|a| a["code"].as_str())
            .find(|s| !s.is_empty())
        {
            self.get("/api/assets/resolve", &[("code", code)]);
        }
        self.get(
            "/api/assets/media/{file}",
            &[("file", "pallet-jack-qr.png")],
        );
        Ok(())
    }
}

fn main() -> Result<()> {
    let mut args = env::args().skip(1);
    let mut output = PathBuf::from("reports/deployed.json");
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--report" => output = PathBuf::from(args.next().context("Missing report path")?),
            "-h" | "--help" => {
                println!("fieldwork-check [--report PATH]\nCheck the deployed Fieldwork API (read-only).");
                return Ok(());
            }
            _ => bail!("Unknown option {arg}; see --help"),
        }
    }
    let mut suite = Suite::new()?;
    let result = suite.execute();
    let total = suite.results.len();
    let mut passed = 0;
    for (key, row) in &suite.results {
        if row["status"] == "passed" {
            passed += 1;
        }
        println!(
            "{} {key} {}",
            row["status"].as_str().unwrap(),
            row["error"].as_str().unwrap_or("")
        );
    }
    let report = json!({"site":SITE,"passed":passed,"total":total,"operations":suite.results,
        "error":result.as_ref().err().map(|e|e.to_string())});
    if let Some(dir) = output.parent() {
        fs::create_dir_all(dir)?;
    }
    fs::write(&output, serde_json::to_vec_pretty(&report)?)?;
    println!("{passed}/{total} passed. Report: {}", output.display());
    result?;
    ensure!(passed == total, "Incomplete deployed coverage");
    Ok(())
}
