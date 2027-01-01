//! Measures whether practice gives a real gain (docs/contracts/play-moments.md), and
//! writes `results/practice_gain.json`.
//!
//!   cargo run --release -p nl-practice --example practice_gain
//!
//! A long run can be split into short ones, one player at a time (`--first-player 2
//! --players 1`): runs already in the output file from the same commit, policy and budget
//! are kept.
//!
//! Each "player" is a seed: their own crashes (the first 5, 10, 20 and 50) are practised
//! for a fixed number of episodes. The version they end up with is then scored on crashes
//! no player had and on ordinary starts, none of which took part in any decision.
//! `--dev` uses other seeds, for choosing settings without looking at the final ones;
//! `--out <file>`, `--players <n>`, `--episodes <n>`, `--threads <n>` and
//! `--sizes <n,n>` change the rest. All three search methods are run.

mod crashes;
mod report;

use std::error::Error;
use std::sync::Arc;
use std::time::Instant;

use nl_control::config::DEFAULT_CONTROLLERS_TOML;
use nl_control::moment::fly_to_end;
use nl_control::{ControllerChoices, ControllerKind};
use nl_policy::Policy;
use nl_practice::{Method, Practice, PracticeProgress};
use nl_rules::course::CourseSpec;
use nl_rules::modes::{DEFAULT_MODES_TOML, ModesConfig};
use nl_rules::play_moment::{MomentCourse, PlayMoment};
use nl_rules::randomization::EpisodeVariation;
use nl_rules::scenarios::{DEFAULT_SCENARIOS_TOML, ScenariosConfig, Stage};
use nl_rules::vehicle_config::{DEFAULT_VEHICLE_TOML, VehicleConfig};
use nl_sim::episode::Episode;
use serde::Serialize;

use crate::crashes::CrashSource;

const SHIPPED: &str = include_str!("../../../../models/policy.json");
/// The search methods compared, the default first.
const METHODS: [Method; 3] = [Method::LastLayer, Method::Biases, Method::RepeatWhatWorked];
/// Crashes no player practises on, and ordinary starts per stage, for the final score.
const UNSEEN_MOMENTS: usize = 500;
const ORDINARY_STARTS: u64 = 1000;
/// Flight numbers the crashes are drawn from: far apart, so no two sets share a flight.
const PLAYER_FLIGHTS: u64 = 10_000_000;
const UNSEEN_FLIGHTS: u64 = 20_000_000;
/// Added to both for `--dev`.
const DEV_FLIGHTS: u64 = 500_000_000;

/// What the command line asked for.
struct Args {
    dev: bool,
    out: String,
    first_player: u64,
    players: u64,
    episodes: usize,
    threads: usize,
    /// How many crashes a player has when they are scored.
    sizes: Vec<usize>,
}

/// One start of the final score, with how the shipped policy flies it.
struct Exam {
    start: Start,
    shipped: bool,
    ai_had_nozzles: bool,
}

enum Start {
    Moment(Box<PlayMoment>),
    Ordinary(Stage, u64),
}

/// Saves out of a number of cases, by the shipped policy and by the practised one.
#[derive(Debug, Clone, Copy, Serialize)]
struct Score {
    cases: usize,
    before: usize,
    after: usize,
}

/// One player at one number of crashes.
#[derive(Serialize)]
struct Run {
    method: Method,
    player: u64,
    crashes: usize,
    episodes: usize,
    wall_s: f32,
    /// What the player is shown; its held-out cases took part in choosing when to accept.
    progress: PracticeProgress,
    /// Crashes nobody practised: the measure of real gain.
    unseen: Score,
    ordinary_a: Score,
    ordinary_f: Score,
}

/// One practice to run: a method, a player and the crashes they have.
struct Job {
    method: Method,
    player: u64,
    moments: Vec<PlayMoment>,
}

/// Everything the final score needs, shared by the threads.
struct Judge {
    source: CrashSource,
    choices: ControllerChoices,
    unseen: Vec<Exam>,
    ordinary_a: Vec<Exam>,
    ordinary_f: Vec<Exam>,
}

impl Judge {
    fn new(source: CrashSource, unseen_flights: u64) -> Result<Judge, Box<dyn Error>> {
        let choices = ControllerChoices::from_configs(
            &source.vehicle,
            source.modes.realistic,
            DEFAULT_CONTROLLERS_TOML,
            Some(SHIPPED),
        )?;
        let mut hybrid = ControllerKind::from_name("hybrid", &choices)?;
        let moments = source.crashes(&mut hybrid, unseen_flights, UNSEEN_MOMENTS)?;
        let mut judge = Judge {
            source,
            choices,
            unseen: Vec::new(),
            ordinary_a: Vec::new(),
            ordinary_f: Vec::new(),
        };
        let unseen = moments
            .into_iter()
            .map(|moment| Start::Moment(Box::new(moment)));
        judge.unseen = judge.shipped_exams(unseen)?;
        let stage_a = (0..ORDINARY_STARTS).map(|seed| Start::Ordinary(Stage::A, seed));
        judge.ordinary_a = judge.shipped_exams(stage_a)?;
        let stage_f = (0..ORDINARY_STARTS).map(|seed| Start::Ordinary(Stage::F, seed));
        judge.ordinary_f = judge.shipped_exams(stage_f)?;
        Ok(judge)
    }

    fn shipped_exams(
        &self,
        starts: impl Iterator<Item = Start>,
    ) -> Result<Vec<Exam>, Box<dyn Error>> {
        let mut exams = Vec::new();
        for start in starts {
            let mut hybrid = ControllerKind::from_name("hybrid", &self.choices)?;
            let (landed, ai_had_nozzles) = self.fly(&start, &mut hybrid)?;
            exams.push(Exam {
                start,
                shipped: landed,
                ai_had_nozzles,
            });
        }
        Ok(exams)
    }

    fn fly(
        &self,
        start: &Start,
        hybrid: &mut ControllerKind,
    ) -> Result<(bool, bool), Box<dyn Error>> {
        let source = &self.source;
        let (episode, seed) = match start {
            Start::Moment(moment) => {
                let episode = Episode::start_from_moment(
                    &source.vehicle,
                    &source.modes,
                    &source.scenarios,
                    moment,
                )?;
                (episode, moment.seed())
            }
            Start::Ordinary(stage, seed) => {
                let plain = EpisodeVariation::none(&source.vehicle, source.modes.realistic);
                let episode = Episode::start(&plain, &source.scenarios, *stage, *seed)?;
                (episode, *seed)
            }
        };
        let flight = fly_to_end(episode, seed, hybrid);
        Ok((flight.landed, flight.ai_had_nozzles))
    }

    /// The saves of `policy` next to the shipped policy's. A start the AI never flies
    /// goes the same way for every policy.
    fn score(&self, exams: &[Exam], policy: &Arc<Policy>) -> Result<Score, Box<dyn Error>> {
        let mut choices = self.choices.clone();
        let changed = choices.policy.as_ref() != Some(policy);
        choices.policy = Some(Arc::clone(policy));
        let mut score = Score {
            cases: exams.len(),
            before: 0,
            after: 0,
        };
        for exam in exams {
            score.before += usize::from(exam.shipped);
            let after = if exam.ai_had_nozzles && changed {
                let mut hybrid = ControllerKind::from_name("hybrid", &choices)?;
                self.fly(&exam.start, &mut hybrid)?.0
            } else {
                exam.shipped
            };
            score.after += usize::from(after);
        }
        Ok(score)
    }

    /// One player practising their first `crashes` moments, then the final score.
    fn run(&self, job: &Job, episodes: usize) -> Result<Run, Box<dyn Error>> {
        let started = Instant::now();
        let mut practice = Practice::new(SHIPPED, SHIPPED, job.player)?;
        practice.set_method(job.method);
        for moment in &job.moments {
            practice.add_moment(&moment.to_json())?;
        }
        let mut current = SHIPPED.to_string();
        while practice.episodes_flown() < episodes && practice.step()? {
            if let Some(policy) = practice.take_policy() {
                current = policy;
            }
        }
        let wall_s = started.elapsed().as_secs_f32();
        let policy = Arc::new(Policy::from_json(&current)?);
        Ok(Run {
            method: job.method,
            player: job.player,
            crashes: job.moments.len(),
            episodes: practice.episodes_flown(),
            wall_s,
            progress: practice.progress(),
            unseen: self.score(&self.unseen, &policy)?,
            ordinary_a: self.score(&self.ordinary_a, &policy)?,
            ordinary_f: self.score(&self.ordinary_f, &policy)?,
        })
    }
}

fn main() -> Result<(), Box<dyn Error>> {
    let args = parse_args()?;
    let started = Instant::now();
    let base = if args.dev { DEV_FLIGHTS } else { 0 };
    let judge = Judge::new(crash_source()?, base + UNSEEN_FLIGHTS)?;
    let jobs = player_jobs(&judge, &args, base)?;
    let runs = run_jobs(&judge, &jobs, &args)?;
    report::write(&args, &judge, &runs, started.elapsed().as_secs_f32())
}

fn crash_source() -> Result<CrashSource, Box<dyn Error>> {
    let course = MomentCourse::Playground
        .course_spec()?
        .ok_or("the playground has no course file")?;
    Ok(CrashSource {
        vehicle: VehicleConfig::from_toml_str(DEFAULT_VEHICLE_TOML)?,
        modes: ModesConfig::from_toml_str(DEFAULT_MODES_TOML)?,
        scenarios: ScenariosConfig::from_toml_str(DEFAULT_SCENARIOS_TOML)?,
        course: CourseSpec::clone(&course),
    })
}

/// Each method, player and size, largest first so the threads finish together.
fn player_jobs(judge: &Judge, args: &Args, base: u64) -> Result<Vec<Job>, Box<dyn Error>> {
    let mut jobs = Vec::new();
    let most = args.sizes.iter().copied().max().unwrap_or(0);
    for player in args.first_player..args.first_player + args.players {
        let mut hybrid = ControllerKind::from_name("hybrid", &judge.choices)?;
        let first = base + PLAYER_FLIGHTS + player * PLAYER_FLIGHTS / 10;
        let moments = judge.source.crashes(&mut hybrid, first, most)?;
        for method in METHODS {
            for &size in &args.sizes {
                jobs.push(Job {
                    method,
                    player,
                    moments: moments[..size].to_vec(),
                });
            }
        }
    }
    jobs.sort_by_key(|job| std::cmp::Reverse(job.moments.len()));
    Ok(jobs)
}

fn run_jobs(judge: &Judge, jobs: &[Job], args: &Args) -> Result<Vec<Run>, Box<dyn Error>> {
    let next = std::sync::atomic::AtomicUsize::new(0);
    let runs = std::sync::Mutex::new(Vec::new());
    std::thread::scope(|scope| {
        for _ in 0..args.threads {
            scope.spawn(|| {
                let order = std::sync::atomic::Ordering::Relaxed;
                while let Some(job) = jobs.get(next.fetch_add(1, order)) {
                    match judge.run(job, args.episodes) {
                        Ok(run) => {
                            if let Ok(mut runs) = runs.lock() {
                                runs.push(run);
                            }
                        }
                        Err(error) => eprintln!("player {}: {error}", job.player),
                    }
                }
            });
        }
    });
    let mut runs = runs.into_inner().map_err(|_| "a thread panicked")?;
    if runs.len() != jobs.len() {
        return Err("a run failed".into());
    }
    runs.sort_by_key(|run| (run.method as u8, run.crashes, run.player));
    Ok(runs)
}

fn parse_args() -> Result<Args, Box<dyn Error>> {
    let mut args = Args {
        dev: false,
        out: "results/practice_gain.json".to_string(),
        first_player: 0,
        players: 5,
        episodes: 4000,
        threads: 3,
        sizes: vec![5, 10, 20, 50],
    };
    let mut words = std::env::args().skip(1);
    while let Some(name) = words.next() {
        if name == "--dev" {
            args.dev = true;
            continue;
        }
        let value = words.next().ok_or(format!("{name} needs a value"))?;
        match name.as_str() {
            "--out" => args.out = value,
            "--first-player" => args.first_player = value.parse()?,
            "--players" => args.players = value.parse()?,
            "--episodes" => args.episodes = value.parse()?,
            "--threads" => args.threads = value.parse()?,
            "--sizes" => {
                args.sizes = value.split(',').map(str::parse).collect::<Result<_, _>>()?;
            }
            other => return Err(format!("unknown option {other}").into()),
        }
    }
    Ok(args)
}
