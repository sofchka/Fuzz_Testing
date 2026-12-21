use crate::{
    http::{encode_query, multipart, Api, Payload},
    token_request, Suite,
};
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use std::time::{SystemTime, UNIX_EPOCH};

const TINY_PNG: &[u8] = &[
    137, 80, 78, 71, 13, 10, 26, 10, 0, 0, 0, 13, 73, 72, 68, 82, 0, 0, 0, 1, 0, 0, 0, 1, 8, 4, 0,
    0, 0, 181, 28, 12, 2, 0, 0, 0, 11, 73, 68, 65, 84, 120, 218, 99, 100, 248, 15, 0, 1, 5, 1, 1,
    39, 24, 227, 102, 0, 0, 0, 0, 73, 69, 78, 68, 174, 66, 96, 130,
];

fn unique_suffix() -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_nanos() as u64)
        .unwrap_or_default();
    format!("{:x}{:x}", nanos & 0xffff_fffff, std::process::id())
}

fn get_task(api: &Api, id: &str) -> Result<Value> {
    api.call(
        "GET /api/tasks/{id}",
        "GET",
        &format!("/api/tasks/{id}"),
        Payload::Empty,
        &[200],
    )
}

fn read_media(api: &Api, src: &str) -> Result<Vec<u8>> {
    let url = if src.starts_with("http://") || src.starts_with("https://") {
        src.to_owned()
    } else {
        api.api_url(src)
    };
    let resp = api.send("GET", &url, None, &[], Payload::Empty)?;
    api.check_documented("GET /api/assets/media/{file}", &resp, &[200])?;
    ensure!(
        resp.header("content-type")
            .is_some_and(|value| value.to_ascii_lowercase().starts_with("image/png")),
        "Expected PNG media for {src}"
    );
    Ok(resp.bytes)
}

fn create_task(suite: &mut Suite, key: &str, workflow_id: &str, title: &str) -> Option<String> {
    suite.run(key, "execution", |api| {
        let body = json!({
            "workflowId": workflow_id,
            "version": 1,
            "operatorName": api.username.as_str(),
            "title": title
        });
        let task = api.call(
            "POST /api/tasks",
            "POST",
            "/api/tasks",
            Payload::Json(body),
            &[201],
        )?;
        ensure!(
            task["status"].as_str() == Some("assigned"),
            "Unexpected task status {}",
            task["status"]
        );
        ensure!(task["stepIndex"] == 0, "Unexpected step index");
        ensure!(
            task["workflowId"].as_str() == Some(workflow_id),
            "Unexpected workflowId {}",
            task["workflowId"]
        );
        ensure!(
            task["version"] == 1,
            "Unexpected version {}",
            task["version"]
        );
        ensure!(
            task["operatorName"].as_str() == Some(api.username.as_str()),
            "Unexpected operatorName {}",
            task["operatorName"]
        );
        ensure!(
            task["title"].as_str() == Some(title),
            "Unexpected task title {}",
            task["title"]
        );
        ensure!(
            task["steps"]
                .as_array()
                .is_some_and(|steps| steps.len() == 2),
            "Expected two pinned steps"
        );
        task["id"]
            .as_str()
            .map(str::to_owned)
            .context("Missing task id")
    })
}

pub fn run_write(suite: &mut Suite) {
    let suffix = unique_suffix();
    let username = format!("conf-{suffix}");
    let email = format!("{username}@fieldwork.test");
    let initial_password = format!("Conf-{suffix}-Init1");
    let new_password = format!("Conf-{suffix}-Next2");
    let asset_name = format!("Conformance asset {suffix}");
    let asset_code = format!("WH:CONF-{suffix}");
    let draft_title = format!("Conformance inspection {suffix}");
    let revised_title = format!("Conformance inspection {suffix} revised");
    let second_title = format!("Conformance inspection {suffix} v2");
    let empty_title = format!("Conformance empty {suffix}");

    let mut asset_id: Option<String> = None;
    let mut asset_qr_url: Option<String> = None;
    let mut workflow_id: Option<String> = None;
    let mut empty_workflow_deleted = false;

    // Identity lifecycle.
    let user_id = suite.run(
        "Write: POST /api/identity/users creates user",
        "identity",
        |api| {
            let body = json!({
                "username": &username,
                "firstName": "Conformance",
                "lastName": "Tester",
                "email": &email,
                "enabled": true,
                "password": &initial_password,
                "roles": ["worker"]
            });
            let user = api.call(
                "POST /api/identity/users",
                "POST",
                "/api/identity/users",
                Payload::Json(body),
                &[201],
            )?;
            ensure!(
                user["username"].as_str() == Some(username.as_str()),
                "Unexpected username {}",
                user["username"]
            );
            ensure!(user["enabled"] == true, "Created user is not enabled");
            ensure!(
                user["roles"]
                    .as_array()
                    .is_some_and(|roles| roles.iter().any(|role| role == "worker")),
                "Created user lacks the worker role"
            );
            ensure!(
                user["id"].as_str().is_some_and(|id| !id.is_empty()),
                "Missing user id"
            );
            Ok(user["id"].as_str().unwrap_or_default().to_owned())
        },
    );

    if user_id.is_some() {
        suite.run(
            "Write: POST /api/identity/users rejects duplicate username",
            "identity",
            |api| {
                let body = json!({
                    "username": &username,
                    "firstName": "Conformance",
                    "lastName": "Duplicate",
                    "email": &email,
                    "enabled": true,
                    "password": "conformance-pass",
                    "roles": ["worker"]
                });
                api.call(
                    "POST /api/identity/users",
                    "POST",
                    "/api/identity/users",
                    Payload::Json(body),
                    &[409],
                )?;
                Ok(())
            },
        );
    }

    if let Some(uid) = user_id.clone() {
        suite.run(
            "Write: PUT /api/identity/users/{id} updates display name",
            "identity",
            |api| {
                let body = json!({
                    "firstName": "Updated",
                    "lastName": "Tester",
                    "email": &email,
                    "enabled": true,
                    "roles": ["worker"]
                });
                let user = api.call(
                    "PUT /api/identity/users/{id}",
                    "PUT",
                    &format!("/api/identity/users/{uid}"),
                    Payload::Json(body),
                    &[200],
                )?;
                ensure!(
                    user["id"].as_str() == Some(uid.as_str()),
                    "Unexpected user id"
                );
                ensure!(
                    user["firstName"].as_str() == Some("Updated"),
                    "Unexpected firstName {}",
                    user["firstName"]
                );
                ensure!(
                    user["roles"].as_array().is_some_and(
                        |roles| roles.len() == 1 && roles[0].as_str() == Some("worker")
                    ),
                    "Unexpected roles {}",
                    user["roles"]
                );
                Ok(())
            },
        );
        suite.run(
            "Write: PUT /api/identity/users/{id}/password sets new password",
            "identity",
            |api| {
                api.call(
                    "PUT /api/identity/users/{id}/password",
                    "PUT",
                    &format!("/api/identity/users/{uid}/password"),
                    Payload::Json(json!({"password": &new_password})),
                    &[204],
                )?;
                let resp = token_request(api, &username, &new_password)?;
                ensure!(
                    resp.status == 200,
                    "Login with updated password returned HTTP {}: {}",
                    resp.status,
                    resp.text().trim()
                );
                let data = resp.json()?;
                ensure!(
                    data["access_token"]
                        .as_str()
                        .is_some_and(|token| !token.is_empty()),
                    "Missing access token for updated user"
                );
                Ok(())
            },
        );
        suite.run(
            "Write: GET /api/identity/users lists updated user",
            "identity",
            |api| {
                let users = api.call(
                    "GET /api/identity/users",
                    "GET",
                    "/api/identity/users",
                    Payload::Empty,
                    &[200],
                )?;
                let found = users
                    .as_array()
                    .and_then(|list| {
                        list.iter()
                            .find(|user| user["id"].as_str() == Some(uid.as_str()))
                    })
                    .context("Created user missing from list")?;
                ensure!(
                    found["firstName"].as_str() == Some("Updated"),
                    "Listed firstName is stale: {}",
                    found["firstName"]
                );
                ensure!(found["enabled"] == true, "Listed user is disabled");
                Ok(())
            },
        );
    }

    // Asset lifecycle. Deletion happens during cleanup after task execution.
    if let Some((id, qr_url)) = suite.run(
        "Write: POST /api/assets registers asset with image",
        "asset",
        |api| {
            let (content_type, body) = multipart(
                &[("name", &asset_name), ("code", &asset_code)],
                &[("image", "conformance.png", "image/png", TINY_PNG)],
            );
            let resp = api.send(
                "POST",
                &api.api_url("/api/assets"),
                Some(&api.token),
                &[("Content-Type", content_type.as_str())],
                Payload::Raw(body),
            )?;
            let asset = api.expect("POST /api/assets", resp, &[201])?;
            ensure!(
                asset["name"].as_str() == Some(asset_name.as_str()),
                "Unexpected asset name {}",
                asset["name"]
            );
            ensure!(
                asset["code"].as_str() == Some(asset_code.as_str()),
                "Unexpected asset code {}",
                asset["code"]
            );
            let id = asset["id"]
                .as_str()
                .filter(|value| !value.is_empty())
                .context("Missing asset id")?
                .to_owned();
            let qr_url = asset["qrUrl"].as_str().context("Missing qrUrl")?;
            ensure!(
                qr_url.starts_with("/api/assets/media/up-") && qr_url.ends_with("-image"),
                "Unexpected image URL {qr_url}"
            );
            ensure!(
                asset["modelUrl"] == ""
                    && asset["videoUrl"] == ""
                    && asset["qrUrl"] == json!(qr_url),
                "Unexpected media URLs"
            );
            Ok((id, qr_url.to_owned()))
        },
    ) {
        asset_id = Some(id);
        asset_qr_url = Some(qr_url);
    }

    if let Some(aid) = asset_id.clone() {
        suite.run(
            "Write: POST /api/assets rejects duplicate asset code",
            "asset",
            |api| {
                let (content_type, body) = multipart(
                    &[("name", "Conformance duplicate"), ("code", &asset_code)],
                    &[("image", "conformance.png", "image/png", TINY_PNG)],
                );
                let resp = api.send(
                    "POST",
                    &api.api_url("/api/assets"),
                    Some(&api.token),
                    &[("Content-Type", content_type.as_str())],
                    Payload::Raw(body),
                )?;
                api.expect("POST /api/assets", resp, &[409])?;
                Ok(())
            },
        );
        suite.run(
            "Write: GET /api/assets/{id} reads created asset",
            "asset",
            |api| {
                let asset = api.call(
                    "GET /api/assets/{id}",
                    "GET",
                    &format!("/api/assets/{aid}"),
                    Payload::Empty,
                    &[200],
                )?;
                ensure!(
                    asset["id"].as_str() == Some(aid.as_str()),
                    "Unexpected asset id"
                );
                ensure!(
                    asset["name"].as_str() == Some(asset_name.as_str()),
                    "Unexpected asset name"
                );
                ensure!(
                    asset["qrUrl"].as_str() == asset_qr_url.as_deref(),
                    "Unexpected qrUrl {}",
                    asset["qrUrl"]
                );
                Ok(())
            },
        );
        suite.run(
            "Write: GET /api/assets/resolve resolves created code",
            "asset",
            |api| {
                let asset = api.call(
                    "GET /api/assets/resolve",
                    "GET",
                    &format!("/api/assets/resolve?code={}", encode_query(&asset_code)),
                    Payload::Empty,
                    &[200],
                )?;
                ensure!(
                    asset["id"].as_str() == Some(aid.as_str()),
                    "Resolved a different asset: {}",
                    asset["id"]
                );
                Ok(())
            },
        );
        if let Some(qr_url) = asset_qr_url.clone() {
            suite.run(
                "Write: GET uploaded asset image is anonymous and matches upload",
                "asset",
                |api| {
                    let bytes = read_media(api, &qr_url)?;
                    ensure!(bytes == TINY_PNG, "Uploaded asset image bytes differ");
                    Ok(())
                },
            );
        }
        if let Some(src) = suite.run(
            "Write: POST /api/assets/attachments uploads step media",
            "asset",
            |api| {
                let (content_type, body) =
                    multipart(&[], &[("file", "conformance.png", "image/png", TINY_PNG)]);
                let resp = api.send(
                    "POST",
                    &api.api_url("/api/assets/attachments"),
                    Some(&api.token),
                    &[("Content-Type", content_type.as_str())],
                    Payload::Raw(body),
                )?;
                let media = api.expect("POST /api/assets/attachments", resp, &[201])?;
                let src = media["src"].as_str().context("Missing media src")?;
                ensure!(
                    src.starts_with("/api/assets/media/step-"),
                    "Unexpected attachment src {src}"
                );
                ensure!(
                    media["type"].as_str() == Some("image"),
                    "Unexpected media type {}",
                    media["type"]
                );
                Ok(src.to_owned())
            },
        ) {
            suite.run(
                "Write: GET uploaded attachment media is anonymous and matches upload",
                "asset",
                |api| {
                    let bytes = read_media(api, &src)?;
                    ensure!(bytes == TINY_PNG, "Uploaded attachment bytes differ");
                    Ok(())
                },
            );
        }
    }

    // Workflow lifecycle.
    if let Some(aid) = asset_id.clone() {
        workflow_id = suite.run(
            "Write: POST /api/workflows creates draft",
            "workflow",
            |api| {
                let body = json!({
                    "title": &draft_title,
                    "steps": [
                        {
                            "kind": "scan",
                            "title": "Scan the conformance asset",
                            "instruction": "Scan the bound test asset.",
                            "assetId": &aid
                        },
                        {
                            "kind": "ack",
                            "title": "Acknowledge the inspection",
                            "instruction": "Confirm the test inspection."
                        }
                    ]
                });
                let draft = api.call(
                    "POST /api/workflows",
                    "POST",
                    "/api/workflows",
                    Payload::Json(body),
                    &[201],
                )?;
                ensure!(
                    draft["title"].as_str() == Some(draft_title.as_str()),
                    "Unexpected draft title {}",
                    draft["title"]
                );
                ensure!(draft["version"] == 0, "New draft version should be 0");
                ensure!(
                    draft["steps"]
                        .as_array()
                        .is_some_and(|steps| steps.len() == 2),
                    "Expected two draft steps"
                );
                draft["id"]
                    .as_str()
                    .map(str::to_owned)
                    .context("Missing workflow id")
            },
        );
    }

    if let (Some(wid), Some(aid)) = (workflow_id.clone(), asset_id.clone()) {
        suite.run(
            "Write: PUT /api/workflows/{id} replaces draft",
            "workflow",
            |api| {
                let body = json!({
                    "title": &revised_title,
                    "steps": [
                        {
                            "kind": "scan",
                            "title": "Scan the conformance asset",
                            "instruction": "Scan the bound test asset.",
                            "assetId": &aid
                        },
                        {
                            "kind": "ack",
                            "title": "Acknowledge the inspection",
                            "instruction": "Confirm the test inspection."
                        }
                    ]
                });
                let draft = api.call(
                    "PUT /api/workflows/{id}",
                    "PUT",
                    &format!("/api/workflows/{wid}"),
                    Payload::Json(body),
                    &[200],
                )?;
                ensure!(
                    draft["title"].as_str() == Some(revised_title.as_str()),
                    "Draft title was not updated"
                );
                ensure!(draft["version"] == 0, "Draft version should remain 0");
                Ok(())
            },
        );
    }

    let empty_workflow_id = suite.run(
        "Write: POST /api/workflows creates empty draft for 422",
        "workflow",
        |api| {
            let body = json!({"title": &empty_title, "steps": []});
            let draft = api.call(
                "POST /api/workflows",
                "POST",
                "/api/workflows",
                Payload::Json(body),
                &[201],
            )?;
            ensure!(
                draft["steps"]
                    .as_array()
                    .is_some_and(|steps| steps.is_empty()),
                "Expected empty steps"
            );
            draft["id"]
                .as_str()
                .map(str::to_owned)
                .context("Missing empty workflow id")
        },
    );

    if let Some(eid) = empty_workflow_id.clone() {
        suite.run(
            "Write: POST /api/workflows/{id}/publish rejects empty draft",
            "workflow",
            |api| {
                api.call(
                    "POST /api/workflows/{id}/publish",
                    "POST",
                    &format!("/api/workflows/{eid}/publish"),
                    Payload::Empty,
                    &[422],
                )?;
                Ok(())
            },
        );
        empty_workflow_deleted = suite
            .run(
                "Write: DELETE /api/workflows/{id} removes empty workflow",
                "workflow",
                |api| {
                    api.call(
                        "DELETE /api/workflows/{id}",
                        "DELETE",
                        &format!("/api/workflows/{eid}"),
                        Payload::Empty,
                        &[204],
                    )?;
                    Ok(())
                },
            )
            .is_some();
        if empty_workflow_deleted {
            suite.run(
                "Write: GET removed empty workflow returns 404",
                "workflow",
                |api| {
                    api.call(
                        "GET /api/workflows/{id}",
                        "GET",
                        &format!("/api/workflows/{eid}"),
                        Payload::Empty,
                        &[404],
                    )?;
                    Ok(())
                },
            );
        }
    }

    if let Some(wid) = workflow_id.clone() {
        let published_v1 = suite
            .run(
                "Write: POST /api/workflows/{id}/publish publishes version 1",
                "workflow",
                |api| {
                    let doc = api.call(
                        "POST /api/workflows/{id}/publish",
                        "POST",
                        &format!("/api/workflows/{wid}/publish"),
                        Payload::Empty,
                        &[200],
                    )?;
                    ensure!(
                        doc["version"] == 1,
                        "Expected version 1, got {}",
                        doc["version"]
                    );
                    ensure!(
                        doc["title"].as_str() == Some(revised_title.as_str()),
                        "Unexpected published title {}",
                        doc["title"]
                    );
                    ensure!(
                        doc["steps"]
                            .as_array()
                            .is_some_and(|steps| steps.len() == 2),
                        "Expected two published steps"
                    );
                    Ok(())
                },
            )
            .is_some();
        if published_v1 {
            suite.run(
                "Write: GET /api/workflows/{id}/versions/{version} reads version 1",
                "workflow",
                |api| {
                    let doc = api.call(
                        "GET /api/workflows/{id}/versions/{version}",
                        "GET",
                        &format!("/api/workflows/{wid}/versions/1"),
                        Payload::Empty,
                        &[200],
                    )?;
                    ensure!(doc["version"] == 1, "Expected version 1");
                    ensure!(
                        doc["title"].as_str() == Some(revised_title.as_str()),
                        "Version 1 title mismatch"
                    );
                    Ok(())
                },
            );
            let aid = asset_id.clone().unwrap_or_default();
            suite.run(
                "Write: PUT /api/workflows/{id} edits draft after publish",
                "workflow",
                |api| {
                    let body = json!({
                        "title": &second_title,
                        "steps": [
                            {
                                "kind": "scan",
                                "title": "Scan the conformance asset",
                                "instruction": "Scan the bound test asset.",
                                "assetId": &aid
                            },
                            {
                                "kind": "ack",
                                "title": "Acknowledge the inspection",
                                "instruction": "Confirm the test inspection."
                            }
                        ]
                    });
                    let draft = api.call(
                        "PUT /api/workflows/{id}",
                        "PUT",
                        &format!("/api/workflows/{wid}"),
                        Payload::Json(body),
                        &[200],
                    )?;
                    ensure!(
                        draft["version"] == 1,
                        "Draft version should remain 1 after edit, got {}",
                        draft["version"]
                    );
                    ensure!(
                        draft["title"].as_str() == Some(second_title.as_str()),
                        "Draft title was not updated to v2"
                    );
                    Ok(())
                },
            );
            suite.run(
                "Write: POST /api/workflows/{id}/publish publishes version 2",
                "workflow",
                |api| {
                    let doc = api.call(
                        "POST /api/workflows/{id}/publish",
                        "POST",
                        &format!("/api/workflows/{wid}/publish"),
                        Payload::Empty,
                        &[200],
                    )?;
                    ensure!(
                        doc["version"] == 2,
                        "Expected version 2, got {}",
                        doc["version"]
                    );
                    ensure!(
                        doc["title"].as_str() == Some(second_title.as_str()),
                        "Unexpected version 2 title"
                    );
                    Ok(())
                },
            );
            suite.run(
                "Write: GET published version 1 remains immutable",
                "workflow",
                |api| {
                    let doc = api.call(
                        "GET /api/workflows/{id}/versions/{version}",
                        "GET",
                        &format!("/api/workflows/{wid}/versions/1"),
                        Payload::Empty,
                        &[200],
                    )?;
                    ensure!(
                        doc["title"].as_str() == Some(revised_title.as_str()),
                        "Version 1 title changed after editing the draft"
                    );
                    ensure!(doc["version"] == 1, "Version 1 number changed");
                    Ok(())
                },
            );
            suite.run(
                "Write: GET published version 2 has second snapshot",
                "workflow",
                |api| {
                    let doc = api.call(
                        "GET /api/workflows/{id}/versions/{version}",
                        "GET",
                        &format!("/api/workflows/{wid}/versions/2"),
                        Payload::Empty,
                        &[200],
                    )?;
                    ensure!(
                        doc["title"].as_str() == Some(second_title.as_str()),
                        "Version 2 title mismatch"
                    );
                    ensure!(doc["version"] == 2, "Version 2 number mismatch");
                    Ok(())
                },
            );
        }
    }

    // Task assignment and worker execution lifecycle.
    if let (Some(wid), Some(_)) = (workflow_id.clone(), asset_id.clone()) {
        if let Some(tid) = create_task(
            suite,
            "Write: POST /api/tasks assigns lifecycle task",
            &wid,
            &format!("Conformance task {suffix}"),
        ) {
            suite.run(
                "Write: GET /api/tasks/{id} reads assigned task",
                "execution",
                |api| {
                    let task = get_task(api, &tid)?;
                    ensure!(
                        task["id"].as_str() == Some(tid.as_str()),
                        "Unexpected task id"
                    );
                    ensure!(
                        task["status"].as_str() == Some("assigned"),
                        "Unexpected status {}",
                        task["status"]
                    );
                    ensure!(task["stepIndex"] == 0, "Unexpected step index");
                    Ok(())
                },
            );
            suite.run(
                "Write: POST /api/execution/validate-qr rejects unmatched asset",
                "execution",
                |api| {
                    let code = format!("WH:UNMATCHED-{suffix}");
                    api.call(
                        "POST /api/execution/validate-qr",
                        "POST",
                        "/api/execution/validate-qr",
                        Payload::Json(json!({"taskId": &tid, "stepIndex": 0, "code": code})),
                        &[422],
                    )?;
                    let task = get_task(api, &tid)?;
                    ensure!(
                        task["stepIndex"] == 0 && task["status"].as_str() == Some("assigned"),
                        "Failed scan changed task progress"
                    );
                    Ok(())
                },
            );
            suite.run(
                "Write: POST /api/execution/validate-qr advances on bound asset",
                "execution",
                |api| {
                    let progress = api.call(
                        "POST /api/execution/validate-qr",
                        "POST",
                        "/api/execution/validate-qr",
                        Payload::Json(json!({"taskId": &tid, "stepIndex": 0, "code": &asset_code})),
                        &[200],
                    )?;
                    ensure!(
                        progress["taskId"].as_str() == Some(tid.as_str()),
                        "Unexpected progress task id"
                    );
                    ensure!(
                        progress["stepIndex"] == 1,
                        "Expected step index 1, got {}",
                        progress["stepIndex"]
                    );
                    ensure!(
                        progress["status"].as_str() == Some("in_progress"),
                        "Unexpected progress status {}",
                        progress["status"]
                    );
                    Ok(())
                },
            );
            suite.run(
                "Write: POST /api/execution/pause pauses task at step 1",
                "execution",
                |api| {
                    api.call(
                        "POST /api/execution/pause",
                        "POST",
                        "/api/execution/pause",
                        Payload::Json(json!({"taskId": &tid, "stepIndex": 1})),
                        &[204],
                    )?;
                    let task = get_task(api, &tid)?;
                    ensure!(
                        task["status"].as_str() == Some("paused"),
                        "Task was not paused: {}",
                        task["status"]
                    );
                    ensure!(task["stepIndex"] == 1, "Pause changed the step index");
                    Ok(())
                },
            );
            suite.run(
                "Write: POST /api/execution/resume resumes paused task",
                "execution",
                |api| {
                    api.call(
                        "POST /api/execution/resume",
                        "POST",
                        "/api/execution/resume",
                        Payload::Json(json!({"taskId": &tid, "stepIndex": 1})),
                        &[204],
                    )?;
                    let task = get_task(api, &tid)?;
                    ensure!(
                        task["status"].as_str() == Some("in_progress"),
                        "Task was not resumed: {}",
                        task["status"]
                    );
                    Ok(())
                },
            );
            suite.run(
                "Write: POST /api/execution/previous rewinds to step 0",
                "execution",
                |api| {
                    api.call(
                        "POST /api/execution/previous",
                        "POST",
                        "/api/execution/previous",
                        Payload::Json(json!({"taskId": &tid, "stepIndex": 1})),
                        &[204],
                    )?;
                    let task = get_task(api, &tid)?;
                    ensure!(
                        task["stepIndex"] == 0,
                        "Task was not rewound: {}",
                        task["stepIndex"]
                    );
                    ensure!(
                        task["status"].as_str() == Some("in_progress"),
                        "Unexpected status after rewind: {}",
                        task["status"]
                    );
                    Ok(())
                },
            );
            suite.run(
                "Write: POST /api/execution/validate-qr advances again after rewind",
                "execution",
                |api| {
                    let progress = api.call(
                        "POST /api/execution/validate-qr",
                        "POST",
                        "/api/execution/validate-qr",
                        Payload::Json(json!({"taskId": &tid, "stepIndex": 0, "code": &asset_code})),
                        &[200],
                    )?;
                    ensure!(
                        progress["stepIndex"] == 1,
                        "Expected step index 1 after rewind, got {}",
                        progress["stepIndex"]
                    );
                    Ok(())
                },
            );
            suite.run(
                "Write: POST /api/execution/complete-step completes acknowledgement",
                "execution",
                |api| {
                    let progress = api.call(
                        "POST /api/execution/complete-step",
                        "POST",
                        "/api/execution/complete-step",
                        Payload::Json(json!({"taskId": &tid, "stepIndex": 1})),
                        &[200],
                    )?;
                    ensure!(
                        progress["taskId"].as_str() == Some(tid.as_str()),
                        "Unexpected progress task id"
                    );
                    ensure!(
                        progress["stepIndex"] == 2,
                        "Expected completed step index 2, got {}",
                        progress["stepIndex"]
                    );
                    ensure!(
                        progress["status"].as_str() == Some("completed"),
                        "Expected completed status, got {}",
                        progress["status"]
                    );
                    let task = get_task(api, &tid)?;
                    ensure!(
                        task["status"].as_str() == Some("completed") && task["stepIndex"] == 2,
                        "Task record was not completed"
                    );
                    Ok(())
                },
            );
            suite.run(
                "Write: POST /api/execution/complete-step rejects replay",
                "execution",
                |api| {
                    api.call(
                        "POST /api/execution/complete-step",
                        "POST",
                        "/api/execution/complete-step",
                        Payload::Json(json!({"taskId": &tid, "stepIndex": 1})),
                        &[409],
                    )?;
                    Ok(())
                },
            );
        }

        // Reassignment and responsible-side deletion of an open task.
        if let Some(tid) = create_task(
            suite,
            "Write: POST /api/tasks assigns reassignment task",
            &wid,
            &format!("Conformance reassign task {suffix}"),
        ) {
            suite.run(
                "Write: POST /api/tasks/reassign reassigns open task",
                "execution",
                |api| {
                    api.call(
                        "POST /api/tasks/reassign",
                        "POST",
                        "/api/tasks/reassign",
                        Payload::Json(json!({"taskIds": [&tid], "operatorName": &username})),
                        &[204],
                    )?;
                    let task = get_task(api, &tid)?;
                    ensure!(
                        task["operatorName"].as_str() == Some(username.as_str()),
                        "Operator was not updated: {}",
                        task["operatorName"]
                    );
                    Ok(())
                },
            );
            suite.run(
                "Write: POST /api/tasks/delete removes open task",
                "execution",
                |api| {
                    api.call(
                        "POST /api/tasks/delete",
                        "POST",
                        "/api/tasks/delete",
                        Payload::Json(json!({"taskIds": [&tid]})),
                        &[204],
                    )?;
                    api.call(
                        "GET /api/tasks/{id}",
                        "GET",
                        &format!("/api/tasks/{tid}"),
                        Payload::Empty,
                        &[404],
                    )?;
                    let tasks = api.call(
                        "GET /api/tasks",
                        "GET",
                        "/api/tasks",
                        Payload::Empty,
                        &[200],
                    )?;
                    ensure!(
                        !tasks.as_array().is_some_and(|list| {
                            list.iter()
                                .any(|task| task["id"].as_str() == Some(tid.as_str()))
                        }),
                        "Deleted task is still listed"
                    );
                    Ok(())
                },
            );
        }

        // Responsible-side cancellation leaves a cancelled task in history.
        if let Some(tid) = create_task(
            suite,
            "Write: POST /api/tasks assigns task for responsible cancel",
            &wid,
            &format!("Conformance cancel task {suffix}"),
        ) {
            suite.run(
                "Write: POST /api/tasks/cancel cancels open task",
                "execution",
                |api| {
                    api.call(
                        "POST /api/tasks/cancel",
                        "POST",
                        "/api/tasks/cancel",
                        Payload::Json(json!({"taskIds": [&tid]})),
                        &[204],
                    )?;
                    let task = get_task(api, &tid)?;
                    ensure!(
                        task["status"].as_str() == Some("cancelled"),
                        "Task was not cancelled: {}",
                        task["status"]
                    );
                    Ok(())
                },
            );
        }

        // Worker-side cancellation also leaves a cancelled task in history.
        if let Some(tid) = create_task(
            suite,
            "Write: POST /api/tasks assigns task for worker cancel",
            &wid,
            &format!("Conformance worker cancel task {suffix}"),
        ) {
            suite.run(
                "Write: POST /api/execution/cancel cancels own task",
                "execution",
                |api| {
                    api.call(
                        "POST /api/execution/cancel",
                        "POST",
                        "/api/execution/cancel",
                        Payload::Json(json!({"taskId": &tid, "stepIndex": 0})),
                        &[204],
                    )?;
                    let task = get_task(api, &tid)?;
                    ensure!(
                        task["status"].as_str() == Some("cancelled"),
                        "Task was not cancelled: {}",
                        task["status"]
                    );
                    Ok(())
                },
            );
        }
    }

    // Cleanup: always remove the temporary workflow, asset and user.
    if let Some(eid) = empty_workflow_id.clone() {
        if !empty_workflow_deleted {
            suite.run("Write: cleanup DELETE empty workflow", "workflow", |api| {
                api.call(
                    "DELETE /api/workflows/{id}",
                    "DELETE",
                    &format!("/api/workflows/{eid}"),
                    Payload::Empty,
                    &[204],
                )?;
                Ok(())
            });
        }
    }

    if let Some(wid) = workflow_id.clone() {
        let deleted = suite
            .run(
                "Write: DELETE /api/workflows/{id} removes workflow",
                "workflow",
                |api| {
                    api.call(
                        "DELETE /api/workflows/{id}",
                        "DELETE",
                        &format!("/api/workflows/{wid}"),
                        Payload::Empty,
                        &[204],
                    )?;
                    Ok(())
                },
            )
            .is_some();
        if deleted {
            suite.run(
                "Write: GET removed workflow returns 404",
                "workflow",
                |api| {
                    api.call(
                        "GET /api/workflows/{id}",
                        "GET",
                        &format!("/api/workflows/{wid}"),
                        Payload::Empty,
                        &[404],
                    )?;
                    Ok(())
                },
            );
            suite.run(
                "Write: GET removed workflow version returns 404",
                "workflow",
                |api| {
                    api.call(
                        "GET /api/workflows/{id}/versions/{version}",
                        "GET",
                        &format!("/api/workflows/{wid}/versions/1"),
                        Payload::Empty,
                        &[404],
                    )?;
                    Ok(())
                },
            );
            suite.run(
                "Write: GET /api/workflows omits removed workflow",
                "workflow",
                |api| {
                    let workflows = api.call(
                        "GET /api/workflows",
                        "GET",
                        "/api/workflows",
                        Payload::Empty,
                        &[200],
                    )?;
                    ensure!(
                        !workflows.as_array().is_some_and(|list| {
                            list.iter()
                                .any(|workflow| workflow["id"].as_str() == Some(wid.as_str()))
                        }),
                        "Removed workflow is still listed"
                    );
                    Ok(())
                },
            );
        }
    }

    if let Some(aid) = asset_id.clone() {
        let deleted = suite
            .run(
                "Write: DELETE /api/assets/{id} removes asset from register",
                "asset",
                |api| {
                    api.call(
                        "DELETE /api/assets/{id}",
                        "DELETE",
                        &format!("/api/assets/{aid}"),
                        Payload::Empty,
                        &[204],
                    )?;
                    let assets = api.call(
                        "GET /api/assets",
                        "GET",
                        "/api/assets",
                        Payload::Empty,
                        &[200],
                    )?;
                    ensure!(
                        !assets.as_array().is_some_and(|list| {
                            list.iter()
                                .any(|asset| asset["id"].as_str() == Some(aid.as_str()))
                        }),
                        "Removed asset is still listed"
                    );
                    Ok(())
                },
            )
            .is_some();
        if deleted {
            suite.run(
                "Write: GET removed asset remains addressable for pinned workflows",
                "asset",
                |api| {
                    let asset = api.call(
                        "GET /api/assets/{id}",
                        "GET",
                        &format!("/api/assets/{aid}"),
                        Payload::Empty,
                        &[200],
                    )?;
                    ensure!(
                        asset["id"].as_str() == Some(aid.as_str()),
                        "Unexpected retained asset id"
                    );
                    Ok(())
                },
            );
            suite.run(
                "Write: DELETE removed asset again returns 404",
                "asset",
                |api| {
                    api.call(
                        "DELETE /api/assets/{id}",
                        "DELETE",
                        &format!("/api/assets/{aid}"),
                        Payload::Empty,
                        &[404],
                    )?;
                    Ok(())
                },
            );
        }
    }

    if let Some(uid) = user_id.clone() {
        suite.run(
            "Write: DELETE /api/identity/users/{id} removes user",
            "identity",
            |api| {
                api.call(
                    "DELETE /api/identity/users/{id}",
                    "DELETE",
                    &format!("/api/identity/users/{uid}"),
                    Payload::Empty,
                    &[204],
                )?;
                let users = api.call(
                    "GET /api/identity/users",
                    "GET",
                    "/api/identity/users",
                    Payload::Empty,
                    &[200],
                )?;
                ensure!(
                    !users.as_array().is_some_and(|list| {
                        list.iter()
                            .any(|user| user["id"].as_str() == Some(uid.as_str()))
                    }),
                    "Removed user is still listed"
                );
                Ok(())
            },
        );
    }
}
