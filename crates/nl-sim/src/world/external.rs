//! Running the world's rules on a car that another engine moved (the MuJoCo batch in
//! `cpp/`, ADR-004). `World::begin_external_step` does what `step` does before the
//! physics, the caller steps its own engine with the returned `PhysicsCommand`, and
//! `World::finish_external_step` takes that engine's state as a `PhysicsSample` and
//! applies the same rules as after a Rapier step.
//!
//! Rapier never steps such a world. It still holds the car's pose and the course for the
//! ground queries (height, terrain probes, landing view), so removing Rapier must
//! replace those queries. A kick plate's push goes to the other engine with the next
//! step's command, and so does a Chaos knock or a shove (`outside_forces`) on its own
//! step. The other engine blows the wind itself, from the level and direction set here
//! (`World::wind_level`).

use rapier3d::prelude::*;

use crate::car::ExternalWheels;
#[cfg(test)]
use crate::diagnostics::ChassisPart;
use nl_rules::contacts::{MotionBeforeStep, sampled_body_contacts};
use nl_rules::external::{ContactPoint, PhysicsCommand, PhysicsSample};
use nl_rules::input::InputFrame;

use super::World;

impl World {
    /// Everything `step` does before the physics: reads `input` and returns what the other
    /// engine applies this step, with this step's knock and the push of a kick plate
    /// crossed on the last one. The caller must not use this on a crashed car.
    pub fn begin_external_step(&mut self, input: InputFrame) -> PhysicsCommand {
        let presses = input.newly_pressed_buttons(self.previous_input);
        self.previous_input = input;
        let knock = self.apply_driver_input(input, presses);
        let mut push = std::mem::take(&mut self.pending_push);
        push.add(knock);
        PhysicsCommand {
            throttles: self.commanded_throttles(),
            pedal: input.throttle_fraction(),
            steer: input.steer_fraction(),
            push,
        }
    }

    /// Takes the state the external engine reached and applies the rules of `step` that
    /// follow the physics. Returns the closing speed the crash rule judged, in m/s: the
    /// fastest the body or roof moved into anything on this step, scrapes left out.
    pub fn finish_external_step(&mut self, sample: &PhysicsSample) -> f32 {
        // The body and the tank are still as the step started.
        let body = &self.physics.bodies[self.car.chassis];
        let motion_before = MotionBeforeStep {
            linear_velocity_m_s: Vector::from_array(sample.linear_velocity_before_step_m_s),
            angular_velocity_rad_s: Vector::from_array(sample.angular_velocity_before_step_rad_s),
            centre_of_mass_m: body.center_of_mass() + body.rotation() * self.gas_shift_m(),
        };
        self.take_sample(sample);
        self.update_g_load(self.gas_shift_m());
        let touching_after = self.wheels_touching();
        self.pending_push = self.update_triggers();
        let scrape_rule = self.scrape_rule();
        let body_pose = self.body_pose();
        let contacts =
            sampled_body_contacts(sample.contacts(), &motion_before, &scrape_rule, &body_pose);
        self.apply_event_rules(&motion_before, touching_after, &contacts);
        self.update_traversal(touching_after);
        self.step_count += 1;
        contacts.impact_speed_m_s
    }

    /// From the dry car's centre of mass to the centre of mass now, body frame: the other
    /// engine's tank gas weighs under the pressure air model, and its velocities are of
    /// the centre of mass with the gas.
    fn gas_shift_m(&self) -> Vector {
        let Some(air) = &self.mode.pressure_air else {
            return Vector::ZERO;
        };
        let chassis = &self.car.config().chassis;
        Vector::from_array(air.centre_of_mass_shift_m(
            chassis.center_of_mass_offset_m,
            chassis.dry_mass_kg,
            self.tank.air_kg(),
        ))
    }

    /// Where the centre of mass is now, body frame, with the tank's gas.
    pub(crate) fn centre_of_mass_body_m(&self) -> Vector {
        let chassis = &self.car.config().chassis;
        Vector::from_array(chassis.center_of_mass_offset_m) + self.gas_shift_m()
    }

    /// Puts the sample's state into the car, its wheels, valves and tank.
    fn take_sample(&mut self, sample: &PhysicsSample) {
        let [x, y, z, w] = sample.rotation_xyzw;
        // Not normalised again: the engine's quaternion is kept bit for bit.
        let pose = Pose3::from_parts(
            Vector::from_array(sample.position_m),
            Rotation::from_xyzw(x, y, z, w),
        );
        let body = &mut self.physics.bodies[self.car.chassis];
        body.set_position(pose, true);
        body.set_linvel(Vector::from_array(sample.linear_velocity_m_s), true);
        body.set_angvel(Vector::from_array(sample.angular_velocity_rad_s), true);
        self.car.set_external_wheels(ExternalWheels {
            touching: sample.wheel_contact,
            compression_m: sample.suspension_m,
            body_touching: sample.contacts().iter().any(ContactPoint::is_touching),
            body_on_solid: sample
                .contacts()
                .iter()
                .any(|contact| contact.solid && contact.is_touching()),
        });
        self.car.set_valve_openings(sample.valve_openings);
        self.tank
            .restore(sample.air_kg, sample.air_used_kg, sample.tank_idle_s);
    }

    /// The car after a Rapier step as the sample another engine would give, for the test
    /// that both paths agree.
    #[cfg(test)]
    pub(crate) fn physics_sample(&self) -> PhysicsSample {
        let body = &self.physics.bodies[self.car.chassis];
        let rotation = body.rotation();
        let (air_kg, air_used_kg, tank_idle_s) = self.tank.stored();
        let before = self.motion_before_last_step.expect("the world has stepped");
        let mut sample = PhysicsSample {
            position_m: body.translation().to_array(),
            rotation_xyzw: [rotation.x, rotation.y, rotation.z, rotation.w],
            linear_velocity_m_s: body.linvel().to_array(),
            angular_velocity_rad_s: body.angvel().to_array(),
            linear_velocity_before_step_m_s: before.linear_velocity_m_s.to_array(),
            angular_velocity_before_step_rad_s: before.angular_velocity_rad_s.to_array(),
            wheel_contact: self.wheels_touching(),
            suspension_m: self.car.compression_lengths_m(),
            valve_openings: self.car.effective_throttles(),
            air_kg,
            air_used_kg,
            tank_idle_s,
            ..PhysicsSample::default()
        };
        // Only touching points are listed, so their distance is zero. Rapier says whether
        // the car touches an obstacle, not which point does.
        let solid = self.chassis_touching_obstacle();
        for point in self.chassis_contact_points() {
            sample.contacts[sample.contact_count] = ContactPoint {
                position_m: point.point_m,
                distance_m: 0.0,
                roof: point.part == ChassisPart::Roof,
                normal: [0.0, -1.0, 0.0],
                solid,
            };
            sample.contact_count += 1;
        }
        sample
    }
}
