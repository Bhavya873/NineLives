use super::*;
use crate::vehicle_config::DEFAULT_VEHICLE_TOML;

const TIME_S: [f32; 2] = [0.5, 6.0];

fn config(strength: f32) -> OutsideForcesConfig {
    OutsideForcesConfig {
        strength,
        wind: true,
        shoves: true,
        touchdown_lead_s: 0.2,
    }
}

fn car() -> VehicleConfig {
    VehicleConfig::from_toml_str(DEFAULT_VEHICLE_TOML).expect("vehicle.toml")
}

fn draw_shoves(strength: f32, seed: u64) -> Shoves {
    Shoves::draw(&config(strength), &car(), TIME_S, seed)
}

fn length(v: [f32; 3]) -> f32 {
    Vector::from_array(v).length()
}

fn close(a: [f32; 3], b: [f32; 3]) -> bool {
    a.iter().zip(b).all(|(a, b)| (a - b).abs() < 1e-2)
}

#[test]
fn a_push_off_the_centre_turns_the_car_by_its_moment() {
    // 1,000 N·s to the right, 2.1 m ahead of the centre of mass: the nose goes right,
    // which is a turn about -Y of 2.1 x 1,000 N·m·s.
    let push = push_at(
        Vector::new(2.1, 0.0, 0.0),
        Vector::new(0.0, 0.0, 1000.0),
        3000.0,
    );

    assert_eq!(push.impulse_n_s, [0.0, 0.0, 1000.0]);
    assert!(close(push.angular_n_m_s, [0.0, -2100.0, 0.0]), "{push:?}");
}

#[test]
fn a_shove_turns_the_car_about_the_centre_of_mass_it_has_when_it_lands() {
    let shove = Shove {
        trigger: Trigger::AtStep(0),
        point_m: Vector::new(2.1, 0.0, 0.0),
        impulse_n_s: Vector::new(0.0, 0.0, 1000.0),
        angular_limit_n_m_s: 3000.0,
    };
    let mut shoves = Shoves {
        pending: vec![shove],
    };
    let moment = Moment {
        centre_of_mass_m: Vector::new(-0.1, 0.0, 0.0),
        ..flying(0, 0.0)
    };

    let push = shoves.take_due(moment, || None).expect("due");

    assert!(close(push.angular_n_m_s, [0.0, -2200.0, 0.0]), "{push:?}");
}

#[test]
fn a_push_that_would_twist_too_hard_shrinks_whole() {
    let push = push_at(
        Vector::new(2.1, 0.0, 0.0),
        Vector::new(0.0, 0.0, 1000.0),
        1050.0,
    );

    assert!(close(push.impulse_n_s, [0.0, 0.0, 500.0]), "{push:?}");
    assert!(close(push.angular_n_m_s, [0.0, -1050.0, 0.0]), "{push:?}");
}

#[test]
fn shoves_stay_within_the_chaos_sizes_and_scale_straight_with_the_strength() {
    let chaos = car().chaos;
    let mut largest_n_s = 0.0_f32;
    for seed in 0..500 {
        let full = draw_shoves(1.0, seed).pending;
        let half = draw_shoves(0.5, seed).pending;
        assert_eq!(full.len(), 3);
        for (full, half) in full.iter().zip(&half) {
            assert_eq!(full.trigger, half.trigger, "seed {seed}");
            let (full, half) = (full.push(Vector::ZERO), half.push(Vector::ZERO));
            let impulse = length(full.impulse_n_s);
            let angular = length(full.angular_n_m_s);
            assert!(impulse <= chaos.max_linear_impulse_n_s * 1.0001);
            assert!(angular <= chaos.max_angular_impulse_n_m_s * 1.0001);
            assert!(close(half.impulse_n_s, full.impulse_n_s.map(|v| 0.5 * v)));
            assert!(close(
                half.angular_n_m_s,
                full.angular_n_m_s.map(|v| 0.5 * v)
            ));
            largest_n_s = largest_n_s.max(impulse);
        }
    }
    assert!(largest_n_s > 0.5 * chaos.max_linear_impulse_n_s);
}

#[test]
fn a_shove_lands_on_a_face_of_the_body_and_pushes_into_it() {
    let half_m = car().chassis.half_extents_m;
    let mut rng = stream_rng(3, SHOVE_RNG_STREAM);
    let mut faces = std::collections::BTreeSet::new();
    for _ in 0..600 {
        let (point, outward) = draw_box_point(&mut rng, half_m);
        let point = point.to_array();
        assert!(point.iter().zip(half_m).all(|(p, h)| p.abs() <= h));
        let axis = outward.to_array().iter().position(|n| *n != 0.0).unwrap();
        assert_eq!(point[axis], outward.to_array()[axis] * half_m[axis]);
        faces.insert((axis, point[axis] > 0.0));
    }
    assert_eq!(faces.len(), 6);
}

#[test]
fn an_episodes_shoves_have_the_timed_flip_and_touchdown_triggers_in_range() {
    let events = car().events;
    for seed in 0..200 {
        let [timed, flip, touchdown] = draw_shoves(1.0, seed).pending[..] else {
            panic!("three shoves");
        };
        let Trigger::AtStep(step) = timed.trigger else {
            panic!("{timed:?}");
        };
        assert!((60..=720).contains(&step), "{step}");
        let Trigger::InFlip(tilt_rad) = flip.trigger else {
            panic!("{flip:?}");
        };
        let tilt_deg = tilt_rad.to_degrees();
        assert!(tilt_deg >= events.upset_tilt_deg - 0.01);
        assert!(tilt_deg <= events.upside_down_tilt_deg + 0.01);
        let Trigger::BeforeTouchdown(lead_s) = touchdown.trigger else {
            panic!("{touchdown:?}");
        };
        assert!((0.0..=0.2).contains(&lead_s), "{lead_s}");
    }
}

/// Three shoves with known triggers, their impulses 1, 2 and 4 N·s.
fn scripted_shoves() -> Shoves {
    let shove = |trigger, size| Shove {
        trigger,
        point_m: Vector::ZERO,
        impulse_n_s: Vector::new(size, 0.0, 0.0),
        angular_limit_n_m_s: 0.0,
    };
    Shoves {
        pending: vec![
            shove(Trigger::AtStep(10), 1.0),
            shove(Trigger::InFlip(1.5), 2.0),
            shove(Trigger::BeforeTouchdown(0.1), 4.0),
        ],
    }
}

/// An airborne, level moment before the timed shove, with a landing that counts.
fn flying(step: u64, tilt_rad: f32) -> Moment {
    Moment {
        step,
        airborne: true,
        tilt_rad,
        landing_counts: true,
        centre_of_mass_m: Vector::ZERO,
    }
}

fn taken(shoves: &mut Shoves, moment: Moment, touchdown_in_s: Option<f32>) -> Option<f32> {
    let push = shoves.take_due(moment, || touchdown_in_s);
    push.map(|push| push.impulse_n_s[0])
}

#[test]
fn each_shove_lands_once_when_its_moment_comes() {
    let mut shoves = scripted_shoves();

    assert_eq!(taken(&mut shoves, flying(9, 1.0), Some(0.5)), None);
    assert_eq!(taken(&mut shoves, flying(10, 1.0), Some(0.5)), Some(1.0));
    assert_eq!(taken(&mut shoves, flying(11, 1.6), Some(0.5)), Some(2.0));
    assert_eq!(taken(&mut shoves, flying(12, 1.6), Some(0.1)), Some(4.0));
    assert_eq!(taken(&mut shoves, flying(13, 1.6), Some(0.05)), None);
}

#[test]
fn flip_and_touchdown_shoves_need_the_car_in_the_air() {
    let mut shoves = scripted_shoves();
    let grounded = Moment {
        airborne: false,
        ..flying(0, 3.0)
    };

    assert_eq!(taken(&mut shoves, grounded, Some(0.0)), None);
}

#[test]
fn a_touchdown_shove_waits_for_a_contact_that_counts_as_a_landing() {
    let mut shoves = scripted_shoves();
    let start_drop = Moment {
        landing_counts: false,
        ..flying(0, 0.0)
    };

    assert_eq!(taken(&mut shoves, start_drop, Some(0.05)), None);
    assert_eq!(taken(&mut shoves, flying(1, 0.0), None), None);
    assert_eq!(taken(&mut shoves, flying(2, 0.0), Some(0.05)), Some(4.0));
}

#[test]
fn shoves_due_on_one_step_are_added_together() {
    let mut shoves = scripted_shoves();

    assert_eq!(taken(&mut shoves, flying(10, 1.6), Some(0.0)), Some(7.0));
}

#[test]
fn the_wind_blows_every_way_and_the_switches_and_strength_leave_its_direction() {
    let mut quarters = [0; 4];
    for seed in 0..400 {
        let full = config(1.0).wind_draw(seed);
        let weak = config(0.25).wind_draw(seed);
        assert_eq!(full.direction_yaw_rad, weak.direction_yaw_rad);
        assert_eq!((full.strength, weak.strength), (1.0, 0.25));
        let calm = OutsideForcesConfig {
            wind: false,
            ..config(1.0)
        };
        assert_eq!(calm.wind_draw(seed), WindDraw::CALM);
        quarters[(full.direction_yaw_rad / std::f32::consts::FRAC_PI_2) as usize] += 1;
    }
    assert!(quarters.iter().all(|&count| count > 60), "{quarters:?}");
}

#[test]
fn only_a_strength_above_0_acts() {
    assert!(!config(0.0).acts());
    assert!(config(0.1).acts());
    let off = OutsideForcesConfig {
        wind: false,
        shoves: false,
        ..config(1.0)
    };
    assert!(off.acts());
}

#[test]
fn a_bad_strength_or_lead_is_named() {
    for strength in [-0.1, 1.5, f32::NAN, f32::INFINITY] {
        let (field, ..) = config(strength).first_bad_field().expect("bad");
        assert_eq!(field, "outside_forces.strength");
    }
    for touchdown_lead_s in [0.0, -1.0, f32::NAN] {
        let bad = OutsideForcesConfig {
            touchdown_lead_s,
            ..config(0.5)
        };
        let (field, ..) = bad.first_bad_field().expect("bad");
        assert_eq!(field, "outside_forces.touchdown_lead_s");
    }
    assert_eq!(config(0.0).first_bad_field(), None);
    assert_eq!(config(1.0).first_bad_field(), None);
}
