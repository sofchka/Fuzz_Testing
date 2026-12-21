//! Offline exercise. Generated data stays inside this module; no network transport.
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use std::{collections::BTreeMap, fs, panic::catch_unwind, path::PathBuf, thread, time::Duration};

// Independent example handler. The two demonstration defects are opt-in.
fn parcel(input: &Value, faults: bool) -> u16 {
    let Some(label) = input["label"].as_str() else {
        return 400;
    };
    let Some(count) = input["count"].as_i64() else {
        return 400;
    };
    if faults && count == 21 {
        panic!("synthetic count fault")
    }
    if input["fragile"].is_boolean()
        && (1..=20).contains(&count)
        && (1..=12).contains(&label.chars().count())
        && (faults || input.as_object().unwrap().len() == 3)
    {
        201
    } else {
        400
    }
}

fn cases(schema: &Value, base: &Value, mut seed: u64) -> Result<Vec<(String, Value)>> {
    let mut cases = vec![("baseline".into(), base.clone())];
    let mut extra = base.clone();
    extra["extra"] = json!(true);
    cases.push(("extra property".into(), extra));
    for (field, rules) in schema["properties"]
        .as_object()
        .context("Parcel properties")?
    {
        let mut omitted = base.clone();
        omitted
            .as_object_mut()
            .context("Parcel example")?
            .remove(field);
        cases.push((format!("{field}: missing"), omitted));
        let mut variants = vec![("null", Value::Null), ("object", json!({}))];
        seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1);
        match rules["type"].as_str() {
            Some("integer") => {
                let lo = rules["minimum"].as_i64().context("minimum")?;
                let hi = rules["maximum"].as_i64().context("maximum")?;
                variants.extend([
                    ("lower", json!(lo)),
                    ("upper", json!(hi)),
                    ("below", json!(lo - 1)),
                    ("above", json!(hi + 1)),
                    ("sample", json!(lo + (seed % ((hi - lo + 1) as u64)) as i64)),
                ]);
            }
            Some("string") => {
                let max = rules["maxLength"].as_u64().context("maxLength")? as usize;
                variants.extend([
                    ("empty", json!("")),
                    ("upper", json!("é".repeat(max))),
                    ("above", json!("x".repeat(max + 1))),
                    ("sample", json!(format!("B{:06}", seed % 1000000))),
                ]);
            }
            Some("boolean") => {
                variants.extend([("false", json!(false)), ("string", json!("true"))])
            }
            _ => anyhow::bail!("Unsupported fixture field"),
        }
        for (label, value) in variants {
            let mut input = base.clone();
            input[field] = value;
            cases.push((format!("{field}: {label}"), input));
        }
    }
    Ok(cases)
}

pub fn worker(seed: u64, rounds: u64, faults: bool, path: PathBuf) -> Result<()> {
    let doc: Value = serde_json::from_str(include_str!("../fixtures/parcel.json"))?;
    let media = &doc["paths"]["/parcels"]["post"]["requestBody"]["content"]["application/json"];
    let pointer = media["schema"]["$ref"]
        .as_str()
        .and_then(|s| s.strip_prefix('#'))
        .context("Parcel reference")?;
    let schema = doc.pointer(pointer).context("Parcel schema")?;
    let validator = jsonschema::options()
        .with_draft(jsonschema::Draft::Draft4)
        .build(schema)?;
    let mut totals = BTreeMap::<&str, u64>::new();
    let mut round = 0u64;
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    loop {
        let current = seed.wrapping_add(round);
        let mut findings = vec![];
        for (case, input) in cases(schema, &media["example"], current)? {
            let expected = if validator.is_valid(&input) { 201 } else { 400 };
            let actual = catch_unwind(|| parcel(&input, faults)).ok();
            let kind = match actual {
                None => "panic",
                Some(code) if code == expected => "matched",
                Some(201) => "accepted_invalid",
                _ => "rejected_valid",
            };
            *totals.entry(kind).or_default() += 1;
            if kind != "matched" {
                findings.push(json!({"case":case,"kind":kind,"expected":expected,"actual":actual,"seed":current}));
            }
        }
        round += 1;
        let summary = json!({"mode":"offline parcel fixture","seed":seed,"rounds":round,
            "demo_faults":faults,"totals":totals,"findings":findings});
        fs::write(&path, serde_json::to_vec_pretty(&summary)?)?;
        println!(
            "Round {round}, seed {current}: {totals:?} → {}",
            path.display()
        );
        ensure!(findings.is_empty(), "{} synthetic findings", findings.len());
        if round == rounds {
            return Ok(());
        }
        if rounds == 0 {
            thread::sleep(Duration::from_secs(1));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn detects_both_demo_defects() -> Result<()> {
        let temp = tempfile::tempdir()?;
        let report = temp.path().join("test.json");
        worker(42, 2, false, report.clone())?;
        assert!(worker(42, 1, true, report.clone()).is_err());
        let summary: Value = serde_json::from_slice(&fs::read(report)?)?;
        assert_eq!(summary["totals"]["accepted_invalid"], 1);
        assert_eq!(summary["totals"]["panic"], 1);
        Ok(())
    }
}
