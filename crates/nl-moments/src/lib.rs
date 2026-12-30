//! The sharing server (docs/contracts/play-moments.md, "Sharing"): players post play
//! moments, the useful ones are kept in one file, and the owner downloads them. All
//! checks and all physics are the sim's; this crate only does HTTP and storage.

mod api;
mod gate;
mod judge;
pub mod settings;
mod store;

use std::future::{Future, IntoFuture};
use std::sync::Arc;
use std::time::Duration;

use tokio::net::TcpListener;

pub use api::router;
pub use gate::Gate;
pub use judge::{Judge, JudgeError};
pub use store::{Added, LoadReport, Store, StoreError};

use settings::Settings;

/// How many moments are flown at once.
pub const MAX_FLIGHTS: usize = 2;
/// How many more may wait for a flight before players are told to come back.
pub const MAX_WAITING: usize = 4;
/// How long open requests get to finish after the stop signal.
const SHUTDOWN_GRACE: Duration = Duration::from_secs(10);

/// Everything a request needs.
pub struct App {
    judge: Judge,
    store: Store,
    gate: Gate,
    token: String,
}

/// Why the server could not start or stopped.
#[derive(Debug, thiserror::Error)]
pub enum ServerError {
    /// The built-in configs or policy are broken.
    #[error(transparent)]
    Judge(#[from] JudgeError),
    /// The moments file cannot be used.
    #[error(transparent)]
    Store(#[from] StoreError),
    /// The listening socket failed.
    #[error("server: {0}")]
    Io(#[from] std::io::Error),
}

impl App {
    /// Loads the car, the shipped policy and the moments file.
    pub fn new(settings: &Settings) -> Result<Arc<App>, ServerError> {
        Ok(Arc::new(App {
            judge: Judge::built_in()?,
            store: Store::open(&settings.file, settings.max_moments)?,
            gate: Gate::new(MAX_FLIGHTS, MAX_WAITING),
            token: settings.token.clone(),
        }))
    }

    /// The limit on flights; tests fill it to see what players are then told.
    pub fn gate(&self) -> &Gate {
        &self.gate
    }

    /// What was found in the moments file at start.
    pub fn loaded(&self) -> LoadReport {
        self.store.loaded()
    }
}

/// Serves `app` on `listener` until `stop` completes, then lets open requests finish for
/// up to `SHUTDOWN_GRACE`.
pub async fn serve(
    app: Arc<App>,
    listener: TcpListener,
    stop: impl Future<Output = ()> + Send + 'static,
) -> Result<(), ServerError> {
    let (stopping, stopped) = tokio::sync::oneshot::channel();
    let signal = async move {
        stop.await;
        // The receiver only goes away once the server has already ended.
        let _ = stopping.send(());
    };
    let server = axum::serve(listener, router(app)?)
        .with_graceful_shutdown(signal)
        .into_future();
    let deadline = async move {
        if stopped.await.is_ok() {
            tokio::time::sleep(SHUTDOWN_GRACE).await;
        }
    };
    tokio::select! {
        result = server => Ok(result?),
        () = deadline => {
            eprintln!("moments: some requests did not finish in time");
            Ok(())
        }
    }
}
