use crate::{
    http::{encode_query, multipart, Api, Payload},
    parse_config, Suite,
};
use anyhow::{bail, ensure, Context, Result};
use serde_json::{json, Value};

const MISSING_ID: &str = "00000000-0000-4000-8000-000000000001";
const PKCE_VERIFIER: &str = "fieldwork-conformance-pkce-verifier-0123456789abcdef";
const PKCE_CHALLENGE: &str = "J7MD7ouTCGsemNyCBtwCzcU90ZlOvGdqYrWzAlfW61A";
const REMOTES: [&str; 6] = ["studio", "player", "expert", "guide", "config", "call"];

pub fn run_read_only(suite: &mut Suite) {
    frontend(suite);
    oidc(suite);
    cors(suite);
    auth(suite);
    validation(suite);
    reads(suite);
}

fn header_list_contains(value: Option<&str>, needle: &str) -> bool {
    value.is_some_and(|header| {
        header
            .split(',')
            .any(|item| item.trim().eq_ignore_ascii_case(needle))
    })
}

fn frontend(suite: &mut Suite) {
    suite.run("Frontend: GET / serves the shell", "frontend", |api| {
        let resp = api.send("GET", &format!("{}/", api.site), None, &[], Payload::Empty)?;
        ensure!(resp.status == 200, "HTTP {}", resp.status);
        let content_type = resp
            .header("content-type")
            .unwrap_or("")
            .to_ascii_lowercase();
        ensure!(
            content_type.starts_with("text/html"),
            "Expected HTML, got {content_type:?}"
        );
        let body = resp.text();
        ensure!(body.contains("<title>Fieldwork"), "Missing Fieldwork title");
        ensure!(body.contains("id=\"root\""), "Missing app root");
        ensure!(body.contains("config.js"), "Missing config.js script");
        Ok(())
    });

    suite.run(
        "Frontend: GET /config.js pins origins and remotes",
        "frontend",
        |api| {
            let resp = api.send(
                "GET",
                &format!("{}/config.js", api.site),
                None,
                &[],
                Payload::Empty,
            )?;
            ensure!(resp.status == 200, "HTTP {}", resp.status);
            ensure!(
                resp.header("content-type")
                    .unwrap_or("")
                    .to_ascii_lowercase()
                    .contains("javascript"),
                "Expected JavaScript content type"
            );
            ensure!(
                resp.header("cache-control")
                    .unwrap_or("")
                    .to_ascii_lowercase()
                    .contains("no-store"),
                "Expected Cache-Control: no-store"
            );
            let config = parse_config(&resp.text())?;
            ensure!(
                config["apiBase"].as_str() == Some(api.base.as_str()),
                "apiBase mismatch: {}",
                config["apiBase"]
            );
            ensure!(
                config["hubBase"].as_str() == Some(api.base.as_str()),
                "hubBase mismatch: {}",
                config["hubBase"]
            );
            ensure!(
                config["keycloakUrl"].as_str() == Some(api.auth.as_str()),
                "keycloakUrl mismatch: {}",
                config["keycloakUrl"]
            );
            ensure!(config["keycloakRealm"] == "fieldwork", "Unexpected realm");
            ensure!(
                config["keycloakClientId"] == "fieldwork-web",
                "Unexpected client id"
            );
            let remotes = config["remotes"]
                .as_object()
                .context("Missing remotes map")?;
            ensure!(
                remotes.len() == REMOTES.len(),
                "Expected {} remotes, got {}",
                REMOTES.len(),
                remotes.len()
            );
            for name in REMOTES {
                let expected = format!("/remotes/{name}/remote.js");
                ensure!(
                    remotes.get(name).and_then(Value::as_str) == Some(expected.as_str()),
                    "Remote {name} is not mapped to {expected}"
                );
            }
            ensure!(
                config["iceServers"]
                    .as_array()
                    .is_some_and(|servers| !servers.is_empty()),
                "Missing ICE server configuration"
            );
            Ok(())
        },
    );

    for name in REMOTES {
        suite.run(
            &format!("Frontend: GET remote {name} exposes mount"),
            "frontend",
            |api| {
                let resp = api.send(
                    "GET",
                    &format!("{}/remotes/{name}/remote.js", api.site),
                    None,
                    &[],
                    Payload::Empty,
                )?;
                ensure!(resp.status == 200, "HTTP {}", resp.status);
                ensure!(
                    resp.header("content-type")
                        .unwrap_or("")
                        .to_ascii_lowercase()
                        .contains("javascript"),
                    "Expected JavaScript content type"
                );
                ensure!(
                    resp.header("access-control-allow-origin") == Some("*"),
                    "Remote {name} is missing Access-Control-Allow-Origin: *"
                );
                let body = resp.text();
                ensure!(
                    body.contains("mount"),
                    "Remote {name} does not expose mount"
                );
                Ok(())
            },
        );
    }

    suite.run(
        "Frontend: SPA fallback serves deep links",
        "frontend",
        |api| {
            let resp = api.send(
                "GET",
                &format!("{}/inspection/conformance/deep-link", api.site),
                None,
                &[],
                Payload::Empty,
            )?;
            ensure!(resp.status == 200, "HTTP {}", resp.status);
            let content_type = resp
                .header("content-type")
                .unwrap_or("")
                .to_ascii_lowercase();
            ensure!(
                content_type.starts_with("text/html"),
                "Expected HTML fallback, got {content_type:?}"
            );
            let body = resp.text();
            ensure!(
                body.contains("<title>Fieldwork") && body.contains("id=\"root\""),
                "Fallback did not return the SPA shell"
            );
            Ok(())
        },
    );

    suite.run(
        "Frontend: GET /mark.svg serves the logo",
        "frontend",
        |api| {
            let resp = api.send(
                "GET",
                &format!("{}/mark.svg", api.site),
                None,
                &[],
                Payload::Empty,
            )?;
            ensure!(resp.status == 200, "HTTP {}", resp.status);
            ensure!(
                resp.header("content-type")
                    .unwrap_or("")
                    .to_ascii_lowercase()
                    .contains("image/svg+xml"),
                "Expected SVG content type"
            );
            let body = resp.text();
            ensure!(
                body.starts_with("<svg") && body.contains("</svg>"),
                "Invalid SVG"
            );
            Ok(())
        },
    );
}

fn oidc(suite: &mut Suite) {
    suite.run("OIDC: discovery document", "keycloak", |api| {
        let issuer = format!("{}/realms/fieldwork", api.auth);
        let url = format!("{issuer}/.well-known/openid-configuration");
        let resp = api.send("GET", &url, None, &[], Payload::Empty)?;
        ensure!(resp.status == 200, "HTTP {}", resp.status);
        let doc = resp.json()?;
        ensure!(
            doc["issuer"].as_str() == Some(issuer.as_str()),
            "Unexpected issuer {}",
            doc["issuer"]
        );
        for field in ["authorization_endpoint", "token_endpoint", "jwks_uri"] {
            let endpoint = doc[field]
                .as_str()
                .with_context(|| format!("Missing discovery field {field}"))?;
            ensure!(
                endpoint.starts_with(&format!("{issuer}/")),
                "{field} is not on the pinned auth origin: {endpoint}"
            );
            ensure!(
                !endpoint.contains("localhost") && !endpoint.contains("127.0.0.1"),
                "{field} leaks an internal address: {endpoint}"
            );
        }
        let pkce = doc["code_challenge_methods_supported"]
            .as_array()
            .context("Discovery does not advertise PKCE")?;
        ensure!(
            pkce.iter().any(|method| method == "S256"),
            "Discovery does not advertise S256 PKCE"
        );
        Ok(())
    });

    suite.run("OIDC: JWKS publishes signing keys", "keycloak", |api| {
        let url = format!(
            "{}/realms/fieldwork/protocol/openid-connect/certs",
            api.auth
        );
        let resp = api.send("GET", &url, None, &[], Payload::Empty)?;
        ensure!(resp.status == 200, "HTTP {}", resp.status);
        let data = resp.json()?;
        let keys = data["keys"].as_array().context("Missing JWKS keys")?;
        ensure!(!keys.is_empty(), "JWKS returned no keys");
        let mut has_rsa = false;
        for key in keys {
            ensure!(
                key["kid"].as_str().is_some_and(|value| !value.is_empty()),
                "JWKS key missing kid"
            );
            let kty = key["kty"].as_str().context("JWKS key missing kty")?;
            ensure!(!kty.is_empty(), "JWKS key has empty kty");
            has_rsa |= kty == "RSA";
        }
        ensure!(has_rsa, "JWKS has no RSA signing key");
        Ok(())
    });

    suite.run(
        "OIDC: authorization endpoint renders PKCE login",
        "keycloak",
        |api| {
            let query = format!(
                "client_id=fieldwork-web&response_type=code&scope=openid&redirect_uri={}\
                 &state=conformance-state&nonce=conformance-nonce\
                 &code_challenge={PKCE_CHALLENGE}&code_challenge_method=S256",
                encode_query(&api.site)
            );
            let url = format!(
                "{}/realms/fieldwork/protocol/openid-connect/auth?{query}",
                api.auth
            );
            let resp = api.send("GET", &url, None, &[], Payload::Empty)?;
            ensure!(resp.status == 200, "HTTP {}", resp.status);
            ensure!(
                resp.header("content-type")
                    .unwrap_or("")
                    .to_ascii_lowercase()
                    .starts_with("text/html"),
                "Expected HTML login page"
            );
            let body = resp.text();
            ensure!(
                body.contains("kc-form-login") && body.contains("name=\"username\""),
                "Missing Keycloak login form"
            );
            ensure!(
                body.contains("Fieldwork"),
                "Missing Fieldwork realm branding"
            );
            Ok(())
        },
    );

    suite.run(
        "OIDC: token endpoint rejects invalid authorization code",
        "keycloak",
        |api| {
            let url = format!(
                "{}/realms/fieldwork/protocol/openid-connect/token",
                api.auth
            );
            let resp = api.send(
                "POST",
                &url,
                None,
                &[],
                Payload::Form(vec![
                    ("client_id", "fieldwork-web".into()),
                    ("grant_type", "authorization_code".into()),
                    ("code", "fieldwork-conformance-invalid-code".into()),
                    ("redirect_uri", api.site.clone()),
                    ("code_verifier", PKCE_VERIFIER.into()),
                ]),
            )?;
            ensure!(resp.status == 400, "HTTP {}", resp.status);
            let body = resp.json()?;
            ensure!(
                body["error"] == "invalid_grant",
                "Unexpected OAuth error {}",
                body["error"]
            );
            ensure!(
                body["error_description"]
                    .as_str()
                    .is_some_and(|value| !value.is_empty()),
                "Missing error_description"
            );
            Ok(())
        },
    );

    suite.run("OIDC: access token claims and roles", "keycloak", |api| {
        let claims = decode_jwt_payload(&api.token)?;
        let issuer = format!("{}/realms/fieldwork", api.auth);
        ensure!(
            claims["iss"].as_str() == Some(issuer.as_str()),
            "Unexpected token issuer {}",
            claims["iss"]
        );
        ensure!(
            claims["azp"] == "fieldwork-web" && claims["aud"] == "fieldwork-web",
            "Unexpected token audience/azp: {} / {}",
            claims["aud"],
            claims["azp"]
        );
        ensure!(
            claims["preferred_username"].as_str() == Some(api.username.as_str()),
            "Unexpected preferred_username {}",
            claims["preferred_username"]
        );
        ensure!(
            claims["sub"]
                .as_str()
                .is_some_and(|value| !value.is_empty()),
            "Missing sub claim"
        );
        let roles = claims["realm_access"]["roles"]
            .as_array()
            .context("Token has no realm roles")?;
        for role in ["admin", "responsible", "worker", "creator", "support"] {
            ensure!(
                roles.iter().any(|value| value == role),
                "Token lacks the {role} role; use an account with all five roles"
            );
        }
        Ok(())
    });

    suite.run("OIDC: token endpoint CORS preflight", "keycloak", |api| {
        let url = format!(
            "{}/realms/fieldwork/protocol/openid-connect/token",
            api.auth
        );
        let resp = api.send(
            "OPTIONS",
            &url,
            None,
            &[
                ("Origin", api.site.as_str()),
                ("Access-Control-Request-Method", "POST"),
                ("Access-Control-Request-Headers", "content-type"),
            ],
            Payload::Empty,
        )?;
        ensure!(
            resp.status == 200 || resp.status == 204,
            "HTTP {}",
            resp.status
        );
        ensure!(
            resp.header("access-control-allow-origin") == Some(api.site.as_str()),
            "Unexpected ACAO {:?}",
            resp.header("access-control-allow-origin")
        );
        ensure!(
            header_list_contains(resp.header("access-control-allow-methods"), "POST"),
            "POST is not allowed"
        );
        ensure!(
            header_list_contains(resp.header("access-control-allow-headers"), "content-type"),
            "content-type header is not allowed"
        );
        Ok(())
    });
}

fn cors(suite: &mut Suite) {
    let services = [
        ("workflows", "GET", "/api/workflows"),
        ("tasks/execution", "POST", "/api/execution/validate-qr"),
        ("assets", "POST", "/api/assets"),
        (
            "identity",
            "PUT",
            "/api/identity/users/00000000-0000-4000-8000-000000000001",
        ),
        (
            "collaboration",
            "GET",
            "/api/collaboration/sessions?executionId=00000000-0000-4000-8000-000000000001",
        ),
        ("reporting", "GET", "/api/reporting/dashboard"),
    ];
    for (name, method, path) in services {
        suite.run(
            &format!("CORS: preflight {method} {path} allows the site"),
            name,
            |api| {
                let resp = api.send(
                    "OPTIONS",
                    &api.api_url(path),
                    None,
                    &[
                        ("Origin", api.site.as_str()),
                        ("Access-Control-Request-Method", method),
                        (
                            "Access-Control-Request-Headers",
                            "authorization,content-type",
                        ),
                    ],
                    Payload::Empty,
                )?;
                ensure!(resp.status == 204, "HTTP {}", resp.status);
                ensure!(resp.bytes.is_empty(), "Expected empty preflight body");
                ensure!(
                    resp.header("access-control-allow-origin") == Some(api.site.as_str()),
                    "Unexpected ACAO {:?}",
                    resp.header("access-control-allow-origin")
                );
                ensure!(
                    header_list_contains(resp.header("access-control-allow-methods"), method),
                    "{method} is not allowed"
                );
                let allow_headers = resp.header("access-control-allow-headers");
                ensure!(
                    header_list_contains(allow_headers, "authorization")
                        && header_list_contains(allow_headers, "content-type"),
                    "authorization/content-type headers are not allowed: {allow_headers:?}"
                );
                ensure!(
                    !resp
                        .header("access-control-allow-credentials")
                        .is_some_and(|value| value.eq_ignore_ascii_case("true")),
                    "CORS policy must not allow credentials"
                );
                Ok(())
            },
        );
    }

    suite.run(
        "CORS: disallowed origin is not echoed by the API",
        "cors",
        |api| {
            let resp = api.send(
                "OPTIONS",
                &api.api_url("/api/workflows"),
                None,
                &[
                    ("Origin", "https://evil.example"),
                    ("Access-Control-Request-Method", "GET"),
                    ("Access-Control-Request-Headers", "authorization"),
                ],
                Payload::Empty,
            )?;
            ensure!(resp.status == 204, "HTTP {}", resp.status);
            ensure!(
                resp.header("access-control-allow-origin").is_none(),
                "Disallowed origin received ACAO {:?}",
                resp.header("access-control-allow-origin")
            );
            let resp = api.send(
                "GET",
                &api.api_url("/api/workflows"),
                Some(&api.token),
                &[("Origin", "https://evil.example")],
                Payload::Empty,
            )?;
            ensure!(resp.status == 200, "HTTP {}", resp.status);
            ensure!(
                resp.header("access-control-allow-origin").is_none(),
                "Disallowed origin received ACAO on GET"
            );
            Ok(())
        },
    );

    suite.run(
        "CORS: authenticated GET echoes the site origin",
        "cors",
        |api| {
            let resp = api.send(
                "GET",
                &api.api_url("/api/workflows"),
                Some(&api.token),
                &[("Origin", api.site.as_str())],
                Payload::Empty,
            )?;
            ensure!(resp.status == 200, "HTTP {}", resp.status);
            ensure!(
                resp.header("access-control-allow-origin") == Some(api.site.as_str()),
                "Unexpected ACAO {:?}",
                resp.header("access-control-allow-origin")
            );
            ensure!(
                !resp
                    .header("access-control-allow-credentials")
                    .is_some_and(|value| value.eq_ignore_ascii_case("true")),
                "CORS policy must not allow credentials"
            );
            Ok(())
        },
    );
}

enum ProbeBody {
    Empty,
    Json,
    Multipart,
}

fn auth_probe(method: &str, template: &str) -> (String, ProbeBody) {
    let mut route = template
        .replace("{id}", MISSING_ID)
        .replace("{version}", "1")
        .replace("{file}", "conformance-missing.png");
    if template == "/api/collaboration/sessions" {
        route.push_str(&format!("?executionId={MISSING_ID}"));
    }
    if method == "GET" || method == "DELETE" || template == "/api/workflows/{id}/publish" {
        return (route, ProbeBody::Empty);
    }
    if template == "/api/assets" || template == "/api/assets/attachments" {
        return (route, ProbeBody::Multipart);
    }
    (route, ProbeBody::Json)
}

fn unauthorized_probe(
    api: &Api,
    contract_key: &str,
    method: &str,
    template: &str,
    token: Option<&str>,
) -> Result<()> {
    let (route, body) = auth_probe(method, template);
    let url = api.api_url(&route);
    let resp = match body {
        ProbeBody::Empty => api.send(method, &url, token, &[], Payload::Empty)?,
        ProbeBody::Json => api.send(
            method,
            &url,
            token,
            &[("Content-Type", "application/json")],
            Payload::Json(json!({})),
        )?,
        ProbeBody::Multipart => {
            let (content_type, bytes) = multipart(&[("name", "conformance probe")], &[]);
            api.send(
                method,
                &url,
                token,
                &[("Content-Type", content_type.as_str())],
                Payload::Raw(bytes),
            )?
        }
    };
    api.expect(contract_key, resp, &[401])?;
    Ok(())
}

fn auth(suite: &mut Suite) {
    let ops: Vec<(String, String, String, String)> = suite
        .api
        .contracts
        .ops
        .iter()
        .filter(|(_, op)| !(op.method == "GET" && op.path == "/api/assets/media/{file}"))
        .map(|(key, op)| {
            (
                key.clone(),
                op.service.clone(),
                op.method.clone(),
                op.path.clone(),
            )
        })
        .collect();
    for (contract_key, service, method, template) in ops {
        suite.run(
            &format!("Auth: missing token rejected for {method} {template}"),
            &service,
            |api| unauthorized_probe(api, &contract_key, &method, &template, None),
        );
        suite.run(
            &format!("Auth: bogus bearer rejected for {method} {template}"),
            &service,
            |api| {
                unauthorized_probe(
                    api,
                    &contract_key,
                    &method,
                    &template,
                    Some("conformance-invalid-token"),
                )
            },
        );
    }

    suite.run(
        "Auth: media endpoint is anonymous for known file",
        "asset",
        |api| {
            let resp = api.send(
                "GET",
                &api.api_url("/api/assets/media/pallet-jack-qr.png"),
                None,
                &[],
                Payload::Empty,
            )?;
            api.check_documented("GET /api/assets/media/{file}", &resp, &[200])?;
            ensure!(
                resp.header("content-type")
                    .is_some_and(|value| value.to_ascii_lowercase().starts_with("image/png")),
                "Expected PNG content type"
            );
            ensure!(
                resp.bytes.starts_with(b"\x89PNG\r\n\x1a\n"),
                "Invalid PNG signature"
            );
            Ok(())
        },
    );

    suite.run(
        "Auth: media endpoint returns 404 for unknown file",
        "asset",
        |api| {
            api.call_as(
                "GET /api/assets/media/{file}",
                "GET",
                &format!("/api/assets/media/{MISSING_ID}.png"),
                None,
                &[],
                Payload::Empty,
                &[404],
            )?;
            Ok(())
        },
    );

    for hub in ["calls", "guide", "users"] {
        suite.run(
            &format!("Auth: hub {hub} negotiate requires token and returns transports"),
            "gateway",
            |api| {
                let url = format!("{}/hubs/{hub}/negotiate?negotiateVersion=1", api.base);
                let resp = api.send("POST", &url, None, &[], Payload::Empty)?;
                ensure!(
                    resp.status == 401,
                    "Unauthenticated negotiate returned HTTP {}",
                    resp.status
                );
                let resp = api.send("POST", &url, Some(&api.token), &[], Payload::Empty)?;
                ensure!(
                    resp.status == 200,
                    "Authenticated negotiate returned HTTP {}",
                    resp.status
                );
                let data = resp.json()?;
                ensure!(
                    data["connectionToken"]
                        .as_str()
                        .is_some_and(|value| !value.is_empty()),
                    "Missing connectionToken"
                );
                ensure!(
                    data["availableTransports"]
                        .as_array()
                        .is_some_and(|items| !items.is_empty()),
                    "Missing availableTransports"
                );
                let query_url = format!("{url}&access_token={}", encode_query(&api.token));
                let resp = api.send("POST", &query_url, None, &[], Payload::Empty)?;
                ensure!(
                    resp.status == 200,
                    "Query-token negotiate returned HTTP {}",
                    resp.status
                );
                let data = resp.json()?;
                ensure!(
                    data["connectionToken"]
                        .as_str()
                        .is_some_and(|value| !value.is_empty()),
                    "Missing connectionToken for query token"
                );
                Ok(())
            },
        );
    }

    suite.run("Auth: tampered bearer token rejected", "auth", |api| {
        let dot = api.token.rfind('.').context("Malformed access token")?;
        let mut chars: Vec<char> = api.token.chars().collect();
        let index = dot + 1;
        ensure!(index < chars.len(), "Malformed access token signature");
        chars[index] = if chars[index] == 'A' { 'B' } else { 'A' };
        let tampered: String = chars.into_iter().collect();
        let resp = api.send(
            "GET",
            &api.api_url("/api/workflows"),
            Some(&tampered),
            &[],
            Payload::Empty,
        )?;
        api.expect("GET /api/workflows", resp, &[401])?;
        Ok(())
    });
}

fn json_call(
    api: &Api,
    key: &str,
    method: &str,
    path: &str,
    body: Value,
    expected: &[u16],
) -> Result<()> {
    api.call(key, method, path, Payload::Json(body), expected)?;
    Ok(())
}

fn empty_call(api: &Api, key: &str, method: &str, path: &str, expected: &[u16]) -> Result<()> {
    api.call(key, method, path, Payload::Empty, expected)?;
    Ok(())
}

fn raw_json_call(
    api: &Api,
    key: &str,
    method: &str,
    path: &str,
    raw: &[u8],
    expected: &[u16],
) -> Result<()> {
    let resp = api.send(
        method,
        &api.api_url(path),
        Some(&api.token),
        &[("Content-Type", "application/json")],
        Payload::Raw(raw.to_vec()),
    )?;
    api.expect(key, resp, expected)?;
    Ok(())
}

fn multipart_call(
    api: &Api,
    key: &str,
    path: &str,
    fields: &[(&str, &str)],
    files: &[(&str, &str, &str, &[u8])],
    expected: &[u16],
) -> Result<()> {
    let (content_type, body) = multipart(fields, files);
    let resp = api.send(
        "POST",
        &api.api_url(path),
        Some(&api.token),
        &[("Content-Type", content_type.as_str())],
        Payload::Raw(body),
    )?;
    api.expect(key, resp, expected)?;
    Ok(())
}

fn validation(suite: &mut Suite) {
    // Workflow validation and not-found error contracts.
    suite.run(
        "Validation: POST /api/workflows rejects empty draft",
        "workflow",
        |api| {
            json_call(
                api,
                "POST /api/workflows",
                "POST",
                "/api/workflows",
                json!({}),
                &[400],
            )
        },
    );
    suite.run(
        "Validation: POST /api/workflows rejects blank title",
        "workflow",
        |api| {
            json_call(
                api,
                "POST /api/workflows",
                "POST",
                "/api/workflows",
                json!({"title": "   ", "steps": []}),
                &[400],
            )
        },
    );
    suite.run(
        "Validation: POST /api/workflows rejects malformed JSON",
        "workflow",
        |api| {
            raw_json_call(
                api,
                "POST /api/workflows",
                "POST",
                "/api/workflows",
                b"{",
                &[400],
            )
        },
    );
    suite.run(
        "Validation: PUT /api/workflows/{id} rejects invalid draft",
        "workflow",
        |api| {
            json_call(
                api,
                "PUT /api/workflows/{id}",
                "PUT",
                &format!("/api/workflows/{MISSING_ID}"),
                json!({}),
                &[400],
            )
        },
    );
    suite.run(
        "Validation: PUT /api/workflows/{id} returns 404 for unknown workflow",
        "workflow",
        |api| {
            json_call(
                api,
                "PUT /api/workflows/{id}",
                "PUT",
                &format!("/api/workflows/{MISSING_ID}"),
                json!({"title": "Conformance probe", "steps": []}),
                &[404],
            )
        },
    );
    suite.run(
        "Validation: POST /api/workflows/{id}/publish returns 404 for unknown workflow",
        "workflow",
        |api| {
            empty_call(
                api,
                "POST /api/workflows/{id}/publish",
                "POST",
                &format!("/api/workflows/{MISSING_ID}/publish"),
                &[404],
            )
        },
    );
    suite.run(
        "Validation: DELETE /api/workflows/{id} returns 404 for unknown workflow",
        "workflow",
        |api| {
            empty_call(
                api,
                "DELETE /api/workflows/{id}",
                "DELETE",
                &format!("/api/workflows/{MISSING_ID}"),
                &[404],
            )
        },
    );
    suite.run(
        "Validation: GET /api/workflows/{id} returns 404 for unknown workflow",
        "workflow",
        |api| {
            empty_call(
                api,
                "GET /api/workflows/{id}",
                "GET",
                &format!("/api/workflows/{MISSING_ID}"),
                &[404],
            )
        },
    );
    suite.run(
        "Validation: GET /api/workflows/{id}/versions/{version} returns 404 for unknown workflow",
        "workflow",
        |api| {
            empty_call(
                api,
                "GET /api/workflows/{id}/versions/{version}",
                "GET",
                &format!("/api/workflows/{MISSING_ID}/versions/1"),
                &[404],
            )
        },
    );

    // Task assignment and lifecycle validation.
    suite.run(
        "Validation: POST /api/tasks rejects empty assignment",
        "execution",
        |api| {
            json_call(
                api,
                "POST /api/tasks",
                "POST",
                "/api/tasks",
                json!({}),
                &[400],
            )
        },
    );
    suite.run(
        "Validation: POST /api/tasks rejects malformed JSON",
        "execution",
        |api| raw_json_call(api, "POST /api/tasks", "POST", "/api/tasks", b"{", &[400]),
    );
    suite.run(
        "Validation: POST /api/tasks returns 404 for unknown published workflow",
        "execution",
        |api| {
            json_call(
                api,
                "POST /api/tasks",
                "POST",
                "/api/tasks",
                json!({
                    "workflowId": MISSING_ID,
                    "version": 1,
                    "operatorName": "conformance-operator",
                    "title": "Conformance probe"
                }),
                &[404],
            )
        },
    );
    for action in ["delete", "cancel"] {
        suite.run(
            &format!("Validation: POST /api/tasks/{action} rejects empty selection"),
            "execution",
            |api| {
                json_call(
                    api,
                    &format!("POST /api/tasks/{action}"),
                    "POST",
                    &format!("/api/tasks/{action}"),
                    json!({"taskIds": []}),
                    &[400],
                )
            },
        );
        suite.run(
            &format!("Validation: POST /api/tasks/{action} returns 409 for unknown task"),
            "execution",
            |api| {
                json_call(
                    api,
                    &format!("POST /api/tasks/{action}"),
                    "POST",
                    &format!("/api/tasks/{action}"),
                    json!({"taskIds": [MISSING_ID]}),
                    &[409],
                )
            },
        );
    }
    suite.run(
        "Validation: POST /api/tasks/reassign rejects unknown operator",
        "execution",
        |api| {
            json_call(
                api,
                "POST /api/tasks/reassign",
                "POST",
                "/api/tasks/reassign",
                json!({"operatorName": "no-such-operator-conformance", "taskIds": [MISSING_ID]}),
                &[400],
            )
        },
    );
    suite.run(
        "Validation: POST /api/tasks/reassign rejects empty selection",
        "execution",
        |api| {
            json_call(
                api,
                "POST /api/tasks/reassign",
                "POST",
                "/api/tasks/reassign",
                json!({"operatorName": api.username.as_str(), "taskIds": []}),
                &[400],
            )
        },
    );
    suite.run(
        "Validation: POST /api/tasks/reassign returns 409 for unknown task",
        "execution",
        |api| {
            json_call(
                api,
                "POST /api/tasks/reassign",
                "POST",
                "/api/tasks/reassign",
                json!({"operatorName": api.username.as_str(), "taskIds": [MISSING_ID]}),
                &[409],
            )
        },
    );

    // Worker task controls.
    for action in ["pause", "resume", "cancel", "previous"] {
        suite.run(
            &format!("Validation: POST /api/execution/{action} returns 404 for unknown task"),
            "execution",
            |api| {
                json_call(
                    api,
                    &format!("POST /api/execution/{action}"),
                    "POST",
                    &format!("/api/execution/{action}"),
                    json!({"taskId": MISSING_ID, "stepIndex": 0}),
                    &[404],
                )
            },
        );
    }
    suite.run(
        "Validation: POST /api/execution/validate-qr rejects empty code",
        "execution",
        |api| {
            json_call(
                api,
                "POST /api/execution/validate-qr",
                "POST",
                "/api/execution/validate-qr",
                json!({"taskId": MISSING_ID, "stepIndex": 0, "code": ""}),
                &[400],
            )
        },
    );
    suite.run(
        "Validation: POST /api/execution/validate-qr rejects malformed JSON",
        "execution",
        |api| {
            raw_json_call(
                api,
                "POST /api/execution/validate-qr",
                "POST",
                "/api/execution/validate-qr",
                b"{",
                &[400],
            )
        },
    );
    suite.run(
        "Validation: POST /api/execution/validate-qr returns 404 for unknown task",
        "execution",
        |api| {
            json_call(
                api,
                "POST /api/execution/validate-qr",
                "POST",
                "/api/execution/validate-qr",
                json!({"taskId": MISSING_ID, "stepIndex": 0, "code": "WH:CONFORMANCE-UNKNOWN"}),
                &[404],
            )
        },
    );
    suite.run(
        "Validation: POST /api/execution/complete-step rejects empty task id",
        "execution",
        |api| {
            json_call(
                api,
                "POST /api/execution/complete-step",
                "POST",
                "/api/execution/complete-step",
                json!({"taskId": "00000000-0000-0000-0000-000000000000", "stepIndex": 0}),
                &[400],
            )
        },
    );
    suite.run(
        "Validation: POST /api/execution/complete-step returns 404 for unknown task",
        "execution",
        |api| {
            json_call(
                api,
                "POST /api/execution/complete-step",
                "POST",
                "/api/execution/complete-step",
                json!({"taskId": MISSING_ID, "stepIndex": 0}),
                &[404],
            )
        },
    );

    // Asset upload validation and not-found contracts.
    suite.run(
        "Validation: POST /api/assets rejects multipart without files",
        "asset",
        |api| {
            multipart_call(
                api,
                "POST /api/assets",
                "/api/assets",
                &[("name", "Conformance probe")],
                &[],
                &[400],
            )
        },
    );
    suite.run(
        "Validation: POST /api/assets rejects unsupported image type",
        "asset",
        |api| {
            multipart_call(
                api,
                "POST /api/assets",
                "/api/assets",
                &[("name", "Conformance probe")],
                &[("image", "probe.exe", "application/octet-stream", b"MZ")],
                &[400],
            )
        },
    );
    suite.run(
        "Validation: POST /api/assets/attachments rejects multipart without file",
        "asset",
        |api| {
            multipart_call(
                api,
                "POST /api/assets/attachments",
                "/api/assets/attachments",
                &[("name", "Conformance probe")],
                &[],
                &[400],
            )
        },
    );
    suite.run(
        "Validation: POST /api/assets/attachments rejects unsupported attachment type",
        "asset",
        |api| {
            multipart_call(
                api,
                "POST /api/assets/attachments",
                "/api/assets/attachments",
                &[],
                &[("file", "probe.exe", "application/octet-stream", b"MZ")],
                &[400],
            )
        },
    );
    suite.run(
        "Validation: DELETE /api/assets/{id} returns 404 for unknown asset",
        "asset",
        |api| {
            empty_call(
                api,
                "DELETE /api/assets/{id}",
                "DELETE",
                &format!("/api/assets/{MISSING_ID}"),
                &[404],
            )
        },
    );
    suite.run(
        "Validation: GET /api/assets/{id} returns 404 for unknown asset",
        "asset",
        |api| {
            empty_call(
                api,
                "GET /api/assets/{id}",
                "GET",
                &format!("/api/assets/{MISSING_ID}"),
                &[404],
            )
        },
    );
    suite.run(
        "Validation: GET /api/assets/resolve rejects missing code",
        "asset",
        |api| {
            empty_call(
                api,
                "GET /api/assets/resolve",
                "GET",
                "/api/assets/resolve",
                &[400],
            )
        },
    );
    suite.run(
        "Validation: GET /api/assets/resolve returns 404 for unknown code",
        "asset",
        |api| {
            empty_call(
                api,
                "GET /api/assets/resolve",
                "GET",
                &format!(
                    "/api/assets/resolve?code={}",
                    encode_query("WH:CONFORMANCE-UNKNOWN")
                ),
                &[404],
            )
        },
    );

    // Identity validation and not-found contracts.
    suite.run(
        "Validation: POST /api/identity/users rejects empty user",
        "identity",
        |api| {
            json_call(
                api,
                "POST /api/identity/users",
                "POST",
                "/api/identity/users",
                json!({}),
                &[400],
            )
        },
    );
    suite.run(
        "Validation: POST /api/identity/users rejects malformed JSON",
        "identity",
        |api| {
            raw_json_call(
                api,
                "POST /api/identity/users",
                "POST",
                "/api/identity/users",
                b"{",
                &[400],
            )
        },
    );
    suite.run(
        "Validation: POST /api/identity/users rejects unsupported role",
        "identity",
        |api| {
            json_call(
                api,
                "POST /api/identity/users",
                "POST",
                "/api/identity/users",
                json!({
                    "username": "conformance.invalid.role",
                    "firstName": "Conformance",
                    "lastName": "Probe",
                    "email": "conformance@example.test",
                    "enabled": true,
                    "password": "conformance-pass",
                    "roles": ["root"]
                }),
                &[400],
            )
        },
    );
    suite.run(
        "Validation: PUT /api/identity/users/{id} rejects invalid update",
        "identity",
        |api| {
            json_call(
                api,
                "PUT /api/identity/users/{id}",
                "PUT",
                &format!("/api/identity/users/{MISSING_ID}"),
                json!({}),
                &[400],
            )
        },
    );
    suite.run(
        "Validation: PUT /api/identity/users/{id} returns 404 for unknown user",
        "identity",
        |api| {
            json_call(
                api,
                "PUT /api/identity/users/{id}",
                "PUT",
                &format!("/api/identity/users/{MISSING_ID}"),
                json!({
                    "firstName": "Conformance",
                    "lastName": "Probe",
                    "email": "conformance@example.test",
                    "enabled": true,
                    "roles": ["worker"]
                }),
                &[404],
            )
        },
    );
    suite.run(
        "Validation: PUT /api/identity/users/{id}/password rejects short password",
        "identity",
        |api| {
            json_call(
                api,
                "PUT /api/identity/users/{id}/password",
                "PUT",
                &format!("/api/identity/users/{MISSING_ID}/password"),
                json!({"password": "short"}),
                &[400],
            )
        },
    );
    suite.run(
        "Validation: PUT /api/identity/users/{id}/password returns 404 for unknown user",
        "identity",
        |api| {
            json_call(
                api,
                "PUT /api/identity/users/{id}/password",
                "PUT",
                &format!("/api/identity/users/{MISSING_ID}/password"),
                json!({"password": "conformance-pass-123"}),
                &[404],
            )
        },
    );
    suite.run(
        "Validation: DELETE /api/identity/users/{id} returns 404 for unknown user",
        "identity",
        |api| {
            empty_call(
                api,
                "DELETE /api/identity/users/{id}",
                "DELETE",
                &format!("/api/identity/users/{MISSING_ID}"),
                &[404],
            )
        },
    );

    // Collaboration query validation.
    suite.run(
        "Validation: GET /api/collaboration/sessions rejects missing executionId",
        "collaboration",
        |api| {
            empty_call(
                api,
                "GET /api/collaboration/sessions",
                "GET",
                "/api/collaboration/sessions",
                &[400],
            )
        },
    );
    suite.run(
        "Validation: GET /api/collaboration/sessions rejects invalid executionId",
        "collaboration",
        |api| {
            empty_call(
                api,
                "GET /api/collaboration/sessions",
                "GET",
                "/api/collaboration/sessions?executionId=not-a-uuid",
                &[400],
            )
        },
    );
    suite.run(
        "Validation: GET /api/collaboration/sessions returns empty history for unknown task",
        "collaboration",
        |api| {
            let data = api.call(
                "GET /api/collaboration/sessions",
                "GET",
                &format!("/api/collaboration/sessions?executionId={MISSING_ID}"),
                Payload::Empty,
                &[200],
            )?;
            ensure!(
                data.as_array().is_some_and(|items| items.is_empty()),
                "Expected empty session list"
            );
            Ok(())
        },
    );
}

fn reads(suite: &mut Suite) {
    for path in [
        "/health",
        "/api/identity/directory",
        "/api/identity/users",
        "/api/collaboration/directory",
        "/api/collaboration/presence",
        "/api/reporting/dashboard",
    ] {
        suite.get(path, &[]);
    }
    let tasks = suite.get("/api/tasks", &[]);
    if let Some(id) = tasks[0]["id"].as_str() {
        suite.get("/api/tasks/{id}", &[("id", id)]);
        suite.get("/api/collaboration/sessions", &[("executionId", id)]);
    }
    let workflows = suite.get("/api/workflows", &[]);
    if let Some(id) = workflows[0]["id"].as_str() {
        suite.get("/api/workflows/{id}", &[("id", id)]);
    }
    if let Some(workflow) = workflows
        .as_array()
        .into_iter()
        .flatten()
        .find(|workflow| workflow["version"].as_u64().unwrap_or(0) > 0)
    {
        if let Some(id) = workflow["id"].as_str() {
            let version = workflow["version"].to_string();
            suite.get(
                "/api/workflows/{id}/versions/{version}",
                &[("id", id), ("version", &version)],
            );
        }
    }
    let assets = suite.get("/api/assets", &[]);
    if let Some(id) = assets[0]["id"].as_str() {
        suite.get("/api/assets/{id}", &[("id", id)]);
    }
    if let Some(code) = assets
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|asset| asset["code"].as_str())
        .find(|code| !code.is_empty())
    {
        suite.get("/api/assets/resolve", &[("code", code)]);
    }
    suite.get(
        "/api/assets/media/{file}",
        &[("file", "pallet-jack-qr.png")],
    );
}

fn base64_url_decode(input: &str) -> Result<Vec<u8>> {
    let mut out = Vec::with_capacity(input.len() * 3 / 4);
    let mut buffer: u32 = 0;
    let mut bits = 0;
    for byte in input.bytes() {
        let value = match byte {
            b'A'..=b'Z' => byte - b'A',
            b'a'..=b'z' => byte - b'a' + 26,
            b'0'..=b'9' => byte - b'0' + 52,
            b'-' | b'+' => 62,
            b'_' | b'/' => 63,
            b'=' => continue,
            _ => bail!("Invalid base64url character"),
        };
        buffer = (buffer << 6) | u32::from(value);
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push((buffer >> bits) as u8);
        }
    }
    Ok(out)
}

fn decode_jwt_payload(token: &str) -> Result<Value> {
    let payload = token
        .split('.')
        .nth(1)
        .context("JWT missing payload segment")?;
    let bytes = base64_url_decode(payload)?;
    serde_json::from_slice(&bytes).context("Invalid JWT payload JSON")
}
