use crate::contracts::{validate_json, Contracts};
use anyhow::{anyhow, ensure, Context, Result};
use reqwest::{blocking::Client, header::HeaderMap, Method};
use serde_json::Value;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Instant;

pub enum Payload {
    Empty,
    Json(Value),
    Form(Vec<(&'static str, String)>),
    Raw(Vec<u8>),
}

pub struct Resp {
    pub status: u16,
    pub headers: HeaderMap,
    pub bytes: Vec<u8>,
}

impl Resp {
    pub fn json(&self) -> Result<Value> {
        serde_json::from_slice(&self.bytes).context("Invalid JSON response")
    }

    pub fn text(&self) -> String {
        String::from_utf8_lossy(&self.bytes).into_owned()
    }

    pub fn header(&self, name: &str) -> Option<&str> {
        self.headers.get(name).and_then(|value| value.to_str().ok())
    }
}

pub struct Api {
    http: Client,
    pub base: String,
    pub site: String,
    pub auth: String,
    pub token: String,
    pub username: String,
    pub contracts: Contracts,
    requests: AtomicU64,
    failed_requests: AtomicU64,
    request_nanos: AtomicU64,
}

impl Api {
    pub fn new(
        http: Client,
        base: String,
        site: String,
        auth: String,
        username: String,
    ) -> Result<Self> {
        Ok(Self {
            http,
            base,
            site,
            auth,
            token: String::new(),
            username,
            contracts: Contracts::load()?,
            requests: AtomicU64::new(0),
            failed_requests: AtomicU64::new(0),
            request_nanos: AtomicU64::new(0),
        })
    }

    pub fn send(
        &self,
        method: &str,
        url: &str,
        token: Option<&str>,
        headers: &[(&str, &str)],
        payload: Payload,
    ) -> Result<Resp> {
        let method = Method::from_bytes(method.as_bytes())?;
        let mut req = self.http.request(method.clone(), url);
        if let Some(token) = token {
            req = req.bearer_auth(token);
        }
        for (key, value) in headers {
            req = req.header(*key, *value);
        }
        match payload {
            Payload::Json(value) => req = req.json(&value),
            Payload::Form(pairs) => req = req.form(&pairs),
            Payload::Raw(bytes) => req = req.body(bytes),
            Payload::Empty => {
                if matches!(method.as_str(), "POST" | "PUT" | "PATCH") {
                    req = req.header("Content-Length", "0");
                }
            }
        }
        let started = Instant::now();
        self.requests.fetch_add(1, Ordering::Relaxed);
        let outcome = (|| {
            let response = req.send().map_err(|e| anyhow!("{}", e.without_url()))?;
            let status = response.status().as_u16();
            let headers = response.headers().clone();
            let bytes = response.bytes()?.to_vec();
            Ok(Resp {
                status,
                headers,
                bytes,
            })
        })();
        let elapsed = started.elapsed().as_nanos().min(u64::MAX as u128) as u64;
        self.request_nanos.fetch_add(elapsed, Ordering::Relaxed);
        if outcome.is_err() {
            self.failed_requests.fetch_add(1, Ordering::Relaxed);
        }
        outcome
    }

    pub fn request_count(&self) -> u64 {
        self.requests.load(Ordering::Relaxed)
    }

    pub fn failed_request_count(&self) -> u64 {
        self.failed_requests.load(Ordering::Relaxed)
    }

    pub fn request_total_ms(&self) -> f64 {
        self.request_nanos.load(Ordering::Relaxed) as f64 / 1_000_000.0
    }

    pub fn mean_request_ms(&self) -> Option<f64> {
        let count = self.request_count();
        (count > 0).then(|| self.request_total_ms() / count as f64)
    }

    pub fn api_url(&self, path: &str) -> String {
        format!("{}{}", self.base, path)
    }

    pub fn call(
        &self,
        key: &str,
        method: &str,
        path: &str,
        payload: Payload,
        expected: &[u16],
    ) -> Result<Value> {
        self.call_as(key, method, path, Some(&self.token), &[], payload, expected)
    }

    #[allow(clippy::too_many_arguments)]
    pub fn call_as(
        &self,
        key: &str,
        method: &str,
        path: &str,
        token: Option<&str>,
        headers: &[(&str, &str)],
        payload: Payload,
        expected: &[u16],
    ) -> Result<Value> {
        let resp = self.send(method, &self.api_url(path), token, headers, payload)?;
        self.expect(key, resp, expected)
    }

    pub fn check_documented(&self, key: &str, resp: &Resp, expected: &[u16]) -> Result<()> {
        ensure!(
            expected.contains(&resp.status),
            "HTTP {} (expected {})",
            resp.status,
            expected
                .iter()
                .map(u16::to_string)
                .collect::<Vec<_>>()
                .join("/")
        );
        ensure!(
            self.contracts.is_documented(key, resp.status),
            "Undocumented HTTP {} for {key}",
            resp.status
        );
        Ok(())
    }

    pub fn expect(&self, key: &str, resp: Resp, expected: &[u16]) -> Result<Value> {
        self.check_documented(key, &resp, expected)?;
        if resp.status == 204 {
            ensure!(resp.bytes.is_empty(), "Expected empty 204 body");
            return Ok(Value::Null);
        }
        if resp.status == 401 {
            return Ok(Value::Null);
        }
        if resp.status >= 400 {
            // Service error responses use the ApiError envelope.
            let content = resp
                .header("content-type")
                .unwrap_or("")
                .to_ascii_lowercase();
            ensure!(
                content.contains("application/json"),
                "Expected JSON error content type, got {:?}",
                resp.header("content-type")
            );
            ensure!(!resp.bytes.is_empty(), "Expected JSON error body");
            let data = resp.json()?;
            let valid = data.as_object().is_some_and(|object| {
                object.len() == 1
                    && object
                        .get("error")
                        .and_then(Value::as_str)
                        .is_some_and(|message| !message.is_empty())
            });
            ensure!(valid, "Invalid error envelope");
            return Ok(Value::Null);
        }
        match self.contracts.json_schema(key, resp.status)? {
            Some(schema) => {
                let content = resp
                    .header("content-type")
                    .unwrap_or("")
                    .to_ascii_lowercase();
                ensure!(
                    content.contains("application/json"),
                    "Expected JSON content type, got {:?}",
                    resp.header("content-type")
                );
                let data = resp
                    .json()
                    .with_context(|| format!("HTTP {} body", resp.status))?;
                validate_json(&schema, &data)?;
                Ok(data)
            }
            None => Ok(Value::Null),
        }
    }
}

pub fn segment(value: &str) -> Result<&str> {
    ensure!(
        !value.is_empty()
            && !matches!(value, "." | "..")
            && value
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"-_.".contains(&c)),
        "Invalid path value"
    );
    Ok(value)
}

pub fn encode_query(value: &str) -> String {
    let mut out = String::new();
    for byte in value.bytes() {
        if byte.is_ascii_alphanumeric() || b"-_.~".contains(&byte) {
            out.push(byte as char);
        } else {
            out.push_str(&format!("%{byte:02X}"));
        }
    }
    out
}

// Minimal multipart encoder so the CLI does not need reqwest's multipart feature.
pub fn multipart(
    fields: &[(&str, &str)],
    files: &[(&str, &str, &str, &[u8])],
) -> (String, Vec<u8>) {
    let boundary = "----fieldwork-conformance-boundary-7d3f2a";
    let mut body = Vec::new();
    for (name, value) in fields {
        body.extend_from_slice(format!("--{boundary}\r\n").as_bytes());
        body.extend_from_slice(
            format!("Content-Disposition: form-data; name=\"{name}\"\r\n\r\n").as_bytes(),
        );
        body.extend_from_slice(value.as_bytes());
        body.extend_from_slice(b"\r\n");
    }
    for (field, filename, mime, data) in files {
        body.extend_from_slice(format!("--{boundary}\r\n").as_bytes());
        body.extend_from_slice(
            format!(
                "Content-Disposition: form-data; name=\"{field}\"; filename=\"{filename}\"\r\n"
            )
            .as_bytes(),
        );
        body.extend_from_slice(format!("Content-Type: {mime}\r\n\r\n").as_bytes());
        body.extend_from_slice(data);
        body.extend_from_slice(b"\r\n");
    }
    body.extend_from_slice(format!("--{boundary}--\r\n").as_bytes());
    (format!("multipart/form-data; boundary={boundary}"), body)
}
