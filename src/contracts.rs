use anyhow::{anyhow, ensure, Context, Result};
use serde_json::{json, Value};
use std::collections::BTreeMap;

const SOURCES: [(&str, &str); 6] = [
    ("asset", include_str!("../contracts/asset.json")),
    ("workflow", include_str!("../contracts/workflow.json")),
    ("identity", include_str!("../contracts/identity.json")),
    ("execution", include_str!("../contracts/execution.json")),
    (
        "collaboration",
        include_str!("../contracts/collaboration.json"),
    ),
    ("reporting", include_str!("../contracts/reporting.json")),
];

// OpenAPI 3.0 extends Draft 4 with a nullable flag.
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

#[derive(Clone)]
pub struct Operation {
    pub service: String,
    pub method: String,
    pub path: String,
    pub doc: Value,
    components: Value,
}

pub struct Contracts {
    pub ops: BTreeMap<String, Operation>,
}

impl Contracts {
    pub fn load() -> Result<Self> {
        let mut ops = BTreeMap::new();
        for (service, raw) in SOURCES {
            let mut spec: Value = serde_json::from_str(raw)?;
            normalize(&mut spec);
            let components = spec["components"].clone();
            for (path, methods) in spec["paths"].as_object().context("Missing paths")? {
                if path == "/health" {
                    continue;
                }
                for (method, doc) in methods.as_object().context("Missing methods")? {
                    let method = method.to_uppercase();
                    let key = format!("{method} {path}");
                    ensure!(
                        ops.insert(
                            key.clone(),
                            Operation {
                                service: service.to_owned(),
                                method: method.clone(),
                                path: path.clone(),
                                doc: doc.clone(),
                                components: components.clone(),
                            },
                        )
                        .is_none(),
                        "Duplicate operation {key}"
                    );
                }
            }
        }
        Ok(Self { ops })
    }

    pub fn is_documented(&self, key: &str, status: u16) -> bool {
        self.ops
            .get(key)
            .is_some_and(|op| !op.doc["responses"][status.to_string()].is_null())
    }

    pub fn json_schema(&self, key: &str, status: u16) -> Result<Option<Value>> {
        let op = self
            .ops
            .get(key)
            .with_context(|| format!("Unknown operation {key}"))?;
        let response = &op.doc["responses"][status.to_string()];
        ensure!(!response.is_null(), "Undocumented HTTP {status} for {key}");
        let Some(schema) = response.pointer("/content/application~1json/schema") else {
            return Ok(None);
        };
        if !schema.is_object() {
            return Ok(None);
        }
        let mut root = schema.clone();
        root["components"] = op.components.clone();
        Ok(Some(root))
    }
}

pub fn validate_json(schema: &Value, data: &Value) -> Result<()> {
    let validator = jsonschema::options()
        .with_draft(jsonschema::Draft::Draft4)
        .should_validate_formats(true)
        .build(schema)
        .map_err(|_| anyhow!("Invalid contract schema"))?;
    validator
        .validate(data)
        .map_err(|e| anyhow!("Schema mismatch at {} ({})", e.instance_path, e.schema_path))?;
    Ok(())
}
