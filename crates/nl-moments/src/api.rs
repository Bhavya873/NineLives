//! The three routes of the contract's table. Nothing about a request (address, headers,
//! body) is ever logged.

use std::sync::Arc;

use axum::Router;
use axum::body::Bytes;
use axum::extract::{DefaultBodyLimit, State};
use axum::http::{HeaderMap, StatusCode, header};
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use nl_sim::play_moment::{PlayConfig, PlayMoment, PlayMomentError};
use subtle::ConstantTimeEq;
use tokio::sync::OwnedSemaphorePermit;

use crate::{Added, App, JudgeError, ServerError};

/// Seconds a turned-away player is asked to wait.
const RETRY_AFTER_S: &str = "5";

/// The server's routes for `app`. Bodies over play.toml's `max_bytes` get 413 before
/// anything reads them as a moment.
pub fn router(app: Arc<App>) -> Result<Router, ServerError> {
    let max_bytes = PlayConfig::built_in()
        .map_err(|error| JudgeError::Config(error.to_string()))?
        .max_bytes;
    Ok(Router::new()
        .route("/api/health", get(|| async { "ok" }))
        .route("/api/moments", get(download).post(share))
        .layer(DefaultBodyLimit::max(max_bytes))
        .with_state(app))
}

/// `POST /api/moments`: one moment from a player.
async fn share(State(app): State<Arc<App>>, body: Bytes) -> Response {
    let moment = match read_moment(&body) {
        Ok(moment) => moment,
        Err(refusal) => return refusal,
    };
    // A known moment, or a full store, is answered without flying anything.
    let id = moment.id();
    let status = {
        let app = Arc::clone(&app);
        tokio::task::spawn_blocking(move || app.store.check(&id)).await
    };
    match status {
        Ok(Added::Stored) => {}
        Ok(other) => return added(other),
        Err(_) => return failed("a store check panicked"),
    }
    let Some(place) = app.gate.try_enter() else {
        return busy();
    };
    let Some(flight) = app.gate.flight().await else {
        return busy();
    };
    // The permits go with the work: a player who hangs up does not free a running flight.
    let work = move || keep_if_useful(&app, &moment, [place, flight]);
    tokio::task::spawn_blocking(work)
        .await
        .unwrap_or_else(|_| failed("a replay panicked"))
}

/// The moment in a request body, or the reply refusing it.
fn read_moment(body: &[u8]) -> Result<PlayMoment, Response> {
    let refuse = |status, message: String| (status, message).into_response();
    let text = std::str::from_utf8(body).map_err(|_| {
        let message = "play moment: not UTF-8 text".to_string();
        refuse(StatusCode::UNPROCESSABLE_ENTITY, message)
    })?;
    PlayMoment::from_json(text).map_err(|error| {
        let status = match error {
            PlayMomentError::TooLarge { .. } => StatusCode::PAYLOAD_TOO_LARGE,
            _ => StatusCode::UNPROCESSABLE_ENTITY,
        };
        refuse(status, error.to_string())
    })
}

/// Flies the moment and stores it if training could learn from it. Blocking.
fn keep_if_useful(app: &App, moment: &PlayMoment, _permits: [OwnedSemaphorePermit; 2]) -> Response {
    let flight = match app.judge.fly(moment) {
        Ok(flight) => flight,
        Err(error) => {
            return (StatusCode::UNPROCESSABLE_ENTITY, error.to_string()).into_response();
        }
    };
    if !flight.is_useful() {
        let message = "play moment: not useful: the shipped controller lands it, \
                       or the AI never had the nozzles";
        return (StatusCode::UNPROCESSABLE_ENTITY, message).into_response();
    }
    match app.store.add(moment) {
        Ok(result) => {
            if result == Added::Stored {
                println!("moments: stored {}", moment.id());
            }
            added(result)
        }
        Err(error) => failed(&error.to_string()),
    }
}

/// `GET /api/moments`: everything stored, for the owner only.
async fn download(State(app): State<Arc<App>>, headers: HeaderMap) -> Response {
    if !has_token(&headers, &app.token) {
        let challenge = [(header::WWW_AUTHENTICATE, "Bearer")];
        return (StatusCode::UNAUTHORIZED, challenge).into_response();
    }
    match tokio::task::spawn_blocking(move || app.store.contents()).await {
        Ok(Ok(lines)) => ([(header::CONTENT_TYPE, "application/x-ndjson")], lines).into_response(),
        Ok(Err(error)) => failed(&error.to_string()),
        Err(_) => failed("reading the store panicked"),
    }
}

/// Whether the request carries `Authorization: Bearer <token>`. The comparison takes the
/// same time wherever a wrong token of the right length differs.
fn has_token(headers: &HeaderMap, token: &str) -> bool {
    headers
        .get(header::AUTHORIZATION)
        .and_then(|value| value.as_bytes().strip_prefix(b"Bearer "))
        .is_some_and(|given| given.ct_eq(token.as_bytes()).into())
}

/// The reply for what the store did, or would do.
fn added(result: Added) -> Response {
    match result {
        Added::Stored => (StatusCode::CREATED, "stored").into_response(),
        Added::Known => (StatusCode::OK, "already known").into_response(),
        Added::Full => (StatusCode::INSUFFICIENT_STORAGE, "full").into_response(),
    }
}

fn busy() -> Response {
    let retry = [(header::RETRY_AFTER, RETRY_AFTER_S)];
    (StatusCode::TOO_MANY_REQUESTS, retry, "busy; try again").into_response()
}

/// Logs `problem` (never anything from the request) and replies 500.
fn failed(problem: &str) -> Response {
    eprintln!("moments: {problem}");
    StatusCode::INTERNAL_SERVER_ERROR.into_response()
}
