//! The messages between the simulator and the control program (`docs/control-link.md`):
//! the simulator sends a `StateMessage`, the program answers with a `CommandMessage`.
//!
//! A change to what any byte means needs a new `VERSION`.

mod actuators;
mod command;
mod frame;
mod state;
mod wire;

pub use command::{COMMAND_BYTES, CommandMessage};
pub use frame::{LinkError, Stamp, VERSION};
pub use state::{STATE_BYTES, StateMessage};
