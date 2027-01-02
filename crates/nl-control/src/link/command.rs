//! The command message: the control program's answer, one throttle per nozzle.

use nl_rules::conventions::{NOZZLE_COUNT, NOZZLE_NAMES};

use super::frame::{Kind, LinkError, Stamp, open, seal};

/// The length of a command message, in bytes.
pub const COMMAND_BYTES: usize = 72;

/// What the control program asks the valves to do.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct CommandMessage {
    /// The stamp of the state message this answers.
    pub stamp: Stamp,
    /// Throttles from 0 to 1, in nozzle order.
    pub throttles: [f32; NOZZLE_COUNT],
}

impl CommandMessage {
    /// The message's bytes. Refuses a throttle that is not from 0 to 1.
    pub fn encode(&self) -> Result<Vec<u8>, LinkError> {
        check_throttles(&self.throttles)?;
        seal(Kind::Command, self.stamp, COMMAND_BYTES, |writer| {
            writer.f32s(&self.throttles);
            Ok(())
        })
    }

    /// The command in `bytes`, if they are an unbroken command message of this version.
    pub fn decode(bytes: &[u8]) -> Result<CommandMessage, LinkError> {
        let (stamp, mut reader) = open(bytes, Kind::Command, COMMAND_BYTES)?;
        let throttles = reader.f32s()?;
        check_throttles(&throttles)?;
        Ok(CommandMessage { stamp, throttles })
    }
}

fn check_throttles(throttles: &[f32; NOZZLE_COUNT]) -> Result<(), LinkError> {
    for (nozzle, &found) in NOZZLE_NAMES.into_iter().zip(throttles) {
        // A NaN is in no range, so this refuses it too.
        if !(0.0..=1.0).contains(&found) {
            return Err(LinkError::BadThrottle { nozzle, found });
        }
    }
    Ok(())
}
