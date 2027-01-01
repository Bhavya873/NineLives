//! The simulated world: the ground, the car, and the fixed physics step.
//!
//! `World::step` advances exactly one physics step of `PHYSICS_DT_S` (1/120 s),
//! following the order in SPEC §7.1. The ground is either one big flat box or a course
//! built from course JSON (SPEC §7.11).
//!
//! `snapshot` and `restore` save and load the whole world as bytes, for training
//! checkpoints and the determinism tests. The game's respawn is lighter: it only puts
//! the car back at its `Checkpoint` (SPEC §7.9).

pub mod external;

use rand::SeedableRng;
use rand_chacha::ChaCha8Rng;
use rapier3d::prelude::*;
use serde::{Deserialize, Serialize};

use crate::actuator_model::ActuatorState;
use crate::car::Car;
use crate::car_state::{
    CarModel, CarState, TERRAIN_PROBE_COUNT, Touchdown, height_above_ground_m, read_car_model,
    terrain_probe_heights_m,
};
use crate::chaos::apply_chaos_knock;
use crate::checkpoint::Checkpoint;
use crate::contacts::{
    BodyContacts, BodyPose, MotionBeforeStep, ScrapeRule, is_touching, is_touching_tagged,
    read_body_contacts,
};
use crate::conventions::{
    NOZZLE_COUNT, PHYSICS_DT_S, PHYSICS_HZ, PHYSICS_STEPS_PER_CONTROL_STEP, WHEEL_COUNT,
    gravity_vector,
};
use crate::course::{BoundsSpec, CourseSpec};
use crate::course_build::{OBSTACLE_USER_DATA, build_course_shapes, shape_collider};
use crate::course_triggers::{CourseTriggers, TriggerAction};
use crate::diagnostics::{
    ChassisContactPoint, WheelDiagnostics, chassis_contact_points, wheel_diagnostics,
};
use crate::events::{EventInputs, EventTracker, SimEvent};
use crate::floor_hook::FloorNormalHook;
use crate::forecast::{ForecastSettings, LandingForecast, LandingView, forecast, landing_view};
use crate::g_load::GLoad;
use crate::hop_boost::{HopBlockedReason, HopBoost, boost_speed_share, combine_throttles};
use crate::input::{BUTTON_BOOST, BUTTON_CHAOS, BUTTON_HOP, BUTTON_RESET, InputFrame};
use crate::landing::heading_error_sin_cos;
use crate::modes::ModeParams;
use crate::pressure_air::NozzleFlow;
use crate::tank::AirTank;
use crate::thrusters::full_throttle_force_body_n;
use crate::traversal::{ApproachConfig, CarSample, TraversalNote, TraversalTracker};
use crate::vehicle_config::VehicleConfig;
use crate::wind::{Wind, WindLevelConfig};

/// Ground friction for flat-ground worlds when nothing else is chosen (SPEC §7.2).
/// It only matters when the car's body scrapes the ground.
pub const DEFAULT_GROUND_FRICTION: f32 = 1.0;

/// Half-size of the flat ground box, in metres. Big enough that M1 tests never
/// drive off it. Courses build their own floor instead (`course_build`).
const FLAT_GROUND_HALF_EXTENTS_M: [f32; 3] = [2000.0, 0.5, 2000.0];

/// Where the car starts on flat ground: centre of mass a little above its resting
/// height (about 0.6 m) so it settles onto its wheels.
const FLAT_GROUND_START_HEIGHT_M: f32 = 0.7;

/// Where something is and which way it faces, in world coordinates.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct Pose {
    /// Centre position.
    pub position_m: [f32; 3],
    /// Orientation as a quaternion (x, y, z, w), the order three.js uses.
    pub rotation_xyzw: [f32; 4],
}

impl Pose {
    /// Builds a pose from Rapier's position vector and rotation quaternion.
    pub fn new(position_m: Vector, rotation: Rotation) -> Pose {
        Pose {
            position_m: position_m.to_array(),
            rotation_xyzw: [rotation.x, rotation.y, rotation.z, rotation.w],
        }
    }

    /// The same pose as Rapier's type, with the rotation normalized.
    pub fn to_rapier(&self) -> Pose3 {
        let [x, y, z, w] = self.rotation_xyzw;
        let rotation = Rotation::from_xyzw(x, y, z, w).normalize();
        Pose3::from_parts(Vector::from_array(self.position_m), rotation)
    }
}

/// Most events kept waiting for `drain_events`; older ones are dropped.
const MAX_PENDING_EVENTS: usize = 256;

/// Version of the snapshot byte format. Bump it whenever `World`, `Car` or anything
/// they contain changes shape, so old snapshots are refused instead of misread.
pub const SNAPSHOT_FORMAT_VERSION: u32 = 20;

/// Why a snapshot could not be made or loaded.
#[derive(Debug, thiserror::Error)]
pub enum SnapshotError {
    #[error("world snapshot could not be encoded or decoded: {0}")]
    Encoding(#[from] postcard::Error),

    #[error("a world with the pressure air model cannot be saved: a snapshot leaves it out")]
    PressureAir,

    #[error("world snapshot has format version {found}, but this build reads version {expected}")]
    WrongVersion { found: u32, expected: u32 },

    #[error("world snapshot has {extra_bytes} unexpected bytes after the end")]
    TrailingBytes { extra_bytes: usize },
}

/// Why the car could not be placed.
#[derive(Debug, thiserror::Error)]
pub enum PlaceCarError {
    #[error("place_car: `{what}` contains a NaN or infinite number")]
    NotFinite { what: &'static str },

    #[error("place_car: the rotation quaternion has zero length; use [0, 0, 0, 1] for no rotation")]
    ZeroRotation,

    /// A driving stage could not build its course (a broken pieces.json).
    #[error("episode course: {0}")]
    BadCourse(String),
}

/// A world with flat ground or a course, and one car.
#[derive(Serialize, Deserialize)]
pub struct World {
    physics: PhysicsWorld,
    car: Car,
    /// The throttles the controller asked for last; held until it asks again (SPEC §7.1).
    controller_throttles: [f32; NOZZLE_COUNT],
    /// The physics preset in use (Realistic, Arcade or anything in between).
    mode: ModeParams,
    tank: AirTank,
    hop_boost: HopBoost,
    events: EventTracker,
    /// Events not yet collected by `drain_events`. Not saved in snapshots, so a
    /// restored world never reports the same event twice.
    #[serde(skip)]
    pending_events: Vec<SimEvent>,
    /// Last step's input, to tell a new button press from a held button.
    previous_input: InputFrame,
    /// Where the car respawns after a crash or a reset.
    checkpoint: Checkpoint,
    /// Physics steps since the crash, while the wreck waits.
    steps_since_crash: u32,
    /// If set, a crashed car respawns by itself after this many steps (the game turns
    /// it on; training ends the episode at the crash instead). A setting of whoever owns
    /// the world, not state, so it is not in snapshots and `restore` keeps it.
    #[serde(skip)]
    auto_respawn_after_steps: Option<u32>,
    /// The course's bounds box; leaving it is an out-of-bounds crash. None on flat ground.
    course_bounds: Option<BoundsSpec>,
    /// The course's checkpoint and finish lines and kick plates, and the car's progress.
    triggers: CourseTriggers,
    /// When an entry onto a piece is clean and when a body touch is a Scrape
    /// (`configs/approach.toml`).
    approach: ApproachConfig,
    /// The record of the car's pass over each course piece (docs/contracts/traversal.md).
    traversal: TraversalTracker,
    /// Physics steps since the last Scrape event, so one long scrape reports once.
    steps_since_scrape_event: u32,
    /// The passenger's smoothed g-load (SPEC §9.4).
    g_load: GLoad,
    /// World time when the car crossed the finish line, in s.
    finish_time_s: Option<f32>,
    /// The wind and its gusts (SPEC §7.2), on a seeded stream of their own.
    wind: Wind,
    /// A kick plate's push on its way to another engine's next step (`external`). Always
    /// zero between steps of a Rapier world, so snapshots leave it out.
    #[serde(skip)]
    pending_push: external::Push,
    /// The sim's random generator for Chaos (CONTRIBUTING.md golden rule 2).
    rng: ChaCha8Rng,
    step_count: u64,
    /// Rapier's velocity from just before the latest step, for the test that feeds it to
    /// the external-engine path (`external`).
    #[cfg(test)]
    #[serde(skip)]
    motion_before_last_step: Option<MotionBeforeStep>,
    /// The throttles Rapier's valves were told in the latest step, for the same test.
    #[cfg(test)]
    #[serde(skip)]
    pub(crate) commanded_last_step: [f32; NOZZLE_COUNT],
}

impl World {
    /// Builds flat ground and puts the car at the origin, facing world +X, with a full
    /// tank for `mode`. `seed` starts the random generator (used by Chaos), so the same
    /// seed and inputs always give the same run.
    ///
    /// `ground_friction` applies when the car's body scrapes the ground. Tyre grip
    /// comes from `wheels.friction_slip` in the vehicle config instead, because
    /// Rapier's raycast wheels do not read collider friction.
    pub fn new_on_flat_ground(
        vehicle_config: &VehicleConfig,
        mode: ModeParams,
        ground_friction: f32,
        seed: u64,
    ) -> World {
        let mut physics = new_physics();
        physics.insert_collider(build_flat_ground(ground_friction), None);
        let start_m = Vector::new(0.0, FLAT_GROUND_START_HEIGHT_M, 0.0);
        World::with_car(physics, vehicle_config, mode, start_m, 0.0, None, seed)
    }

    /// Builds a checked course (SPEC §7.11) and puts the car at its start, with a full
    /// tank for `mode`. Leaving the course's bounds box is an out-of-bounds crash.
    /// `ground_friction` applies to every solid course shape, as on flat ground.
    pub fn new_on_course(
        vehicle_config: &VehicleConfig,
        mode: ModeParams,
        course: &CourseSpec,
        ground_friction: f32,
        seed: u64,
    ) -> World {
        let mut physics = new_physics();
        let shapes = build_course_shapes(course);
        for shape in &shapes {
            if let Some(collider) = shape_collider(shape, ground_friction) {
                physics.insert_collider(collider, None);
            }
        }
        let start_m = Vector::from_array(course.start.pos);
        let yaw_rad = course.start.yaw.to_radians();
        let mut world = World::with_car(
            physics,
            vehicle_config,
            mode,
            start_m,
            yaw_rad,
            Some(course.bounds),
            seed,
        );
        world.triggers = CourseTriggers::from_course(course, &shapes);
        world.traversal = TraversalTracker::for_course(course, world.approach);
        world
    }

    /// Adds the car to `physics` at `start_m`, facing `yaw_rad`, and wraps it all up.
    fn with_car(
        mut physics: PhysicsWorld,
        vehicle_config: &VehicleConfig,
        mode: ModeParams,
        start_m: Vector,
        yaw_rad: f32,
        course_bounds: Option<BoundsSpec>,
        seed: u64,
    ) -> World {
        let car = Car::spawn(&mut physics, vehicle_config, start_m, yaw_rad);
        // Fill the scene-query tree now; otherwise the wheel rays on the very first
        // step would find nothing, because Rapier only refreshes it inside a step.
        physics.detect_collisions(&(), &());
        let checkpoint = Checkpoint::of_chassis(&physics.bodies[car.chassis]);

        World {
            physics,
            car,
            controller_throttles: [0.0; NOZZLE_COUNT],
            mode,
            tank: AirTank::full(&mode),
            hop_boost: HopBoost::default(),
            events: EventTracker::default(),
            pending_events: Vec::new(),
            previous_input: InputFrame::default(),
            checkpoint,
            steps_since_crash: 0,
            auto_respawn_after_steps: None,
            course_bounds,
            triggers: CourseTriggers::default(),
            approach: ApproachConfig::built_in(),
            traversal: TraversalTracker::empty(),
            steps_since_scrape_event: u32::MAX,
            g_load: GLoad::default(),
            finish_time_s: None,
            wind: Wind::calm(seed),
            pending_push: external::Push::default(),
            rng: ChaCha8Rng::seed_from_u64(seed),
            step_count: 0,
            #[cfg(test)]
            motion_before_last_step: None,
            #[cfg(test)]
            commanded_last_step: [0.0; NOZZLE_COUNT],
        }
    }

    /// Advances the world by one physics step (1/120 s). After a crash the wreck stays
    /// frozen until it respawns (SPEC §7.9): by itself if `enable_auto_respawn` was
    /// called, or when the Reset button is pressed, `respawn` is called or the car is
    /// placed again.
    pub fn step(&mut self, input: InputFrame) {
        let presses = input.newly_pressed_buttons(self.previous_input);
        self.previous_input = input;
        if presses & BUTTON_RESET != 0 {
            self.respawn();
        }
        if self.is_crashed() {
            self.wait_to_respawn();
        } else {
            self.step_car(input, presses);
        }
        self.step_count += 1;
    }

    /// One physics step of a car that has not crashed, in SPEC §7.1 order.
    /// `presses` are the buttons that went down this step.
    fn step_car(&mut self, input: InputFrame, presses: u16) {
        // The knock is already on Rapier's body.
        self.apply_driver_input(input, presses);
        let commanded = self.commanded_throttles();
        // 5–8. Valve lag, tank gate, air drag in this step's wind, nozzle forces, wheels.
        let flow = self.air_flow();
        let thrust_multiplier = self.mode.thrust_scale * flow.gate;
        self.wind.step(PHYSICS_DT_S);
        let thrust_n = self.car.prepare_physics_step(
            &mut self.physics,
            input,
            commanded,
            thrust_multiplier,
            self.wind.velocity_m_s(),
        );
        // 9. The physics step. Impacts are judged on the speed from just before it.
        let motion_before = MotionBeforeStep::of(&self.physics.bodies[self.car.chassis]);
        #[cfg(test)]
        {
            self.motion_before_last_step = Some(motion_before);
            self.commanded_last_step = commanded;
        }
        self.physics.step_with_events(&FloorNormalHook, &());
        // Rapier's car has no gas weight.
        self.update_g_load(Vector::ZERO);
        let touching_after = self.wheels_touching();
        let wheels_down_after = count_true(touching_after);
        // 10. The tank: pay for this step's thrust, then refill if on the ground.
        self.tank
            .use_air(thrust_n, flow.exhaust_speed_m_s, PHYSICS_DT_S, &self.mode);
        self.tank
            .refill(wheels_down_after, PHYSICS_DT_S, &self.mode);
        // 11. Course triggers (SPEC §7.11), before the crash rules so a line crossed on
        // the step of a crash still counts. Kick impulses act from the next step.
        self.update_triggers();
        // 12. Events (SPEC §7.9).
        self.update_events(&motion_before, touching_after);
        self.update_traversal(touching_after);
    }

    /// Steps 1–2 of `step_car`: the driver's Hop and Boost buttons feed the feed-forward,
    /// and the chaos button knocks the car. Returns the knock, or no push.
    fn apply_driver_input(&mut self, input: InputFrame, presses: u16) -> external::Push {
        let wheels_down = self.wheels_touching_count();
        let air_kg = self.tank.air_kg();
        let hop_just_pressed = presses & BUTTON_HOP != 0;
        let boost_held = input.is_pressed(BUTTON_BOOST);
        self.hop_boost.update(
            hop_just_pressed,
            boost_held,
            wheels_down,
            air_kg,
            &self.mode,
            PHYSICS_DT_S,
        );
        if presses & BUTTON_CHAOS == 0 {
            return external::Push::default();
        }
        self.knock()
    }

    /// Steps 3–4 of `step_car`: the held controller throttles plus the Hop/Boost
    /// feed-forward, clamped (SPEC §7.7).
    fn commanded_throttles(&self) -> [f32; NOZZLE_COUNT] {
        let forward_speed_m_s = self.car.forward_speed_m_s(&self.physics);
        let boost_share = boost_speed_share(&self.car.config().drive, forward_speed_m_s);
        let feed_forward = self
            .hop_boost
            .feed_forward_throttles(&self.mode, boost_share);
        let controller = if self.thrusters_locked() {
            [0.0; NOZZLE_COUNT]
        } else {
            self.controller_throttles
        };
        combine_throttles(feed_forward, controller)
    }

    /// Folds this step's seat g-load into the smoothed passenger g-load (SPEC §9.4).
    /// `gas_shift_m` is how far the centre of mass that the velocities are of lies from
    /// the dry car's, which the seat is measured from.
    fn update_g_load(&mut self, gas_shift_m: Vector) {
        let passenger = &self.car.config().passenger;
        let body = &self.physics.bodies[self.car.chassis];
        self.g_load.update(
            body,
            (Vector::from_array(passenger.seat_offset_m) - gas_shift_m).to_array(),
            PHYSICS_DT_S,
            passenger.smoothing_s,
        );
    }

    /// The passenger's smoothed g-load now, in g (SPEC §9.4).
    pub fn g_load(&self) -> f32 {
        self.g_load.g()
    }

    /// The raw (per-tick, unsmoothed) peak seat g of the current stunt window, in g
    /// (`docs/contracts/g-meter.md`): from AirborneStart to 0.5 s after the touchdown,
    /// 0 before the first take-off since a respawn or placement.
    pub fn peak_g_load(&self) -> f32 {
        self.events.peak_raw_g()
    }

    /// The peak of the displayed (0.1 s smoothed) g over the same window, in g.
    pub fn peak_displayed_g_load(&self) -> f32 {
        self.events.peak_displayed_g()
    }

    /// Gives the car a random Chaos knock (SPEC §7.12).
    fn knock(&mut self) -> external::Push {
        let body = &mut self.physics.bodies[self.car.chassis];
        apply_chaos_knock(body, &self.car.config().chaos, &mut self.rng)
    }

    /// Counts the frozen wreck's time and respawns once the auto-respawn delay is up.
    fn wait_to_respawn(&mut self) {
        self.steps_since_crash = self.steps_since_crash.saturating_add(1);
        if let Some(delay_steps) = self.auto_respawn_after_steps
            && self.steps_since_crash >= delay_steps
        {
            self.respawn();
        }
    }

    /// Sets the wind (SPEC §7.2): `level`'s mean speed and gusts, blowing towards
    /// `direction_yaw_rad` (0 along world +X, positive turning left, like the car's yaw).
    pub fn set_wind(&mut self, level: WindLevelConfig, direction_yaw_rad: f32) {
        self.wind.set(level, direction_yaw_rad);
    }

    /// Sets the wind to `level` in a direction drawn from the world's seed (the game's
    /// Off / Breeze / Storm setting, from `[wind]` in scenarios.toml).
    pub fn set_wind_level(&mut self, level: WindLevelConfig) {
        self.wind.set_level(level);
    }

    /// The wind's mean speed and gusts (see `set_wind`).
    pub fn wind_level(&self) -> WindLevelConfig {
        self.wind.level()
    }

    /// Where the wind blows towards, as a heading about +Y, in rad (see `set_wind`).
    pub fn wind_direction_yaw_rad(&self) -> f32 {
        self.wind.direction_yaw_rad()
    }

    /// The wind now, mean plus gust, in world coordinates, in m/s (for the HUD).
    pub fn wind_m_s(&self) -> [f32; 3] {
        self.wind.velocity_m_s()
    }

    /// Makes a crashed car respawn by itself after `delay_s` of sim time (the game's
    /// explode-and-respawn rule, SPEC §7.9). Off by default.
    pub fn enable_auto_respawn(&mut self, delay_s: f32) {
        let delay_steps = (delay_s * PHYSICS_HZ as f32).round() as u32;
        self.auto_respawn_after_steps = Some(delay_steps);
    }

    /// Puts the car back at the last checkpoint with a full tank, clears any crash and
    /// reports `SimEvent::Respawn` (SPEC §7.9). Mode, clock and random generator carry on.
    pub fn respawn(&mut self) {
        self.move_car_to(self.checkpoint);
        self.refill_tank();
        self.keep_event(SimEvent::Respawn);
    }

    /// Makes the car's current pose and motion the place it respawns. Does nothing
    /// while the car is crashed, so a wreck never becomes a respawn point.
    pub fn set_checkpoint(&mut self) {
        if self.is_crashed() {
            return;
        }
        self.checkpoint = Checkpoint::of_chassis(&self.physics.bodies[self.car.chassis]);
    }

    /// Feeds this step's state to the event rules and keeps any new events.
    /// `touching` is which wheels touch after this step's physics step.
    fn update_events(&mut self, motion_before: &MotionBeforeStep, touching: [bool; WHEEL_COUNT]) {
        let scrape_rule = self.scrape_rule();
        let body_pose = BodyPose {
            pose: *self.physics.bodies[self.car.chassis].position(),
            tilt_rad: self.tilt_rad(),
        };
        let contacts = read_body_contacts(
            &self.physics,
            self.car.body_collider,
            self.car.roof_collider,
            motion_before,
            &scrape_rule,
            &body_pose,
        );
        self.apply_event_rules(motion_before, touching, &contacts);
    }

    /// The event rules on what the body and roof touched this step.
    fn apply_event_rules(
        &mut self,
        motion_before: &MotionBeforeStep,
        touching: [bool; WHEEL_COUNT],
        contacts: &BodyContacts,
    ) {
        self.report_scrape(contacts.scrape_speed_m_s);
        let inputs = self.event_inputs(motion_before, touching, contacts);
        let config = &self.car.config().events;
        self.events
            .update(&inputs, config, PHYSICS_DT_S, &mut self.pending_events);
        self.drop_events_over_the_cap();
        if self.events.crashed() {
            // The wreck stays frozen, so close its valves rather than show live flames.
            self.reset_controls();
        }
    }

    /// The numbers the event rules read this step (SPEC §7.9). `touching` is which wheels
    /// touch after the physics step.
    fn event_inputs(
        &self,
        motion_before: &MotionBeforeStep,
        touching: [bool; WHEEL_COUNT],
        contacts: &BodyContacts,
    ) -> EventInputs {
        let body = &self.physics.bodies[self.car.chassis];
        let nose = body.rotation() * Vector::X;
        let compressions = self.car.compressions_of(touching);
        EventInputs {
            wheels_down: count_true(touching),
            tilt_rad: self.tilt_rad(),
            spin_rad_s: body.angvel().length(),
            motion_before_step: Touchdown {
                spin_rad_s: motion_before.angular_velocity_rad_s.length(),
                fall_m_s: -motion_before.linear_velocity_m_s.y,
            },
            air_used_kg: self.tank.air_used_kg(),
            height_m: body.translation().y,
            impact_speed_m_s: contacts.impact_speed_m_s,
            roof_touching: contacts.roof_touching,
            nose_world: nose.to_array(),
            forward_speed_m_s: nose.dot(body.linvel()),
            max_suspension_compression: largest(compressions),
            outside_course: self
                .course_bounds
                .is_some_and(|bounds| !bounds.contains(body.center_of_mass().to_array())),
            raw_g: self.g_load.raw_g(),
            displayed_g: self.g_load.g(),
        }
    }

    /// The scrape rule (docs/contracts/crash-scrape.md) from the car's size and
    /// `configs/approach.toml`.
    fn scrape_rule(&self) -> ScrapeRule {
        ScrapeRule {
            body_half_height_m: self.car.config().chassis.half_extents_m[1],
            underbody_margin_m: self.approach.scrape_underbody_margin_m,
            normal_limit_rad: self.approach.scrape_normal_deg.to_radians(),
            max_normal_m_s: self.approach.scrape_max_normal_m_s,
            max_tilt_rad: self.approach.scrape_max_tilt_deg.to_radians(),
        }
    }

    /// Reports a Scrape event when a scrape starts, not on every step it lasts.
    fn report_scrape(&mut self, scrape_speed_m_s: Option<f32>) {
        self.steps_since_scrape_event = self.steps_since_scrape_event.saturating_add(1);
        let Some(normal_speed_m_s) = scrape_speed_m_s else {
            return;
        };
        let quiet_steps = (self.approach.scrape_event_gap_s * PHYSICS_HZ as f32) as u32;
        if self.steps_since_scrape_event >= quiet_steps {
            self.keep_event(SimEvent::Scrape { normal_speed_m_s });
        }
        self.steps_since_scrape_event = 0;
    }

    /// Feeds the car's pose to the piece traversal records and reports the car entering
    /// a piece too slowly to complete it (docs/contracts/traversal.md, survival.md).
    fn update_traversal(&mut self, touching: [bool; WHEEL_COUNT]) {
        let body = &self.physics.bodies[self.car.chassis];
        let sample = CarSample {
            position_m: body.translation().to_array(),
            velocity_m_s: body.linvel().to_array(),
            nose_world: (body.rotation() * Vector::X).to_array(),
            up_world: (body.rotation() * Vector::Y).to_array(),
            wheels_down: count_true(touching) as u32,
        };
        let notes = self
            .traversal
            .update(self.step_count, PHYSICS_DT_S, &sample);
        for note in notes {
            let TraversalNote::TooSlow {
                piece_id,
                entry_speed_m_s,
            } = note;
            self.keep_event(SimEvent::TooSlowFallback {
                piece: piece_id as u32,
                entry_speed_m_s,
            });
        }
    }

    /// The approach hint (`HudField` 26, docs/contracts/survival.md): the
    /// `v_complete_min_m_s` of the piece the car is driving up to when it is too slow to
    /// complete it, else 0. Read-only.
    pub fn approach_hint_m_s(&self) -> f32 {
        let body = &self.physics.bodies[self.car.chassis];
        let sample = CarSample {
            position_m: body.translation().to_array(),
            velocity_m_s: body.linvel().to_array(),
            nose_world: (body.rotation() * Vector::X).to_array(),
            up_world: (body.rotation() * Vector::Y).to_array(),
            wheels_down: 0,
        };
        self.traversal.approach_hint_m_s(&sample)
    }

    /// The records of the car's passes over the course's pieces (docs/contracts/
    /// traversal.md): the one in progress and the finished ones.
    pub fn traversal(&self) -> &TraversalTracker {
        &self.traversal
    }

    /// Acts on the course triggers the car entered this step; returns the sum of the
    /// pushes, which Rapier's car has already taken.
    fn update_triggers(&mut self) -> external::Push {
        let mut push = external::Push::default();
        if self.triggers.is_empty() {
            return push;
        }
        let centre_of_mass_m = self.physics.bodies[self.car.chassis].center_of_mass();
        for action in self.triggers.update(centre_of_mass_m.to_array()) {
            if let TriggerAction::KickPlate {
                impulse_n_s,
                angular_n_m_s,
                ..
            } = action
            {
                push.add(external::Push {
                    impulse_n_s,
                    angular_n_m_s,
                });
            }
            self.act_on_trigger(action);
        }
        push
    }

    /// Moves the respawn point, reports the finish, or applies a kick plate's push.
    fn act_on_trigger(&mut self, action: TriggerAction) {
        match action {
            TriggerAction::Checkpoint {
                number,
                respawn_position_m,
                yaw_rad,
            } => {
                self.checkpoint = World::checkpoint_at_line(respawn_position_m, yaw_rad);
                self.keep_event(SimEvent::CheckpointReached { number });
            }
            TriggerAction::Finish => {
                let time_s = self.time_s() as f32;
                self.finish_time_s = Some(time_s);
                self.keep_event(SimEvent::Finished { time_s });
            }
            TriggerAction::KickPlate {
                piece,
                impulse_n_s,
                angular_n_m_s,
            } => {
                let body = &mut self.physics.bodies[self.car.chassis];
                body.apply_impulse(Vector::from_array(impulse_n_s), true);
                body.apply_torque_impulse(Vector::from_array(angular_n_m_s), true);
                self.keep_event(SimEvent::Kicked { piece });
            }
        }
    }

    /// A respawn point on a checkpoint line: upright, at rest, facing along the line's
    /// heading. Built from the line, not the car, so a car that tumbles over a line
    /// still respawns sensibly; at rest, so a crash just past a checkpoint can never
    /// repeat itself forever (a respawn at the old speed did, into the big ramp).
    fn checkpoint_at_line(respawn_position_m: [f32; 3], yaw_rad: f32) -> Checkpoint {
        let rotation = Rotation::from_rotation_y(yaw_rad);
        Checkpoint {
            pose: Pose::new(Vector::from_array(respawn_position_m), rotation),
            linear_velocity_m_s: [0.0; 3],
            angular_velocity_rad_s: [0.0; 3],
        }
    }

    /// How many checkpoints the course has (0 on flat ground).
    pub fn checkpoint_count(&self) -> u32 {
        self.triggers.checkpoint_count()
    }

    /// How many checkpoints are behind the car.
    pub fn checkpoints_reached(&self) -> u32 {
        self.triggers.checkpoints_reached()
    }

    /// True once the car has crossed the course's finish line.
    pub fn is_finished(&self) -> bool {
        self.triggers.is_finished()
    }

    /// World time when the car crossed the finish line, in s; None before that.
    pub fn finish_time_s(&self) -> Option<f32> {
        self.finish_time_s
    }

    /// Queues one event for `drain_events`.
    fn keep_event(&mut self, event: SimEvent) {
        self.pending_events.push(event);
        self.drop_events_over_the_cap();
    }

    /// Callers that never drain (e.g. a headless benchmark) must not grow memory
    /// forever, so only the newest events are kept.
    fn drop_events_over_the_cap(&mut self) {
        if self.pending_events.len() > MAX_PENDING_EVENTS {
            let extra = self.pending_events.len() - MAX_PENDING_EVENTS;
            self.pending_events.drain(..extra);
        }
    }

    /// True if the body or roof box touches an obstacle (a car row, bump or wall).
    pub fn chassis_touching_obstacle(&self) -> bool {
        // Another engine's course has no floor of its own, so its solids are all a car
        // row zone can hold.
        if let Some(external) = self.car.external_wheels() {
            return external.body_on_solid;
        }
        is_touching_tagged(&self.physics, self.car.body_collider, OBSTACLE_USER_DATA)
            || is_touching_tagged(&self.physics, self.car.roof_collider, OBSTACLE_USER_DATA)
    }

    /// What each wheel ray saw and pushed on the last step, in wheel order (read-only,
    /// for research tools such as the speed sweep).
    pub fn wheel_diagnostics(&self) -> [WheelDiagnostics; WHEEL_COUNT] {
        wheel_diagnostics(&self.car)
    }

    /// Every point where the body or roof touches something after the last step
    /// (read-only, for research tools; after a crash it is the crash step's contacts).
    pub fn chassis_contact_points(&self) -> Vec<ChassisContactPoint> {
        chassis_contact_points(&self.physics, &self.car)
    }

    /// True if the body or roof box touches anything now (wheels are rays, not boxes).
    pub fn chassis_touching(&self) -> bool {
        if let Some(external) = self.car.external_wheels() {
            return external.body_touching;
        }
        is_touching(&self.physics, self.car.body_collider)
            || is_touching(&self.physics, self.car.roof_collider)
    }

    /// World height of the lowest point of the body and roof boxes, in m. Scenarios use
    /// it to start a tilted car clear of the ground.
    pub fn lowest_chassis_point_m(&self) -> f32 {
        let body_pose = self.physics.bodies[self.car.chassis].position();
        let mut lowest_m = f32::INFINITY;
        for handle in [self.car.body_collider, self.car.roof_collider] {
            let collider = &self.physics.colliders[handle];
            let offset = collider.position_wrt_parent().copied().unwrap_or_default();
            let aabb = collider.shape().compute_aabb(&(*body_pose * offset));
            lowest_m = lowest_m.min(aabb.mins.y);
        }
        lowest_m
    }

    /// Returns and forgets the events since the last call (SPEC §7.9).
    pub fn drain_events(&mut self) -> Vec<SimEvent> {
        std::mem::take(&mut self.pending_events)
    }

    /// How long the car's upset (knocked off balance, SPEC §7.9) has lasted, in s; None
    /// with no upset. It restarts from zero with each new upset.
    pub fn upset_elapsed_s(&self) -> Option<f32> {
        self.events.upset_elapsed_s()
    }

    /// True from a crash until the car respawns or is placed again.
    pub fn is_crashed(&self) -> bool {
        self.events.crashed()
    }

    /// True while the thruster interlock cuts the controller's throttles: the car is
    /// steady on the ground (`[thrusters.interlock]`: upright, low, not falling, barely
    /// turning). Hop and Boost feed-forward are never cut.
    pub fn thrusters_locked(&self) -> bool {
        let lock = &self.car.config().thrusters.interlock;
        let body = &self.physics.bodies[self.car.chassis];
        let steady = self.tilt_rad() <= lock.max_tilt_deg.to_radians()
            && body.angvel().length() <= lock.max_spin_rad_s
            && body.linvel().y.abs() <= lock.max_vertical_speed_m_s;
        // The height needs a ray, so it is checked last, only when the rest already hold.
        steady && height_above_ground_m(&self.physics, &self.car) <= lock.max_height_m
    }

    /// How far the nose has yawed from the latest take-off heading, as [sin, cos]
    /// (`landing::heading_error_sin_cos`): [0, 0] with no heading to keep.
    pub fn heading_error_sin_cos(&self) -> [f32; 2] {
        let body = &self.physics.bodies[self.car.chassis];
        let nose = body.rotation() * Vector::X;
        heading_error_sin_cos(self.events.take_off(), nose.to_array())
    }

    /// Angle between the car's up axis and world up: 0 level, π upside down.
    pub fn tilt_rad(&self) -> f32 {
        // libm, not std: std's acos is the platform's and differs in the last bit between
        // macOS, Linux and wasm, and the event rules compare this angle (rule 2).
        libm::acosf(self.car.up_alignment(&self.physics).clamp(-1.0, 1.0))
    }

    /// Switches to another mode's physics, e.g. Realistic ↔ Arcade. The air left
    /// carries over, limited to the new tank's capacity.
    pub fn set_mode(&mut self, mode: ModeParams) {
        let air_kg = self.tank.air_kg();
        self.mode = mode;
        self.tank.set_air_kg(air_kg, &mode);
    }

    /// The physics preset in use.
    pub fn mode(&self) -> ModeParams {
        self.mode
    }

    /// Fills the tank, e.g. when the car respawns.
    pub fn refill_tank(&mut self) {
        let capacity_kg = self.mode.tank_capacity_kg;
        self.tank.set_air_kg(capacity_kg, &self.mode);
    }

    /// Sets the air left, e.g. for training scenarios. Clamped to 0..capacity.
    pub fn set_air_kg(&mut self, air_kg: f32) {
        self.tank.set_air_kg(air_kg, &self.mode);
    }

    /// Air left in the tank.
    pub fn air_kg(&self) -> f32 {
        self.tank.air_kg()
    }

    /// True once the tank gate is below 1; never with unlimited air on the ground or above.
    /// In the constant model the tank is then below `empty_fade_fraction` (SPEC §7.5) and the HUD
    /// shows "NO AIR"; in the pressure model, which the game does not fly, it is below the
    /// regulator's pressure with gas still left.
    pub fn is_out_of_air(&self) -> bool {
        self.air_flow().gate < 1.0
    }

    /// Air left as a fraction of capacity; 1 when air is unlimited.
    pub fn air_fraction(&self) -> f32 {
        self.tank.air_fraction(&self.mode)
    }

    /// All the air used since the world was built.
    pub fn air_used_kg(&self) -> f32 {
        self.tank.air_used_kg()
    }

    /// The Hop and Boost state: timers and whether each is active.
    pub fn hop_boost(&self) -> &HopBoost {
        &self.hop_boost
    }

    /// Why a Hop would be refused right now, or `None` if it is allowed.
    pub fn hop_blocked_reason(&self) -> Option<HopBlockedReason> {
        let wheels_down = self.wheels_touching_count();
        self.hop_boost
            .hop_blocked_reason(wheels_down, self.tank.air_kg(), &self.mode)
    }

    /// How many wheels touch the ground (0..4).
    pub fn wheels_touching_count(&self) -> usize {
        count_true(self.wheels_touching())
    }

    /// What a controller sees of the car now (SPEC §8, §9.2).
    pub fn car_state(&self) -> CarState {
        CarState {
            gravity_dir_body: self.in_body_frame(Vector::new(0.0, -1.0, 0.0)),
            angular_velocity_body_rad_s: self.angular_velocity_body_rad_s(),
            linear_velocity_body_m_s: self
                .in_body_frame(self.physics.bodies[self.car.chassis].linvel()),
            height_m: height_above_ground_m(&self.physics, &self.car),
            wheel_contact: self.wheels_touching(),
            mode_thrust_scale: self.mode.thrust_scale,
            tank_gate: self.air_flow().gate,
        }
    }

    /// The tank gate and exhaust speed now (`AirTank::flow`). The chassis' height is its
    /// height above sea level: the ground is at sea level.
    fn air_flow(&self) -> NozzleFlow {
        self.tank
            .flow(&self.mode, self.altitude_m(), self.car.exhaust_speed_m_s())
    }

    fn altitude_m(&self) -> f32 {
        self.physics.bodies[self.car.chassis].translation().y
    }

    /// A world-frame vector as seen from the car's body frame (SPEC §4 axes).
    fn in_body_frame(&self, world_vector: Vector) -> [f32; 3] {
        let body = &self.physics.bodies[self.car.chassis];
        (body.rotation().inverse() * world_vector).to_array()
    }

    /// How far each wheel's spring is pushed in, 0..1, in wheel order (SPEC §9.2).
    pub fn suspension_compressions(&self) -> [f32; WHEEL_COUNT] {
        self.car.suspension_compressions(&self.physics)
    }

    /// Ground height relative to the centre of mass at each probe distance ahead along
    /// the car's horizontal heading, capped (SPEC §9.2 terrain probe; see `car_state`).
    pub fn terrain_probe_heights_m(&self) -> [f32; TERRAIN_PROBE_COUNT] {
        terrain_probe_heights_m(&self.physics, &self.car)
    }

    /// The driver's input on the latest step.
    pub fn last_input(&self) -> InputFrame {
        self.previous_input
    }

    /// The throttles the controller asked for last (0..1, nozzle order), held until
    /// it asks again.
    pub fn controller_throttles(&self) -> [f32; NOZZLE_COUNT] {
        self.controller_throttles
    }

    /// The car's mass, inertia and what each nozzle can push (for PD's allocation).
    pub fn car_model(&self) -> CarModel {
        read_car_model(&self.physics, &self.car)
    }

    /// A copy of everything that decides what the nozzles push next, for predicting a
    /// control interval (`ActuatorState::predict`). Reading it changes nothing.
    pub fn actuator_state(&self) -> ActuatorState {
        let config = self.car.config();
        let body = &self.physics.bodies[self.car.chassis];
        let centre_of_mass_m = body.mass_properties().local_mprops.local_com;
        let mut full_push_body_n = [[0.0; 3]; NOZZLE_COUNT];
        let mut lever_body_m = [[0.0; 3]; NOZZLE_COUNT];
        for (index, nozzle) in config.thrusters.nozzles.iter().enumerate() {
            full_push_body_n[index] = full_throttle_force_body_n(nozzle).to_array();
            lever_body_m[index] =
                (Vector::from_array(nozzle.position_m) - centre_of_mass_m).to_array();
        }
        let forward_speed_m_s = self.car.forward_speed_m_s(&self.physics);
        ActuatorState {
            valves: self.car.valves(),
            hop_boost: self.hop_boost,
            tank: self.tank,
            mode: self.mode,
            boost_held: self.previous_input.is_pressed(BUTTON_BOOST),
            boost_share: boost_speed_share(&config.drive, forward_speed_m_s),
            wheels_down: self.wheels_touching_count(),
            thrusters_locked: self.thrusters_locked(),
            altitude_m: self.altitude_m(),
            valve_time_constant_s: config.thrusters.valve_time_constant_s,
            exhaust_speed_m_s: config.thrusters.exhaust_speed_m_s,
            full_push_body_n,
            lever_body_m,
        }
    }

    /// True when the next `step` starts a control step: controllers run at 60 Hz, once
    /// every `PHYSICS_STEPS_PER_CONTROL_STEP` physics steps (SPEC §7.1). Every runner
    /// (game, eval, training) asks this rather than counting steps itself.
    pub fn is_control_step(&self) -> bool {
        self.step_count % PHYSICS_STEPS_PER_CONTROL_STEP as u64 == 0
    }

    /// Sets the throttles (0..1 per nozzle, in nozzle order) that the controller wants.
    /// They are held until the next call; callers set them when `is_control_step`.
    pub fn set_controller_throttles(&mut self, throttles: [f32; NOZZLE_COUNT]) {
        self.controller_throttles = throttles;
    }

    /// How open each thruster valve is now, 0..1, in nozzle order.
    pub fn effective_throttles(&self) -> [f32; NOZZLE_COUNT] {
        self.car.effective_throttles()
    }

    /// How much gas each nozzle is really blowing, 0..1, in nozzle order: the valve
    /// opening times the tank gate (SPEC §7.5), so an empty tank shows no flames even
    /// with the valves open. The renderer sizes the flames from these.
    pub fn flame_fractions(&self) -> [f32; NOZZLE_COUNT] {
        // Thin air high up lifts the gate a little past 1; a flame stays within 0..1.
        let gate = self.air_flow().gate.min(1.0);
        let mut fractions = self.car.effective_throttles();
        for fraction in &mut fractions {
            *fraction *= gate;
        }
        fractions
    }

    /// Moves the car to a new position, orientation and velocity, for tests and for
    /// training scenarios (SPEC §9.6). Velocities are in world coordinates.
    ///
    /// Fails on NaN or infinite values or a zero rotation. Otherwise it forgets any
    /// undrained events and resets the car as `move_car_to` describes; the tank is
    /// left as it is (see `refill_tank`), and so is the checkpoint (see `set_checkpoint`).
    pub fn place_car(
        &mut self,
        position_m: [f32; 3],
        rotation_xyzw: [f32; 4],
        linear_velocity_m_s: [f32; 3],
        angular_velocity_rad_s: [f32; 3],
    ) -> Result<(), PlaceCarError> {
        check_finite("position_m", &position_m)?;
        check_finite("rotation_xyzw", &rotation_xyzw)?;
        check_finite("linear_velocity_m_s", &linear_velocity_m_s)?;
        check_finite("angular_velocity_rad_s", &angular_velocity_rad_s)?;
        let [x, y, z, w] = rotation_xyzw;
        if Rotation::from_xyzw(x, y, z, w).length() < 1e-6 {
            return Err(PlaceCarError::ZeroRotation);
        }

        self.pending_events.clear();
        self.move_car_to(Checkpoint {
            pose: Pose {
                position_m,
                rotation_xyzw,
            },
            linear_velocity_m_s,
            angular_velocity_rad_s,
        });
        Ok(())
    }

    /// Clears the held controller throttles, closes every valve, ends any Hop or Boost
    /// and its cooldown, and centres the steering.
    fn reset_controls(&mut self) {
        self.controller_throttles = [0.0; NOZZLE_COUNT];
        self.hop_boost = HopBoost::default();
        self.car.reset_actuators();
    }

    /// Moves the car and resets the held controller throttles, valves, Hop/Boost,
    /// steering, wheel rays and event rules (including a crash), so nothing carries over. The tank
    /// is left as it is. Shared by `place_car` and `respawn`; the values must be finite
    /// with a non-zero rotation.
    fn move_car_to(&mut self, target: Checkpoint) {
        self.reset_controls();
        self.pending_push = external::Push::default();
        // The wheel rays were cast at the old pose; forget them so contact and
        // suspension read "not touching" until the next step casts them again.
        self.car.forget_wheel_rays();
        self.triggers.forget_car();
        self.g_load.forget_motion();
        self.events.reset();
        self.traversal.reset();
        self.steps_since_scrape_event = u32::MAX;
        self.steps_since_crash = 0;
        let body = &mut self.physics.bodies[self.car.chassis];
        body.set_position(target.pose.to_rapier(), true);
        body.set_linvel(Vector::from_array(target.linear_velocity_m_s), true);
        body.set_angvel(Vector::from_array(target.angular_velocity_rad_s), true);
        // No `detect_collisions` here: the ground never moves, so the wheel rays already
        // see it, and running Rapier's collision pass outside a step after moving a car
        // that touched a course piece broke its island bookkeeping (a panic in debug
        // builds on the next step).
    }

    /// Saves the complete state of the world as bytes: the format version, then the world.
    pub fn snapshot(&self) -> Result<Vec<u8>, SnapshotError> {
        if self.mode.pressure_air.is_some() {
            return Err(SnapshotError::PressureAir);
        }
        Ok(postcard::to_allocvec(&(SNAPSHOT_FORMAT_VERSION, self))?)
    }

    /// Replaces this world with one saved by `snapshot`. Stepping the restored world
    /// with the same inputs gives bit-identical results to the original.
    /// On any error this world is left unchanged.
    pub fn restore(&mut self, snapshot: &[u8]) -> Result<(), SnapshotError> {
        let (version, after_version): (u32, &[u8]) = postcard::take_from_bytes(snapshot)?;
        if version != SNAPSHOT_FORMAT_VERSION {
            return Err(SnapshotError::WrongVersion {
                found: version,
                expected: SNAPSHOT_FORMAT_VERSION,
            });
        }
        let (world, leftover): (World, &[u8]) = postcard::take_from_bytes(after_version)?;
        if !leftover.is_empty() {
            return Err(SnapshotError::TrailingBytes {
                extra_bytes: leftover.len(),
            });
        }
        let auto_respawn_after_steps = self.auto_respawn_after_steps;
        *self = world;
        self.auto_respawn_after_steps = auto_respawn_after_steps;
        Ok(())
    }

    /// Number of physics steps taken since the world was built.
    pub fn step_count(&self) -> u64 {
        self.step_count
    }

    /// Simulated time since the world was built.
    pub fn time_s(&self) -> f64 {
        // Divide by the exact rate; PHYSICS_DT_S is a rounded f32.
        self.step_count as f64 / PHYSICS_HZ as f64
    }

    /// The car's pose and velocities, in world coordinates.
    pub(crate) fn chassis_motion(&self) -> Checkpoint {
        Checkpoint::of_chassis(&self.physics.bodies[self.car.chassis])
    }

    /// The car's current position and orientation (its centre of mass).
    pub fn chassis_pose(&self) -> Pose {
        let body = &self.physics.bodies[self.car.chassis];
        Pose::new(body.translation(), *body.rotation())
    }

    /// Where each wheel is drawn, in wheel order FL, FR, RL, RR. Includes steering
    /// and how far each wheel has rolled, so the renderer can spin them.
    pub fn wheel_poses(&self) -> [Pose; WHEEL_COUNT] {
        self.car.wheel_poses(&self.physics)
    }

    /// Forecasts where and when the car will touch down with the default settings
    /// (`ForecastSettings::default`); see `forecast_landing_with`.
    pub fn forecast_landing(&self) -> Option<LandingForecast> {
        self.forecast_landing_with(&ForecastSettings::default())
    }

    /// Forecasts the landing from the car's current position and velocity: touchdown time
    /// and point, surface normal, usable landing length and the spread from ±speed and
    /// ±pitch samples (`crate::forecast`). None if nothing is hit within the horizon.
    /// Read-only: it never changes the world.
    pub fn forecast_landing_with(&self, settings: &ForecastSettings) -> Option<LandingForecast> {
        let body = &self.physics.bodies[self.car.chassis];
        forecast(
            &self.physics,
            &self.car,
            body.translation(),
            body.linvel(),
            settings,
        )
    }

    /// The cheap landing summary for controllers: None on the ground or crashed, else the
    /// nominal touchdown, its surface and the edges around it (`crate::forecast::LandingView`).
    /// Read-only: it never changes the world.
    pub fn landing_view(&self) -> Option<LandingView> {
        if self.is_crashed() || self.wheels_touching_count() > 0 {
            return None;
        }
        let body = &self.physics.bodies[self.car.chassis];
        let view = landing_view(
            &self.physics,
            &self.car,
            body.translation(),
            body.linvel(),
            |world_vector| self.in_body_frame(world_vector),
        );
        Some(LandingView {
            limited_air: !self.mode.unlimited_air,
            air_kg: self.tank.air_kg(),
            ..view
        })
    }

    /// The car's velocity in world coordinates.
    pub fn linear_velocity_m_s(&self) -> [f32; 3] {
        self.physics.bodies[self.car.chassis].linvel().to_array()
    }

    /// The car's angular velocity in world coordinates.
    pub fn angular_velocity_rad_s(&self) -> [f32; 3] {
        self.physics.bodies[self.car.chassis].angvel().to_array()
    }

    /// The car's angular velocity in its own body frame: [roll rate about +X,
    /// yaw rate about +Y, pitch rate about +Z] (SPEC §4 signs).
    pub fn angular_velocity_body_rad_s(&self) -> [f32; 3] {
        self.in_body_frame(self.physics.bodies[self.car.chassis].angvel())
    }

    /// Speed along the car's nose direction. Negative when rolling backwards.
    pub fn forward_speed_m_s(&self) -> f32 {
        self.car.forward_speed_m_s(&self.physics)
    }

    /// Which wheels touch the ground, in wheel order FL, FR, RL, RR.
    pub fn wheels_touching(&self) -> [bool; WHEEL_COUNT] {
        self.car.wheels_touching(&self.physics)
    }

    /// Current front-wheel angle. Positive turns left.
    pub fn steering_angle_rad(&self) -> f32 {
        self.car.steering_angle_rad()
    }
}

/// How many wheels are marked true.
fn count_true(wheels: [bool; WHEEL_COUNT]) -> usize {
    wheels.iter().filter(|wheel_down| **wheel_down).count()
}

/// The largest of the wheels' values.
fn largest(values: [f32; WHEEL_COUNT]) -> f32 {
    let mut largest = values[0];
    for value in values {
        largest = largest.max(value);
    }
    largest
}

/// Fails if any value is NaN or infinite.
fn check_finite(what: &'static str, values: &[f32]) -> Result<(), PlaceCarError> {
    if values.iter().all(|value| value.is_finite()) {
        Ok(())
    } else {
        Err(PlaceCarError::NotFinite { what })
    }
}

/// An empty physics world with the sim's gravity and step (SPEC §4).
fn new_physics() -> PhysicsWorld {
    let mut physics = PhysicsWorld::new();
    physics.gravity = gravity_vector();
    physics.integration_parameters.dt = PHYSICS_DT_S;
    physics
}

/// A large flat box whose top surface is at y = 0.
fn build_flat_ground(friction: f32) -> ColliderBuilder {
    let [half_x, half_y, half_z] = FLAT_GROUND_HALF_EXTENTS_M;
    ColliderBuilder::cuboid(half_x, half_y, half_z)
        .translation(Vector::new(0.0, -half_y, 0.0))
        .friction(friction)
}
