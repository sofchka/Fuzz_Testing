mod checks;
mod contracts;
mod http;
mod writes;

use anyhow::{bail, ensure, Context, Result};
use http::{encode_query, segment, Api, Payload, Resp};
use reqwest::{blocking::Client, redirect::Policy, Url};
use serde_json::{json, Value};
use std::{collections::BTreeMap, env, fs, path::PathBuf, time::Duration};

const SITE: &str = "https://fieldwork-warehouse-inspection-workspace-q7m2x9k4.vercel.app";
const API: &str = "https://4qdbdoxrmdamvi5r6qyci7suo4.srv.us";
const AUTH: &str = "https://zrcklgg6yb2afpkxnz3vnzzqvu.srv.us";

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

pub fn parse_config(raw: &str) -> Result<Value> {
    let trimmed = raw.trim();
    let body = trimmed
        .strip_prefix("window.WAREHOUSE_CONFIG = ")
        .context("Unexpected config.js format")?
        .trim_end_matches(';');
    serde_json::from_str(body).context("Invalid config.js JSON")
}

pub fn token_request(api: &Api, username: &str, password: &str) -> Result<Resp> {
    api.send(
        "POST",
        &format!(
            "{}/realms/fieldwork/protocol/openid-connect/token",
            api.auth
        ),
        None,
        &[],
        Payload::Form(vec![
            ("client_id", "fieldwork-web".into()),
            ("grant_type", "password".into()),
            ("username", username.into()),
            ("password", password.into()),
        ]),
    )
}

fn fetch_config(api: &Api) -> Result<Value> {
    let resp = api.send(
        "GET",
        &format!("{}/config.js", api.site),
        None,
        &[],
        Payload::Empty,
    )?;
    ensure!(
        resp.status == 200,
        "config.js returned HTTP {}",
        resp.status
    );
    parse_config(&resp.text())
}

fn verify_deployment(api: &Api) -> Result<()> {
    let config = fetch_config(api)?;
    let matches = config["apiBase"].as_str() == Some(api.base.as_str())
        && config["hubBase"].as_str() == Some(api.base.as_str())
        && config["keycloakUrl"].as_str() == Some(api.auth.as_str())
        && config["keycloakRealm"] == "fieldwork"
        && config["keycloakClientId"] == "fieldwork-web";
    ensure!(
        matches,
        "Deployment changed: verify API and Keycloak origins before updating pins"
    );
    Ok(())
}

fn login(api: &mut Api, password: &str) -> Result<()> {
    let username = api.username.clone();
    let resp = token_request(api, &username, password)?;
    ensure!(
        resp.status == 200,
        "Keycloak sign-in failed: HTTP {} {}",
        resp.status,
        resp.text().trim()
    );
    let login: Value = resp.json().context("Invalid Keycloak token response")?;
    let token = login["access_token"]
        .as_str()
        .filter(|value| !value.is_empty())
        .context("Missing access_token in Keycloak response")?;
    api.token = token.to_owned();
    Ok(())
}

pub struct Suite {
    pub api: Api,
    pub results: BTreeMap<String, Value>,
}

impl Suite {
    fn new(username: String) -> Result<Self> {
        let site = origin("FIELDWORK_SITE", SITE)?;
        let base = origin("FIELDWORK_API", API)?;
        let auth = origin("FIELDWORK_AUTH", AUTH)?;
        let http = Client::builder()
            .timeout(Duration::from_secs(30))
            .redirect(Policy::none())
            .build()?;
        let api = Api::new(http, base, site, auth, username)?;
        let mut results = BTreeMap::new();
        for (key, op) in &api.contracts.ops {
            if op.method == "GET" {
                results.insert(
                    format!("Read: {key}"),
                    json!({"service": op.service, "status": "skipped"}),
                );
            }
        }
        results.insert(
            "Read: GET /health".into(),
            json!({"service": "gateway", "status": "skipped"}),
        );
        Ok(Self { api, results })
    }

    pub fn run<T>(
        &mut self,
        key: &str,
        service: &str,
        f: impl FnOnce(&Api) -> Result<T>,
    ) -> Option<T> {
        match f(&self.api) {
            Ok(value) => {
                self.results.insert(
                    key.to_owned(),
                    json!({"service": service, "status": "passed"}),
                );
                Some(value)
            }
            Err(error) => {
                self.results.insert(
                    key.to_owned(),
                    json!({"service": service, "status": "failed", "error": error.to_string()}),
                );
                None
            }
        }
    }

    // Continue independent reads after failures; dependent routes remain skipped.
    fn get(&mut self, path: &str, params: &[(&str, &str)]) -> Value {
        let row_key = format!("Read: GET {path}");
        let result = read_request(&self.api, path, params);
        let row = self
            .results
            .get_mut(&row_key)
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

    fn execute(&mut self, password: &str, write: bool) -> Result<()> {
        verify_deployment(&self.api)?;
        login(&mut self.api, password)?;
        checks::run_read_only(self);
        if write {
            writes::run_write(self);
        }
        Ok(())
    }
}

fn read_request(api: &Api, path: &str, params: &[(&str, &str)]) -> Result<Value> {
    if path == "/health" {
        let resp = api.send(
            "GET",
            &format!("{}/health", api.base),
            None,
            &[],
            Payload::Empty,
        )?;
        let body = resp.text();
        ensure!(
            resp.status == 200 && body.trim() == "ok",
            "Gateway unhealthy: HTTP {} {}",
            resp.status,
            body.trim()
        );
        return Ok(Value::Null);
    }
    let contract_key = format!("GET {path}");
    let mut route = path.to_owned();
    let mut query = Vec::new();
    for &(key, value) in params {
        let placeholder = format!("{{{key}}}");
        if route.contains(&placeholder) {
            route = route.replace(&placeholder, segment(value)?);
        } else {
            query.push(format!("{}={}", encode_query(key), encode_query(value)));
        }
    }
    ensure!(!route.contains('{'), "Missing path parameter");
    if !query.is_empty() {
        route.push('?');
        route.push_str(&query.join("&"));
    }
    if path == "/api/assets/media/{file}" {
        let resp = api.send("GET", &api.api_url(&route), None, &[], Payload::Empty)?;
        api.check_documented(&contract_key, &resp, &[200])?;
        ensure!(
            resp.header("content-type")
                .is_some_and(|v| v.to_ascii_lowercase().starts_with("image/png")),
            "Expected PNG"
        );
        ensure!(resp.bytes.starts_with(b"\x89PNG\r\n\x1a\n"), "Invalid PNG");
        return Ok(Value::Null);
    }
    api.call_as(
        &contract_key,
        "GET",
        &route,
        Some(&api.token),
        &[],
        Payload::Empty,
        &[200],
    )
}

fn round_ms(value: f64) -> f64 {
    (value * 1000.0).round() / 1000.0
}

fn main() -> Result<()> {
    // Credentials come from the environment; a local .env file is loaded when present.
    let env_file = dotenvy::dotenv();
    if let Ok(path) = &env_file {
        eprintln!("Using {}", path.display());
    }
    let mut args = env::args().skip(1);
    let mut output: Option<PathBuf> = None;
    let mut write = false;
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--report" => output = Some(PathBuf::from(args.next().context("Missing report path")?)),
            "--write" => write = true,
            "-h" | "--help" => {
                println!(
                    "fieldwork-check [--write] [--report PATH]\n\
                     Check the deployed Fieldwork site: frontend assets, Keycloak OIDC,\n\
                     CORS, authentication, OpenAPI reads and non-mutating validation probes.\n\
                     The default run is read-only.\n\
                     --write  Also exercise every write route against the deployed demo, then\n\
                     delete the temporary user, asset and workflow. Completed/cancelled tasks,\n\
                     uploaded attachment media and audit events remain."
                );
                return Ok(());
            }
            _ => bail!("Unknown option {arg}; see --help"),
        }
    }
    let user = env::var("FIELDWORK_USER")
        .unwrap_or_default()
        .trim()
        .to_owned();
    let password = env::var("FIELDWORK_PASSWORD").unwrap_or_default();
    ensure!(
        !user.is_empty() && !password.is_empty(),
        "Missing FIELDWORK_USER or FIELDWORK_PASSWORD. Copy .env.example to .env and fill it in."
    );
    let output = output.unwrap_or_else(|| {
        PathBuf::from(if write {
            "reports/deployed-write.json"
        } else {
            "reports/deployed.json"
        })
    });
    let mut suite = Suite::new(user)?;
    let result = suite.execute(&password, write);
    let total = suite.results.len();
    let mut passed = 0;
    for (key, row) in &suite.results {
        if row["status"] == "passed" {
            passed += 1;
        }
        println!(
            "{} {key} {}",
            row["status"].as_str().unwrap_or("unknown"),
            row["error"].as_str().unwrap_or("")
        );
    }
    let report = json!({
        "site": suite.api.site,
        "api": suite.api.base,
        "auth": suite.api.auth,
        "mode": if write { "write" } else { "read-only" },
        "passed": passed,
        "total": total,
        "requests": {
            "total": suite.api.request_count(),
            "failed": suite.api.failed_request_count(),
            "total_ms": round_ms(suite.api.request_total_ms()),
            "mean_ms": suite.api.mean_request_ms().map(round_ms),
        },
        "operations": suite.results,
        "error": result.as_ref().err().map(|e| e.to_string())
    });
    if let Some(dir) = output.parent() {
        fs::create_dir_all(dir)?;
    }
    fs::write(&output, serde_json::to_vec_pretty(&report)?)?;
    println!("{passed}/{total} passed. Report: {}", output.display());
    result?;
    ensure!(passed == total, "Incomplete deployed coverage");
    Ok(())
}
