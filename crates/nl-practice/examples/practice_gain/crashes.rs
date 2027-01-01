//! Makes the moments a player would have: the shipped Hybrid flies the game's playground,
//! dropped high and wide or driven into its flip plates and ramps, and every crash that
//! followed an upset gives the moment the game would have kept.

use nl_sim::control::ctx_for_world;
use std::error::Error;

use nl_control::{Controller, ControllerKind};
use nl_rules::conventions::DEFAULT_GROUND_FRICTION;
use nl_rules::course::{CourseSpec, PieceSpec};
use nl_rules::input::InputFrame;
use nl_rules::modes::ModesConfig;
use nl_rules::play_moment::{MomentCourse, MomentMode, PlayMoment};
use nl_rules::scenarios::ScenariosConfig;
use nl_rules::vehicle_config::VehicleConfig;
use nl_rules::wind::WindLevel;
use nl_sim::play_moment::moment_of_world;
use nl_sim::world::World;
use rand::{RngExt, SeedableRng};
use rand_chacha::ChaCha8Rng;

/// The longest one flight runs, in physics steps (10 s).
const FLIGHT_STEPS: usize = 1200;

/// What the flights are made from.
pub struct CrashSource {
    pub vehicle: VehicleConfig,
    pub modes: ModesConfig,
    pub scenarios: ScenariosConfig,
    /// The playground.
    pub course: CourseSpec,
}

/// Where a flight starts and what the driver holds.
struct Launch {
    position_m: [f32; 3],
    rotation_xyzw: [f32; 4],
    velocity_m_s: [f32; 3],
    spin_rad_s: [f32; 3],
    input: InputFrame,
}

impl CrashSource {
    /// The first `count` crash moments of the flights numbered from `first_flight`.
    pub fn crashes(
        &self,
        hybrid: &mut ControllerKind,
        first_flight: u64,
        count: usize,
    ) -> Result<Vec<PlayMoment>, Box<dyn Error>> {
        let mut moments = Vec::with_capacity(count);
        let mut flight = first_flight;
        while moments.len() < count {
            moments.extend(self.fly(hybrid, flight)?);
            flight += 1;
        }
        Ok(moments)
    }

    /// One flight: its moment if it ended in a crash after an upset.
    fn fly(
        &self,
        hybrid: &mut ControllerKind,
        flight: u64,
    ) -> Result<Option<PlayMoment>, Box<dyn Error>> {
        let mut rng = ChaCha8Rng::seed_from_u64(flight);
        let arcade = rng.random_range(0.0..1.0) < 0.3;
        let (mode, moment_mode) = if arcade {
            (self.modes.arcade, MomentMode::Arcade)
        } else {
            (self.modes.realistic, MomentMode::Realistic)
        };
        let wind = if rng.random_range(0.0..1.0) < 0.2 {
            WindLevel::Breeze
        } else {
            WindLevel::Off
        };
        let mut world = World::new_on_course(
            &self.vehicle,
            mode,
            &self.course,
            DEFAULT_GROUND_FRICTION,
            flight,
        );
        world.set_wind(
            self.scenarios.wind.level(wind),
            rng.random_range(-std::f32::consts::PI..std::f32::consts::PI),
        );
        let launch = if rng.random_range(0.0..1.0) < 0.5 {
            wide_drop(&mut rng)
        } else {
            self.drive_at_a_piece(&mut rng)
        };
        world.place_car(
            launch.position_m,
            launch.rotation_xyzw,
            launch.velocity_m_s,
            launch.spin_rad_s,
        )?;
        hybrid.reset(flight);
        let mut upset = None;
        for _ in 0..FLIGHT_STEPS {
            if world.is_control_step() {
                let ctx = ctx_for_world(&world, launch.input);
                world.set_controller_throttles(hybrid.act(&ctx));
            }
            let before_s = world.upset_elapsed_s();
            world.step(launch.input);
            if world.is_crashed() {
                return Ok(upset);
            }
            upset = match world.upset_elapsed_s() {
                None => None,
                // A new upset began on this step, as `MomentRecorder` in nl-wasm sees it.
                Some(now_s) if before_s.is_none_or(|before_s| now_s < before_s) => {
                    moment_of_world(&world, MomentCourse::Playground, moment_mode, wind).ok()
                }
                Some(_) => upset,
            };
        }
        Ok(None)
    }

    /// The car on its wheels a little way before a flip plate, ramp or kicker, driving at it.
    fn drive_at_a_piece(&self, rng: &mut ChaCha8Rng) -> Launch {
        let mut targets = Vec::new();
        for piece in &self.course.pieces {
            match piece {
                PieceSpec::KickPlate { pos, .. } => targets.push((*pos, 0.0_f32)),
                PieceSpec::Ramp { pos, yaw, .. } | PieceSpec::Kicker { pos, yaw, .. } => {
                    targets.push((*pos, *yaw))
                }
                _ => {}
            }
        }
        let (pos, yaw_deg) = targets[rng.random_range(0..targets.len())];
        let heading = (yaw_deg + rng.random_range(-6.0..6.0_f32)).to_radians();
        // A yaw about +Y turns the nose from +X towards −Z.
        let forward = [heading.cos(), 0.0, -heading.sin()];
        let back_m = rng.random_range(6.0..20.0);
        let aside_m = rng.random_range(-1.5..1.5);
        let speed_m_s = rng.random_range(12.0..32.0);
        Launch {
            position_m: [
                pos[0] - back_m * forward[0] - aside_m * forward[2],
                0.7,
                pos[2] - back_m * forward[2] + aside_m * forward[0],
            ],
            rotation_xyzw: [0.0, (heading / 2.0).sin(), 0.0, (heading / 2.0).cos()],
            velocity_m_s: forward.map(|part| part * speed_m_s),
            spin_rad_s: [0.0; 3],
            input: InputFrame {
                throttle: rng.random_range(60..=127),
                steer: rng.random_range(-30..=30),
                ..InputFrame::default()
            },
        }
    }
}

/// A drop from high up anywhere in the middle of the playground, in any attitude.
fn wide_drop(rng: &mut ChaCha8Rng) -> Launch {
    let mut draw = |low: f32, high: f32| rng.random_range(low..high);
    let rotation = [
        draw(-1.0, 1.0),
        draw(-1.0, 1.0),
        draw(-1.0, 1.0),
        draw(-1.0, 1.0),
    ];
    let length = rotation.iter().map(|part| part * part).sum::<f32>().sqrt();
    Launch {
        position_m: [draw(-200.0, 200.0), draw(3.0, 20.0), draw(-200.0, 200.0)],
        rotation_xyzw: rotation.map(|part| part / length),
        velocity_m_s: [draw(-20.0, 20.0), draw(-6.0, 4.0), draw(-20.0, 20.0)],
        spin_rad_s: [draw(-5.0, 5.0), draw(-5.0, 5.0), draw(-5.0, 5.0)],
        input: InputFrame::default(),
    }
}
