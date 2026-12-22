use super::*;
use tiny_http::{Header, Request, Response, Server, StatusCode};
fn route(req: &mut Request, home: &Path, worker: &mut Option<Worker>) -> Result<Value> {
    let c = open(home, false)?;
    c.execute_batch("BEGIN")?;
    let url = req.url().to_owned();
    let (path, args) = url.split_once('?').unwrap_or((&url, ""));
    let segments = path.split('/').collect::<Vec<_>>();
    match (req.method().as_str(), segments.as_slice()) {
        ("GET", ["", "v1", "status"]) if args.is_empty() => query::status(&c),
        ("POST", ["", "v1", "search"]) if args.is_empty() => {
            use std::io::Read;
            let mut buf = Vec::new();
            req.as_reader().take(16385).read_to_end(&mut buf)?;
            ensure!(buf.len() <= 16384, "too_large");
            let q = serde_json::from_slice(&buf).context("invalid search")?;
            query::search(&c, &q, worker)
        }
        ("GET", ["", "v1", "hits", id, "why"]) if args.is_empty() => query::inspect(&c, id, None),
        ("GET", ["", "v1", "hits", id, "nearby"]) => {
            let n = if args.is_empty() {
                30
            } else {
                args.strip_prefix("seconds=")
                    .and_then(|v| v.parse().ok())
                    .context("invalid seconds")?
            };
            query::inspect(&c, id, Some(n))
        }
        _ => bail!("not_found"),
    }
}
fn err(code: u16, msg: &str) -> (u16, Value) {
    (
        code,
        json!({"code":msg,"message":msg,"retryable":code==503}),
    )
}
pub fn serve(home: &Path, port: u16) -> Result<()> {
    let token = std::env::var("SIFT_TOKEN").context("set SIFT_TOKEN to a random secret")?;
    ensure!(
        token.len() >= 32 && token.bytes().all(|x| x.is_ascii_graphic()),
        "invalid token format"
    );
    let auth = format!("Bearer {token}");
    let addr = format!("127.0.0.1:{port}");
    let server = Server::http(&addr).map_err(|e| anyhow::anyhow!("{e}"))?;
    eprintln!("Sift listening on {addr}");
    let mut worker = None;
    for mut req in server.incoming_requests() {
        let valid = req
            .headers()
            .iter()
            .any(|h| h.field.equiv("Authorization") && h.value.as_str() == auth);
        let host = req
            .headers()
            .iter()
            .any(|h| h.field.equiv("Host") && h.value.as_str() == addr);
        let cross = req.headers().iter().any(|h| h.field.equiv("Origin"));
        let (code, body) = if !valid {
            err(401, "unauthorized")
        } else if !host || cross {
            err(403, "denied")
        } else if req.body_length().unwrap_or(0) > 16384 {
            err(413, "too_large")
        } else {
            match route(&mut req, home, &mut worker) {
                Ok(value) => (200, value),
                Err(e) => match e.to_string().as_str() {
                    "stale_cursor" => err(409, "stale_cursor"),
                    "not_found" => err(404, "not_found"),
                    "too_large" => err(413, "too_large"),
                    m if m.starts_with("invalid") => err(400, "invalid_request"),
                    m if m.starts_with("capability_unavailable") => {
                        worker = None;
                        err(503, "capability_unavailable")
                    }
                    _ => err(500, "catalog_error"),
                },
            }
        };
        let resp = Response::from_string(body.to_string())
            .with_status_code(StatusCode(code))
            .with_header(Header::from_bytes("Content-Type", "application/json").unwrap())
            .with_header(Header::from_bytes("Cache-Control", "no-store").unwrap());
        let _ = req.respond(resp);
    }
    Ok(())
}
