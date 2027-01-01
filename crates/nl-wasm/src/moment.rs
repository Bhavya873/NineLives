//! Play moments in the browser (docs/contracts/play-moments.md): the game notes where the
//! car was when it was knocked off balance and hands that moment to the page if the upset
//! ends in a crash. The type and its checks are `nl_sim::play_moment`.

use nl_rules::course::CourseSpec;
use nl_rules::course_gen::DEFAULT_PIECES_JSON;
use nl_rules::play_moment::{MomentCourse, MomentMode, PlayMoment};
use nl_rules::provenance::{DEFAULT_APPROACH_TOML, default_physics_hash, physics_hash};
use nl_rules::wind::WindLevel;
use nl_sim::play_moment::moment_of_world;
use nl_sim::world::World;
use wasm_bindgen::prelude::*;

/// The id (16 hex digits) of the play moment in `json`, the same for the same moment
/// however it is written. Throws, naming the field, if the moment is refused.
#[wasm_bindgen]
pub fn moment_id(json: &str) -> Result<String, JsError> {
    Ok(PlayMoment::from_json(json)?.id())
}

/// The course a moment names when the game loads `course`; None for any other course.
pub(crate) fn course_of(course: &CourseSpec) -> Option<MomentCourse> {
    let playground = MomentCourse::Playground.course_spec().ok().flatten()?;
    (*course == playground).then_some(MomentCourse::Playground)
}

/// Keeps the moment of the upset in progress, then of the crash it ended in.
pub(crate) struct MomentRecorder {
    /// The course the world was built on; None when a moment could not name it.
    course: Option<MomentCourse>,
    /// The game runs this build's physics, so its moments may carry its hash.
    same_physics: bool,
    upset: Option<PlayMoment>,
    crash: Option<PlayMoment>,
}

impl MomentRecorder {
    /// A recorder for a game on flat ground built from these config texts.
    pub(crate) fn new(vehicle_toml: &str, modes_toml: &str) -> MomentRecorder {
        let game_hash = physics_hash(
            vehicle_toml,
            modes_toml,
            DEFAULT_PIECES_JSON,
            DEFAULT_APPROACH_TOML,
        );
        MomentRecorder {
            course: Some(MomentCourse::Flat),
            same_physics: game_hash == default_physics_hash(),
            upset: None,
            crash: None,
        }
    }

    /// Looks at `world` after one step. `upset_before_s` and `was_crashed` are how it was
    /// before the step; `mode` and `wind_level` are what a moment captured now would name.
    pub(crate) fn after_step(
        &mut self,
        world: &World,
        upset_before_s: Option<f32>,
        was_crashed: bool,
        mode: Option<MomentMode>,
        wind_level: WindLevel,
    ) {
        if world.is_crashed() {
            if let Some(moment) = self.upset.take() {
                self.crash = Some(moment);
            }
            return;
        }
        if was_crashed {
            // Respawned: whatever was kept belongs to the last life.
            self.forget();
            return;
        }
        let Some(upset_s) = world.upset_elapsed_s() else {
            self.upset = None;
            return;
        };
        // A shorter time than before means a new upset began on this step.
        if upset_before_s.is_none_or(|before_s| upset_s < before_s) {
            self.upset = self.capture(world, mode, wind_level);
        }
    }

    /// The crash's moment, once.
    pub(crate) fn take_crash(&mut self) -> Option<PlayMoment> {
        self.crash.take()
    }

    /// Drops both moments, when the car is moved or the rules change under it.
    pub(crate) fn forget(&mut self) {
        self.upset = None;
        self.crash = None;
    }

    /// Notes the course of a new world and drops both moments.
    pub(crate) fn set_course(&mut self, course: Option<MomentCourse>) {
        self.course = course;
        self.forget();
    }

    fn capture(
        &self,
        world: &World,
        mode: Option<MomentMode>,
        wind_level: WindLevel,
    ) -> Option<PlayMoment> {
        if !self.same_physics {
            return None;
        }
        // A car outside what a moment may hold (e.g. impossibly fast) gives none.
        moment_of_world(world, self.course?, mode?, wind_level).ok()
    }
}

#[cfg(test)]
mod tests {
    // Test helpers may panic on bad setup; that is a test failure, not a library bug.
    #![allow(clippy::unwrap_used)]
    use nl_control::config::DEFAULT_CONTROLLERS_TOML;
    use nl_rules::input::BUTTON_RESET;
    use nl_rules::modes::DEFAULT_MODES_TOML;
    use nl_rules::vehicle_config::DEFAULT_VEHICLE_TOML;

    use super::*;
    use crate::Game;

    const PLAYGROUND_JSON: &str = include_str!("../../../courses/playground.json");
    const NO_INPUT: [u8; 4] = [0; 4];
    /// Nose along +X, rolled 120 degrees, so the car is upset at once and lands on its roof.
    const ROLLED: [f32; 4] = [0.866_025_4, 0.0, 0.0, 0.5];
    const LEVEL: [f32; 4] = [0.0, 0.0, 0.0, 1.0];

    fn game() -> Game {
        let mut game = Game::new(
            DEFAULT_VEHICLE_TOML,
            DEFAULT_MODES_TOML,
            DEFAULT_CONTROLLERS_TOML,
            0,
        )
        .unwrap();
        game.set_controller("off").unwrap();
        game
    }

    /// Lets the car go rolled over, 8 m up, moving along +X.
    fn throw(game: &mut Game) {
        game.world
            .place_car([0.0, 8.0, 0.0], ROLLED, [5.0, 0.0, 0.0], [0.0; 3])
            .unwrap();
    }

    fn tick_until_crashed(game: &mut Game) {
        for _ in 0..600 {
            game.tick(&NO_INPUT).unwrap();
            if game.is_crashed() {
                return;
            }
        }
        panic!("the car never crashed");
    }

    #[test]
    fn a_crash_after_an_upset_gives_the_moment_the_car_was_knocked_off_balance() {
        let mut game = game();
        game.set_mode("arcade").unwrap();
        throw(&mut game);
        game.tick(&NO_INPUT).unwrap();
        let knocked_m = game.world.chassis_pose().position_m;

        tick_until_crashed(&mut game);
        let moment = PlayMoment::from_json(&game.take_crash_moment().unwrap()).unwrap();

        assert_eq!(moment.course, MomentCourse::Flat);
        assert_eq!(moment.mode, MomentMode::Arcade);
        assert_eq!(moment.wind.level, WindLevel::Off);
        assert_eq!(moment.position_m, knocked_m);
        // 5 m/s along +X at the throw, less one step of drag.
        assert!((moment.velocity_m_s[0] - 5.0).abs() < 0.1, "{moment:?}");
        assert_eq!(moment.air_kg, game.world.mode().tank_capacity_kg);
        assert!(game.take_crash_moment().is_none(), "given once");
    }

    #[test]
    fn a_crash_on_the_playground_names_it() {
        let mut game = game();
        game.load_course(PLAYGROUND_JSON).unwrap();
        throw(&mut game);

        tick_until_crashed(&mut game);
        let moment = PlayMoment::from_json(&game.take_crash_moment().unwrap()).unwrap();

        assert_eq!(moment.course, MomentCourse::Playground);
    }

    #[test]
    fn a_crash_with_no_upset_gives_no_moment() {
        let mut game = game();
        game.world
            .place_car([0.0, 1.5, 0.0], LEVEL, [0.0, -30.0, 0.0], [0.0; 3])
            .unwrap();

        tick_until_crashed(&mut game);

        assert!(game.take_crash_moment().is_none());
    }

    #[test]
    fn an_untaken_moment_is_dropped_when_the_car_or_the_rules_change() {
        let changes: [fn(&mut Game); 5] = [
            |game| {
                game.tick(&[0, 0, BUTTON_RESET as u8, 0]).unwrap();
            },
            |game| game.set_mode("arcade").unwrap(),
            |game| game.load_flat_ground(),
            |game| game.drop_test(3).unwrap(),
            |game| {
                let saved = game.snapshot().unwrap();
                game.restore(&saved).unwrap();
            },
        ];
        for change in changes {
            let mut game = game();
            throw(&mut game);
            tick_until_crashed(&mut game);

            change(&mut game);

            assert!(game.take_crash_moment().is_none());
        }
    }

    #[test]
    fn a_game_on_another_course_or_other_physics_gives_no_moment() {
        let gauntlet = include_str!("../../../courses/gauntlet.json");
        let heavier = DEFAULT_VEHICLE_TOML.replacen('\n', "\n\n", 1);
        let mut on_gauntlet = game();
        on_gauntlet.load_course(gauntlet).unwrap();
        let mut other_configs =
            Game::new(&heavier, DEFAULT_MODES_TOML, DEFAULT_CONTROLLERS_TOML, 0).unwrap();
        other_configs.set_controller("off").unwrap();

        for mut game in [on_gauntlet, other_configs] {
            throw(&mut game);
            tick_until_crashed(&mut game);

            assert!(game.take_crash_moment().is_none());
        }
    }
}
