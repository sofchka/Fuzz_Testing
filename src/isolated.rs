use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use std::{env, fs, path::PathBuf, process::Command};
use uuid::Uuid;

pub fn with_stack(test: impl FnOnce() -> Result<()>) -> Result<()> {
    let root = env::var_os("S5_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../S5"))
        .canonicalize()
        .context("Set S5_DIR to the ProjectS5 checkout")?;
    let project = format!("check{}", Uuid::new_v4().simple());
    let compose = || {
        let mut cmd = Command::new("docker");
        cmd.args(["compose", "-p", &project, "--env-file", "/dev/null"])
            .env("KEYCLOAK_PUBLIC_URL", "http://127.0.0.1:18081")
            .env("CORS_ORIGINS", "")
            .current_dir(&root);
        cmd
    };
    let config = compose()
        .args(["-f", "compose.yaml", "config", "--format", "json"])
        .output()?;
    ensure!(
        config.status.success(),
        "Cannot resolve S5 Compose configuration"
    );
    let mut spec: Value = serde_json::from_slice(&config.stdout)?;
    for group in ["networks", "volumes"] {
        for item in spec[group]
            .as_object()
            .context("Missing resources")?
            .values()
        {
            ensure!(
                item["external"] != true
                    && item["name"]
                        .as_str()
                        .unwrap_or("")
                        .starts_with(&format!("{project}_")),
                "Refusing shared {group}"
            );
        }
    }
    let services = spec["services"]
        .as_object_mut()
        .context("No Compose services")?;
    services.remove("turn");
    services.get_mut("shell").context("Missing shell")?["depends_on"]
        .as_object_mut()
        .context("Missing shell dependencies")?
        .remove("turn");
    for (name, svc) in services.iter_mut() {
        let fields = svc.as_object_mut().context("Invalid service")?;
        if fields.remove("build").is_some() {
            fields.insert("image".into(), json!(format!("fieldwork-{name}")));
        }
        fields.remove("ports");
        ensure!(
            svc["network_mode"].is_null() && svc["container_name"].is_null(),
            "Unexpected shared service"
        );
        for mount in svc["volumes"].as_array().into_iter().flatten() {
            ensure!(
                mount["type"] != "bind" || mount["read_only"] == true,
                "Unexpected writable bind mount"
            );
        }
    }
    services.get_mut("shell").unwrap()["ports"] = json!(["127.0.0.1:18080:80"]);
    services.get_mut("keycloak").context("Missing Keycloak")?["ports"] =
        json!(["127.0.0.1:18081:8080"]);
    let dir = tempfile::tempdir()?;
    let file = dir.path().join("compose.json");
    fs::write(&file, serde_json::to_vec(&spec)?)?;
    let invoke = |args: &[&str]| -> Result<()> {
        let status = compose().arg("-f").arg(&file).args(args).status()?;
        ensure!(status.success(), "Compose {} failed for {project}", args[0]);
        Ok(())
    };
    let result = invoke(&["up", "-d", "--pull", "never", "--wait"]).and_then(|_| test());
    invoke(&["down", "-v"])?;
    result
}
