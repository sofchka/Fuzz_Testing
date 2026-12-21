use anyhow::{anyhow, ensure, Context, Result};
use base64::{engine::general_purpose::STANDARD, Engine};
use reqwest::{
    blocking::{
        multipart::{Form, Part},
        Client,
    },
    Method,
};
use serde_json::{json, Value};
use std::collections::BTreeMap;
use uuid::Uuid;

const PNG: &str =
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=";

fn text<'a>(item: &'a Value, field: &str) -> Result<&'a str> {
    item[field]
        .as_str()
        .with_context(|| format!("Missing string: {field}"))
}

// OpenAPI 3.0 uses Draft 4 constraints plus a nullable flag.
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

fn check(schema: &Value, components: &Value, data: &Value) -> Result<()> {
    ensure!(schema.is_object(), "Missing JSON schema");
    let mut root = schema.clone();
    root["components"] = components.clone();
    let validator = jsonschema::options()
        .with_draft(jsonschema::Draft::Draft4)
        .should_validate_formats(true)
        .build(&root)
        .map_err(|_| anyhow!("Invalid contract schema"))?;
    // Validation errors can contain account details. Report paths only.
    validator
        .validate(data)
        .map_err(|e| anyhow!("Schema mismatch at {} ({})", e.instance_path, e.schema_path))?;
    Ok(())
}

pub struct Suite {
    http: Client,
    api: String,
    token: String,
    specs: BTreeMap<String, Value>,
    pub results: BTreeMap<String, Value>,
}

impl Suite {
    pub fn new(http: Client, api: String, token: String) -> Result<Self> {
        let mut specs = BTreeMap::new();
        let mut results = BTreeMap::new();
        for (name, raw) in [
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
                if path == "/health" {
                    continue;
                }
                for method in methods.as_object().context("Missing methods")?.keys() {
                    let key = format!("{} {path}", method.to_uppercase());
                    ensure!(
                        results
                            .insert(key, json!({"service":name,"status":"skipped"}))
                            .is_none(),
                        "Duplicate operation"
                    );
                }
            }
            specs.insert(name.to_owned(), spec);
        }
        results.insert(
            "GET /health".into(),
            json!({"service":"gateway","status":"skipped"}),
        );
        Ok(Self {
            http,
            api,
            token,
            specs,
            results,
        })
    }

    fn request(&self, key: &str, params: &[(&str, &str)], body: Value) -> Result<Value> {
        let (method, path) = key.split_once(' ').context("Missing HTTP method")?;
        if path == "/health" {
            let r = self.http.get(format!("{}/health", self.api)).send()?;
            ensure!(
                r.status() == 200 && r.text()?.trim() == "ok",
                "Gateway unhealthy"
            );
            return Ok(Value::Null);
        }
        let spec = &self.specs[text(&self.results[key], "service")?];
        let op = &spec["paths"][path][method.to_lowercase()];
        let mut route = path.to_string();
        let mut query = vec![];
        for &(k, v) in params {
            let placeholder = format!("{{{k}}}");
            if route.contains(&placeholder) {
                ensure!(
                    !v.is_empty()
                        && !matches!(v, "." | "..")
                        && v.bytes()
                            .all(|c| c.is_ascii_alphanumeric() || b"-_.".contains(&c)),
                    "Invalid path value"
                );
                route = route.replace(&placeholder, v);
            } else {
                query.push((k, v));
            }
        }
        ensure!(!route.contains('{'), "Missing path parameter");
        let mut req = self
            .http
            .request(
                Method::from_bytes(method.as_bytes())?,
                format!("{}{route}", self.api),
            )
            .bearer_auth(&self.token);
        if !query.is_empty() {
            req = req.query(&query);
        }
        let content = &op["requestBody"]["content"];
        if content.get("multipart/form-data").is_some() {
            let image = Part::bytes(STANDARD.decode(PNG)?)
                .file_name("pixel.png")
                .mime_str("image/png")?;
            let form = if path == "/api/assets" {
                Form::new()
                    .text("name", text(&body, "name")?.to_owned())
                    .text("code", text(&body, "code")?.to_owned())
                    .part("image", image)
            } else {
                Form::new().part("file", image)
            };
            req = req.multipart(form);
        } else if !body.is_null() {
            check(
                &content["application/json"]["schema"],
                &spec["components"],
                &body,
            )?;
            req = req.json(&body);
        } else if method == "POST" {
            req = req.header("Content-Length", "0");
        }
        let response = req.send()?;
        let status = response.status();
        let expected = &op["responses"][status.as_str()];
        ensure!(
            status.is_success() && expected.is_object(),
            "Unexpected HTTP {status}"
        );
        if status == 204 {
            ensure!(response.bytes()?.is_empty(), "Expected empty response");
            return Ok(Value::Null);
        }
        if path == "/api/assets/media/{file}" {
            ensure!(
                response
                    .headers()
                    .get("content-type")
                    .is_some_and(|v| v.as_bytes().starts_with(b"image/")),
                "Expected image"
            );
            let bytes = response.bytes()?;
            ensure!(bytes.starts_with(b"\x89PNG\r\n\x1a\n"), "Invalid PNG");
            if !route.ends_with("/pallet-jack-qr.png") {
                ensure!(
                    bytes.as_ref() == STANDARD.decode(PNG)?,
                    "Attachment mismatch"
                );
            }
            return Ok(Value::Null);
        }
        let data: Value = response.json()?;
        check(
            &expected["content"]["application/json"]["schema"],
            &spec["components"],
            &data,
        )?;
        Ok(data)
    }

    fn call(&mut self, key: &str, params: &[(&str, &str)], body: Value) -> Result<Value> {
        ensure!(self.results.contains_key(key), "Unknown operation {key}");
        let result = self.request(key, params, body);
        let row = self.results.get_mut(key).unwrap();
        row["attempts"] = json!(row["attempts"].as_u64().unwrap_or(0) + 1);
        if let Err(e) = &result {
            row["status"] = json!("failed");
            row["error"] = json!(e.to_string());
        } else if row["status"] != "failed" {
            row["status"] = json!("passed");
        }
        result.with_context(|| key.to_owned())
    }

    fn get(&mut self, key: &str, params: &[(&str, &str)]) -> Result<Value> {
        self.call(key, params, Value::Null)
    }

    fn post(&mut self, key: &str, body: Value) -> Result<Value> {
        self.call(key, &[], body)
    }

    pub fn execute(&mut self, local: bool, seed: u64) -> Result<()> {
        self.get("GET /health", &[])?;
        for key in [
            "GET /api/identity/directory",
            "GET /api/identity/users",
            "GET /api/collaboration/directory",
            "GET /api/collaboration/presence",
            "GET /api/reporting/dashboard",
        ] {
            self.get(key, &[])?;
        }
        let tasks = self.get("GET /api/tasks", &[])?;
        if let Some(id) = tasks[0]["id"].as_str() {
            self.get("GET /api/tasks/{id}", &[("id", id)])?;
            self.get("GET /api/collaboration/sessions", &[("executionId", id)])?;
        }
        let workflows = self.get("GET /api/workflows", &[])?;
        if let Some(id) = workflows[0]["id"].as_str() {
            self.get("GET /api/workflows/{id}", &[("id", id)])?;
        }
        if let Some(w) = workflows
            .as_array()
            .context("Expected workflows")?
            .iter()
            .find(|w| w["version"].as_u64().unwrap_or(0) > 0)
        {
            self.get(
                "GET /api/workflows/{id}/versions/{version}",
                &[
                    ("id", text(w, "id")?),
                    ("version", &w["version"].to_string()),
                ],
            )?;
        }
        let assets = self.get("GET /api/assets", &[])?;
        if let Some(id) = assets[0]["id"].as_str() {
            self.get("GET /api/assets/{id}", &[("id", id)])?;
        }
        if let Some(code) = assets
            .as_array()
            .context("Expected assets")?
            .iter()
            .filter_map(|a| a["code"].as_str())
            .find(|s| !s.is_empty())
        {
            self.get("GET /api/assets/resolve", &[("code", code)])?;
        }
        self.get(
            "GET /api/assets/media/{file}",
            &[("file", "pallet-jack-qr.png")],
        )?;
        if local {
            self.lifecycle(seed)?;
        }
        Ok(())
    }

    fn lifecycle(&mut self, seed: u64) -> Result<()> {
        let tag = format!("check{}", &Uuid::new_v4().simple().to_string()[..12]);
        let title = format!(
            "{tag} {}",
            ["– inspection", "· stock", "/ rack 12"][(seed % 3) as usize]
        );
        let password = || format!("{}Aa1!", Uuid::new_v4().simple());
        let mut profile = json!({"username":tag,"password":password(),"firstName":"Contract","lastName":"Check","enabled":true,"roles":["worker"]});
        let user = self.post("POST /api/identity/users", profile.clone())?;
        let user_id = [("id", text(&user, "id")?)];
        profile
            .as_object_mut()
            .unwrap()
            .retain(|k, _| k != "username" && k != "password");
        profile["lastName"] = json!("Updated");
        self.call("PUT /api/identity/users/{id}", &user_id, profile)?;
        self.call(
            "PUT /api/identity/users/{id}/password",
            &user_id,
            json!({"password":password()}),
        )?;
        let asset = self.post("POST /api/assets", json!({"name":title,"code":tag}))?;
        let asset_id = [("id", text(&asset, "id")?)];
        self.get("GET /api/assets/{id}", &asset_id)?;
        let scan = self.get(
            "GET /api/assets/resolve",
            &[("code", text(&asset, "code")?)],
        )?;
        ensure!(scan["id"] == asset["id"], "QR lookup mismatch");
        let media = self.post("POST /api/assets/attachments", Value::Null)?;
        let file = text(&media, "src")?
            .rsplit('/')
            .next()
            .context("Missing attachment name")?;
        self.get("GET /api/assets/media/{file}", &[("file", file)])?;
        let mut draft = json!({"title":title,"steps":[
            {"kind":"scan","title":"Scan","instruction":"Read code","assetId":asset["id"]},
            {"kind":"ack","title":"Inspect","instruction":"Confirm"},
            {"kind":"ack","title":"Finish","instruction":"Finish"}]});
        let workflow = self.post("POST /api/workflows", draft.clone())?;
        let wid = text(&workflow, "id")?;
        let workflow_id = [("id", wid)];
        draft["title"] = json!(format!("{title} v1"));
        self.call("PUT /api/workflows/{id}", &workflow_id, draft)?;
        self.get("GET /api/workflows/{id}", &workflow_id)?;
        let published = self.call(
            "POST /api/workflows/{id}/publish",
            &workflow_id,
            Value::Null,
        )?;
        let version = &published["version"];
        self.get(
            "GET /api/workflows/{id}/versions/{version}",
            &[("id", wid), ("version", &version.to_string())],
        )?;
        let assign = |worker: &str| json!({"workflowId":wid,"version":version,"operatorName":worker,"title":title});
        let first = self.post("POST /api/tasks", assign(&tag))?;
        self.post(
            "POST /api/tasks/reassign",
            json!({"taskIds":[first["id"]],"operatorName":"manager"}),
        )?;
        self.post("POST /api/tasks/cancel", json!({"taskIds":[first["id"]]}))?;
        let task = self.post("POST /api/tasks", assign("manager"))?;
        let id = text(&task, "id")?;
        self.get("GET /api/tasks/{id}", &[("id", id)])?;
        self.get("GET /api/collaboration/sessions", &[("executionId", id)])?;
        let step = |i: u32| json!({"taskId":id,"stepIndex":i});
        let mut qr = step(0);
        qr["code"] = asset["code"].clone();
        ensure!(
            self.post("POST /api/execution/validate-qr", qr)?["stepIndex"] == 1,
            "Scan did not advance"
        );
        self.post("POST /api/execution/pause", step(1))?;
        self.post("POST /api/execution/resume", step(1))?;
        ensure!(
            self.post("POST /api/execution/complete-step", step(1))?["stepIndex"] == 2,
            "Step did not advance"
        );
        self.post("POST /api/execution/previous", step(2))?;
        self.post("POST /api/execution/cancel", step(1))?;
        let last = self.post("POST /api/tasks", assign("manager"))?;
        self.post("POST /api/tasks/delete", json!({"taskIds":[last["id"]]}))?;
        self.call("DELETE /api/workflows/{id}", &workflow_id, Value::Null)?;
        self.call("DELETE /api/assets/{id}", &asset_id, Value::Null)?;
        self.call("DELETE /api/identity/users/{id}", &user_id, Value::Null)?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn contracts_cover_all_operations() {
        let suite = Suite::new(Client::new(), "".into(), "".into()).unwrap();
        assert_eq!(suite.results.len(), 37);
        assert_eq!(
            suite
                .results
                .keys()
                .filter(|k| k.starts_with("GET "))
                .count(),
            16
        );
    }
    #[test]
    fn openapi_examples_match_their_models() -> Result<()> {
        let suite = Suite::new(Client::new(), String::new(), String::new())?;
        for (service, spec) in &suite.specs {
            let models = spec["components"]["schemas"]
                .as_object()
                .context("Missing models")?;
            for (name, schema) in models {
                if let Some(example) = schema.get("example") {
                    check(schema, &spec["components"], example)
                        .with_context(|| format!("{service}: {name}"))?;
                }
            }
        }
        Ok(())
    }
    #[test]
    fn nullable_refs_and_wrong_types() {
        let mut schema = json!({"nullable":true,"$ref":"#/components/schemas/Index"});
        normalize(&mut schema);
        let defs = json!({"schemas":{"Index":{"type":"integer"}}});
        assert!(check(&schema, &defs, &Value::Null).is_ok());
        assert!(check(&schema, &defs, &json!(1)).is_ok());
        assert!(check(&schema, &defs, &json!("1")).is_err());
    }
}
