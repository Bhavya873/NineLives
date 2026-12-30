//! Bounds the simulation work: a few moments fly at once, a few more wait, and everyone
//! else is turned away at once.

use std::sync::Arc;

use tokio::sync::{OwnedSemaphorePermit, Semaphore};

/// Two counts of free places. A permit is given back when it is dropped.
pub struct Gate {
    /// Places for requests that are flying or waiting to.
    places: Arc<Semaphore>,
    /// Flights that may run now.
    flights: Arc<Semaphore>,
}

impl Gate {
    /// A gate for `max_flights` at once and `max_waiting` behind them.
    pub fn new(max_flights: usize, max_waiting: usize) -> Gate {
        Gate {
            places: Arc::new(Semaphore::new(max_flights + max_waiting)),
            flights: Arc::new(Semaphore::new(max_flights)),
        }
    }

    /// A place to fly or wait in; None when all are taken.
    pub fn try_enter(&self) -> Option<OwnedSemaphorePermit> {
        Arc::clone(&self.places).try_acquire_owned().ok()
    }

    /// Waits for a flight. Call only while holding a place, which bounds the wait.
    pub async fn flight(&self) -> Option<OwnedSemaphorePermit> {
        // None only if the semaphore is closed, which nothing does.
        Arc::clone(&self.flights).acquire_owned().await.ok()
    }
}
