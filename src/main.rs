mod fixture;
mod isolated;
mod suite;

use anyhow::{bail, ensure, Context, Result};
use reqwest::{blocking::Client, redirect::Policy, Url};
use serde_json::{json, Value};
use std::{env, fs, io, path::PathBuf, time::Duration};
use suite::Suite;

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

fn deployment(http: &Client) -> Result<(String, String)> {
    let site = origin("FIELDWORK_SITE", SITE)?;
    let api = origin("FIELDWORK_API", API)?;
    let auth = origin("FIELDWORK_AUTH", AUTH)?;
    let raw = http
        .get(format!("{site}/config.js"))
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
    Ok((api, auth))
}

fn run(local: bool, seed: u64, output: PathBuf) -> Result<()> {
    let mut builder = Client::builder()
        .timeout(Duration::from_secs(30))
        .redirect(Policy::none());
    if local {
        builder = builder.no_proxy();
    }
    let http = builder.build()?;
    let (api, auth, user, password) = if local {
        (
            "http://127.0.0.1:18080".into(),
            "http://127.0.0.1:18081".into(),
            "manager".into(),
            "warehouse-demo".into(),
        )
    } else {
        let (api, auth) = deployment(&http)?;
        let user = match env::var("FIELDWORK_USER") {
            Ok(name) => name,
            Err(_) => {
                eprintln!("Fieldwork username:");
                let mut line = String::new();
                io::stdin().read_line(&mut line)?;
                line.trim().to_owned()
            }
        };
        let password = env::var("FIELDWORK_PASSWORD")
            .or_else(|_| rpassword::prompt_password("Fieldwork password: "))?;
        (api, auth, user, password)
    };
    let login: Value = http
        .post(format!(
            "{auth}/realms/fieldwork/protocol/openid-connect/token"
        ))
        .form(&[
            ("client_id", "fieldwork-web"),
            ("grant_type", "password"),
            ("username", &user),
            ("password", &password),
        ])
        .send()?
        .error_for_status()
        .context("Keycloak sign-in failed")?
        .json()?;
    let mut suite = Suite::new(
        http,
        api,
        login["access_token"]
            .as_str()
            .context("Missing token")?
            .into(),
    )?;
    let result = suite.execute(local, seed);
    let mode = if local { "isolated" } else { "deployed" };
    if let Some(dir) = output.parent() {
        fs::create_dir_all(dir)?;
    }
    let report = json!({"mode":mode,"seed":seed,"operations":suite.results,
        "error": result.as_ref().err().map(|e| e.to_string())});
    fs::write(&output, serde_json::to_vec_pretty(&report)?)?;
    let mut passed = 0;
    let mut requested = 0;
    for (key, row) in &suite.results {
        if !local && !key.starts_with("GET ") {
            continue;
        }
        requested += 1;
        if row["status"] == "passed" {
            passed += 1;
        }
        println!("{} {key}", row["status"].as_str().unwrap());
    }
    println!("{passed}/{requested} passed. Report: {}", output.display());
    result?;
    ensure!(passed == requested, "Incomplete coverage");
    Ok(())
}

fn main() -> Result<()> {
    let mut args = env::args().skip(1);
    let mut local = false;
    let mut fixture = false;
    let mut demo_faults = false;
    let mut rounds = 1u64;
    let mut seed = 42;
    let mut report = None;
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--isolated" => local = true,
            "--fixture" => fixture = true,
            "--demo-faults" => demo_faults = true,
            "--rounds" => rounds = args.next().context("Missing rounds")?.parse()?,
            "--seed" => seed = args.next().context("Missing seed")?.parse()?,
            "--report" => report = Some(PathBuf::from(args.next().context("Missing report path")?)),
            "-h" | "--help" => {
                println!("fieldwork-check [--isolated | --fixture [--demo-faults] [--rounds N]] [--seed NUMBER] [--report PATH]\nDefault: deployed GETs. --isolated: disposable Docker lifecycle.\n--fixture: offline synthetic validation. --rounds 0: run until stopped or a finding.");
                return Ok(());
            }
            _ => bail!("Unknown option {arg}; see --help"),
        }
    }
    ensure!(!(fixture && local), "Select one mode");
    if fixture {
        let name = if demo_faults {
            "reports/demo-faults.json"
        } else {
            "reports/fixture.json"
        };
        return fixture::worker(
            seed,
            rounds,
            demo_faults,
            report.unwrap_or_else(|| name.into()),
        );
    }
    ensure!(
        !demo_faults && rounds == 1,
        "--rounds and --demo-faults require --fixture"
    );
    let output = report.unwrap_or_else(|| {
        PathBuf::from(if local {
            "reports/isolated.json"
        } else {
            "reports/deployed.json"
        })
    });
    if local {
        isolated::with_stack(|| run(true, seed, output))
    } else {
        run(false, seed, output)
    }
}
