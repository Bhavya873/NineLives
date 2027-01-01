//! The two questions the rules ask about the ground. Whoever moves the car answers them
//! (Rapier in `nl-sim`), and never counts the car itself. Both cast straight down (world
//! -Y); a start already inside a solid is at distance 0.

use crate::math::Vector;

/// What is straight below a point.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SurfaceBelow {
    /// How far down it is, in m.
    pub distance_m: f32,
    /// Its outward unit normal, world frame.
    pub normal: Vector,
    /// It is an obstacle to jump (a car row, bump or wall), not a floor or ramp.
    pub on_obstacle: bool,
}

/// The ground and course as the rules see them.
pub trait Ground {
    /// How far below `start_m` the nearest thing is, looking at most `max_m`.
    fn distance_down_m(&self, start_m: Vector, max_m: f32) -> Option<f32>;

    /// The nearest surface below `start_m`, looking at most `max_m`.
    fn surface_below(&self, start_m: Vector, max_m: f32) -> Option<SurfaceBelow>;
}

#[cfg(test)]
pub mod testing {
    use super::*;

    /// Flat ground at y = 0, with nothing past `edge_x_m`.
    pub struct Ledge {
        pub edge_x_m: f32,
    }

    impl Ground for Ledge {
        fn distance_down_m(&self, start_m: Vector, max_m: f32) -> Option<f32> {
            let distance_m = start_m.y.max(0.0);
            (start_m.x <= self.edge_x_m && distance_m <= max_m).then_some(distance_m)
        }

        fn surface_below(&self, start_m: Vector, max_m: f32) -> Option<SurfaceBelow> {
            self.distance_down_m(start_m, max_m)
                .map(|distance_m| SurfaceBelow {
                    distance_m,
                    normal: Vector::Y,
                    on_obstacle: false,
                })
        }
    }
}
