// What the car must conserve, against hand calculations: angular momentum, the momentum a
// thruster burst gives, energy through drops and slides, and answers that settle as the
// MuJoCo step shrinks. No air anywhere here. Every tolerance was written before the first run.
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <string>

#include "check.hpp"

namespace {

using check::lift;
using check::no_air;
using check::step_for;
using ninelives::Controls;
using ninelives::DataPtr;
using ninelives::Pose;
using ninelives::Simulator;
using ninelives::Vec3;
using ninelives::kWheelCount;

constexpr double kDt = 1.0 / 120.0;
constexpr double kGravity = 9.81;
constexpr double kMassKg = 1800.0;
// vehicle.toml: moments about the repo's body axes X (roll), Y (yaw) and Z (pitch).
constexpr Vec3 kInertiaKgM2{850.0, 3250.0, 2900.0};

// Prints every measured error, then fails the case if any is over its limit.
class Errors {
public:
    void add(const std::string& name, double error, double limit) {
        std::printf("      %-44s error %.4g (limit %.4g)\n", name.c_str(), error, limit);
        if (!(std::abs(error) <= limit)) {
            failed_ += " [" + name + "]";
        }
    }
    void require() const { check::that(failed_.empty(), "over the limit:" + failed_); }

private:
    std::string failed_;
};

// The car's momentum and energy now, in the repo's world axes. mj_step leaves the derived
// quantities one step old, so they are worked out again on a copy of the state.
struct State {
    Vec3 momentum_n_s;
    // About the car's centre of mass.
    Vec3 angular_momentum_n_m_s;
    // Gravity and motion; MuJoCo does not know the springs, which are actuators.
    double energy_j;
};

class Probe {
public:
    explicit Probe(const Simulator& sim)
        : sim_(sim), copy_(mj_makeData(&sim.model().mujoco())) {
        check::that(copy_ != nullptr, "MuJoCo could not allocate the probe's state");
    }

    State measure() {
        const mjModel& model = sim_.model().mujoco();
        const int chassis = sim_.model().ids().chassis_body;
        mj_copyData(copy_.get(), &model, &sim_.mujoco_data());
        mj_forward(&model, copy_.get());
        mj_subtreeVel(&model, copy_.get());
        mj_energyPos(&model, copy_.get());
        mj_energyVel(&model, copy_.get());
        const mjtNum* velocity = copy_->subtree_linvel + 3 * chassis;
        const mjtNum* spin = copy_->subtree_angmom + 3 * chassis;
        const double mass_kg = model.body_subtreemass[chassis];
        return {ninelives::to_repo(
                    {mass_kg * velocity[0], mass_kg * velocity[1], mass_kg * velocity[2]}),
                ninelives::to_repo({spin[0], spin[1], spin[2]}),
                copy_->energy[0] + copy_->energy[1]};
    }

private:
    const Simulator& sim_;
    DataPtr copy_;
};

double distance(const Vec3& a, const Vec3& b) {
    return std::hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);
}

// ---------------------------------------------------------------------------------------
// Torque-free spin. In free fall gravity has no twist about the centre of mass, so the
// angular momentum stays what it was at the start: L = (850 wx, 3250 wy, 2900 wz) in the
// world, the car starting level.

struct Spin {
    const char* name;
    Vec3 rate_rad_s;
    // Largest allowed |L(t) - L(0)| / |L(0)| over 1 s.
    double drift_limit;
};

// About a principal axis the rate is constant in the body frame, so each rotation step is
// exact; only the wheels' give on their stops (under 1 mm, about 1e-4 of the inertia) and
// their joints remain.
constexpr double kOneAxisDrift = 1e-3;
// Across two axes the step is first order: the drift is about dt T |w|^2 / 2, here
// (1/120) * 1 s * (2^2 + 2^2) / 2.
constexpr double kTwoAxisDrift = 0.5 * kDt * 8.0;
// The URDF writes the masses and inertias to 6 or more figures.
constexpr double kInitialMomentumError = 1e-5;

// The largest relative change of angular momentum over 1 s.
double spin_drift(Simulator& sim, const Vec3& rate_rad_s, double& initial_error) {
    sim.reset({.position_m = {0.0, 100.0, 0.0}, .angular_velocity_rad_s = rate_rad_s});
    Probe probe(sim);
    Vec3 hand{};
    for (std::size_t i = 0; i < 3; ++i) {
        hand[i] = kInertiaKgM2[i] * rate_rad_s[i];
    }
    const double size = std::hypot(hand[0], hand[1], hand[2]);
    const Vec3 start = probe.measure().angular_momentum_n_m_s;
    initial_error = distance(start, hand) / size;
    double drift = 0.0;
    for (int step = 0; step < 120; ++step) {
        sim.step({});
        drift = std::max(drift, distance(probe.measure().angular_momentum_n_m_s, start) / size);
    }
    return drift;
}

void keeps_angular_momentum(const std::string& repo) {
    Simulator sim(no_air(repo));
    Errors errors;
    for (const Spin& spin : {Spin{"roll", {2.0, 0.0, 0.0}, kOneAxisDrift},
                             Spin{"yaw", {0.0, 2.0, 0.0}, kOneAxisDrift},
                             Spin{"pitch", {0.0, 0.0, 2.0}, kOneAxisDrift},
                             Spin{"roll and yaw", {2.0, 2.0, 0.0}, kTwoAxisDrift},
                             Spin{"roll and pitch", {2.0, 0.0, 2.0}, kTwoAxisDrift}}) {
        double initial_error = 0.0;
        const double drift = spin_drift(sim, spin.rate_rad_s, initial_error);
        errors.add(std::string(spin.name) + ": L at the start (relative)", initial_error,
                   kInitialMomentumError);
        errors.add(std::string(spin.name) + ": L drift in 1 s (relative)", drift,
                   spin.drift_limit);
    }
    errors.require();
}

// ---------------------------------------------------------------------------------------
// Thruster bursts: N = 60 steps open, then 120 steps shut. A valve opens as 1 - r^k,
// r = exp(-dt / 0.03 s), so at the end of the burst it has given N - r (1 - r^N) / (1 - r)
// steps of full push. Closing it gives the lost part back: N steps in all, since
// r^120 is 3e-15.

constexpr int kBurstSteps = 60;
constexpr int kClosingSteps = 120;

double steps_given_by_the_end_of_the_burst() {
    const double r = std::exp(-kDt / 0.03);
    return kBurstSteps - r * (1.0 - std::pow(r, kBurstSteps)) / (1.0 - r);
}

// The valves, pushes and gravity are f32, good to about 1e-6 of 26 kN s (0.03 N s).
constexpr double kImpulseErrorNS = 0.1;
// The same f32 error on 5.6 kN m s, and the wheels giving a little in their joints.
constexpr double kAngularImpulseErrorNMS = 0.5;

// Four lift nozzles of 12 kN: push up 48,000 N, weight down 1800 * 9.81 N.
void a_lift_burst_gives_its_impulse(const std::string& repo) {
    Simulator sim(no_air(repo));
    sim.reset({.position_m = {0.0, 100.0, 0.0}});
    Probe probe(sim);
    Errors errors;
    const auto check_momentum = [&](const std::string& when, double push_steps, int steps) {
        const double expected_n_s =
            48'000.0 * kDt * push_steps - kMassKg * kGravity * kDt * steps;
        const Vec3 momentum = probe.measure().momentum_n_s;
        errors.add(when + ": vertical momentum (N s)", momentum[1] - expected_n_s,
                   kImpulseErrorNS);
        errors.add(when + ": sideways momentum (N s)", std::hypot(momentum[0], momentum[2]),
                   kImpulseErrorNS);
    };

    step_for(sim, kBurstSteps, lift(1.0F));
    check_momentum("end of burst", steps_given_by_the_end_of_the_burst(), kBurstSteps);
    step_for(sim, kClosingSteps);
    check_momentum("valves shut", kBurstSteps, kBurstSteps + kClosingSteps);
    errors.require();
}

// S_FL pushes +Z at (1.4, 0.5, -1.0) and S_RR pushes -Z at (-1.4, 0.5, 1.0), 4 kN each:
// r x F = (2000, -5600, 0) + (-2000, -5600, 0) = a pure yaw couple of -11,200 N m.
void a_yaw_burst_gives_its_angular_impulse(const std::string& repo) {
    Simulator sim(no_air(repo));
    sim.reset({.position_m = {0.0, 100.0, 0.0}});
    Probe probe(sim);
    Controls couple;
    couple.throttles[4] = 1.0F;  // S_FL
    couple.throttles[7] = 1.0F;  // S_RR
    Errors errors;
    const auto check_momentum = [&](const std::string& when, double push_steps, int steps) {
        const State state = probe.measure();
        const Vec3 expected_n_m_s{0.0, -11'200.0 * kDt * push_steps, 0.0};
        errors.add(when + ": angular momentum (N m s)",
                   distance(state.angular_momentum_n_m_s, expected_n_m_s),
                   kAngularImpulseErrorNMS);
        const Vec3 falling{0.0, -kMassKg * kGravity * kDt * steps, 0.0};
        errors.add(when + ": momentum beside the fall (N s)",
                   distance(state.momentum_n_s, falling), kImpulseErrorNS);
    };

    step_for(sim, kBurstSteps, couple);
    check_momentum("end of burst", steps_given_by_the_end_of_the_burst(), kBurstSteps);
    step_for(sim, kClosingSteps);
    check_momentum("valves shut", kBurstSteps, kBurstSteps + kClosingSteps);
    errors.require();
}

// ---------------------------------------------------------------------------------------
// Energy through drops and slides with no throttle. The total is MuJoCo's gravity and
// motion energy plus the four springs'. Dampers, friction and contacts only take energy
// away; the one outside torque is the tyre roll correction, whose work is counted.

// vehicle.toml: springs of 50 * 1800 N/m, a bump stop of 300 * 1800 N/m past 0.14 m, and
// a 40 kN cap, reached at (40000 + 540000 * 0.14) / 630000 = 0.1835 m.
double spring_energy_j(double compression_m) {
    constexpr double kSpring = 90'000.0;
    constexpr double kBump = 540'000.0;
    constexpr double kBumpStartM = 0.14;
    constexpr double kMaxForceN = 40'000.0;
    constexpr double kCappedAtM = (kMaxForceN + kBump * kBumpStartM) / (kSpring + kBump);
    const double q = std::clamp(compression_m, 0.0, kCappedAtM);
    const double on_bump = std::max(q - kBumpStartM, 0.0);
    return 0.5 * kSpring * q * q + 0.5 * kBump * on_bump * on_bump +
           kMaxForceN * std::max(compression_m - kCappedAtM, 0.0);
}

double compression_m(const Simulator& sim, std::size_t wheel) {
    return sim.mujoco_data().qpos[sim.model().ids().wheels[wheel].suspension_qpos];
}

// With no air, the only torque applied to the chassis is the tyre roll correction.
double correction_work_j(const Simulator& sim, const Vec3& spin_before_rad_s) {
    const mjtNum* applied =
        sim.mujoco_data().xfrc_applied + 6 * sim.model().ids().chassis_body + 3;
    const Vec3 torque = ninelives::to_repo({applied[0], applied[1], applied[2]});
    const Vec3 spin_after_rad_s = sim.pose().angular_velocity_rad_s;
    double work_j = 0.0;
    for (std::size_t i = 0; i < 3; ++i) {
        work_j += torque[i] * 0.5 * (spin_before_rad_s[i] + spin_after_rad_s[i]) * kDt;
    }
    return work_j;
}

// How far a total climbed above where it started, and above the lowest it had been.
class Climb {
public:
    explicit Climb(double start_j) : start_j_(start_j), lowest_j_(start_j) {}
    void add(double total_j) {
        above_start_j_ = std::max(above_start_j_, total_j - start_j_);
        lowest_j_ = std::min(lowest_j_, total_j);
        rise_j_ = std::max(rise_j_, total_j - lowest_j_);
    }
    double above_start_j() const { return above_start_j_; }
    double rise_j() const { return rise_j_; }

private:
    double start_j_;
    double lowest_j_;
    double above_start_j_ = 0.0;
    double rise_j_ = 0.0;
};

// Semi-implicit Euler's own grain: a step of free fall loses m g^2 dt^2 / 2 = 6 J, so a
// total no more than that above its start has not grown.
constexpr double kAboveStartJ = 0.5 * kMassKg * kGravity * kGravity * kDt * kDt;

// The most the total may climb back, for a car whose energy can become a speed v: what a
// spring force held for one step misjudges on four wheels, K (v dt)^2 / 2 with
// K = 4 * 90,000 N/m, plus what a soft contact hides from this sum and gives back. A
// critically damped contact returns e^-4 (1.8%) of the energy it takes.
double rise_limit_j(double speed_m_s) {
    const double step_m = speed_m_s * kDt;
    return 0.5 * 360'000.0 * step_m * step_m +
           std::exp(-4.0) * 0.5 * kMassKg * speed_m_s * speed_m_s;
}

// The centre of mass falls about 1 m.
constexpr double kDropHeightM = 1.0;
const double kDropSpeedMS = std::sqrt(2.0 * kGravity * kDropHeightM);
constexpr double kSlideSpeedMS = 5.0;
// Wheels extended, the tyres just touch the ground with the centre of mass 0.64 m up.
constexpr double kTouchingHeightM = 0.64;

struct Release {
    Pose pose;
    double speed_m_s;
};

void energy_never_grows(const std::string& repo, const Release& release) {
    Simulator sim(no_air(repo));
    sim.reset(release.pose);
    Probe probe(sim);
    const auto total_j = [&] {
        double energy_j = probe.measure().energy_j;
        for (std::size_t wheel = 0; wheel < kWheelCount; ++wheel) {
            energy_j += spring_energy_j(compression_m(sim, wheel));
        }
        return energy_j;
    };
    const double start_j = total_j();
    Climb total(start_j);
    // The total less the correction's work: what the car would hold without that help.
    Climb balance(start_j);
    double work_j = 0.0;
    for (int step = 0; step < 360; ++step) {
        const Vec3 spin = sim.pose().angular_velocity_rad_s;
        sim.step({});
        work_j += correction_work_j(sim, spin);
        const double energy_j = total_j();
        total.add(energy_j);
        balance.add(energy_j - work_j);
    }
    std::printf("      %-44s %.4g J\n", "tyre roll correction's work", work_j);
    Errors errors;
    errors.add("energy above the start (J)", total.above_start_j(), kAboveStartJ);
    errors.add("energy climbed back (J)", total.rise_j(), rise_limit_j(release.speed_m_s));
    errors.add("less the correction: above the start (J)", balance.above_start_j(),
               kAboveStartJ);
    errors.add("less the correction: climbed back (J)", balance.rise_j(),
               rise_limit_j(release.speed_m_s));
    errors.require();
}

void a_level_drop_gains_no_energy(const std::string& repo) {
    energy_never_grows(repo, {{.position_m = {0.0, kTouchingHeightM + kDropHeightM, 0.0}},
                              kDropSpeedMS});
}

// Rolled 20 degrees about X and pitched 10 degrees about Z, so one corner lands first.
void a_tilted_drop_gains_no_energy(const std::string& repo) {
    const double half_roll = 10.0 * mjPI / 180.0;
    const double half_pitch = 5.0 * mjPI / 180.0;
    const ninelives::Quat tilt{std::sin(half_roll) * std::cos(half_pitch),
                               -std::sin(half_roll) * std::sin(half_pitch),
                               std::cos(half_roll) * std::sin(half_pitch),
                               std::cos(half_roll) * std::cos(half_pitch)};
    energy_never_grows(repo,
                       {{.position_m = {0.0, kTouchingHeightM + kDropHeightM, 0.0},
                         .rotation_xyzw = tilt},
                        kDropSpeedMS});
}

void a_forward_slide_gains_no_energy(const std::string& repo) {
    energy_never_grows(repo, {{.position_m = {0.0, kTouchingHeightM, 0.0},
                               .linear_velocity_m_s = {kSlideSpeedMS, 0.0, 0.0}},
                              kSlideSpeedMS});
}

void a_sideways_slide_gains_no_energy(const std::string& repo) {
    energy_never_grows(repo, {{.position_m = {0.0, kTouchingHeightM, 0.0},
                               .linear_velocity_m_s = {0.0, 0.0, kSlideSpeedMS}},
                              kSlideSpeedMS});
}

// ---------------------------------------------------------------------------------------
// Smaller steps: each tick in n = 1, 2 and 4 MuJoCo steps (1/120, 1/240, 1/480 s).

struct Answers {
    double fall_error_m;
    double spin_drift;
    double peak_compression_m;
    double rest_height_m;
};

Answers answers_with(const std::string& repo, int steps_per_tick) {
    auto setup = no_air(repo);
    setup.mujoco_steps_per_tick = steps_per_tick;
    Simulator sim(setup);
    Answers answers{};

    sim.reset({.position_m = {0.0, 100.0, 0.0}});
    step_for(sim, 120);
    answers.fall_error_m = sim.pose().position_m[1] - (100.0 - 0.5 * kGravity);

    double initial_error = 0.0;
    answers.spin_drift = spin_drift(sim, {2.0, 2.0, 0.0}, initial_error);

    sim.reset({.position_m = {0.0, kTouchingHeightM + kDropHeightM, 0.0}});
    for (int step = 0; step < 600; ++step) {
        sim.step({});
        answers.peak_compression_m =
            std::max(answers.peak_compression_m, compression_m(sim, 0));
    }
    answers.rest_height_m = sim.pose().position_m[1];
    return answers;
}

// Below this two answers are the same: the order of their changes means nothing.
constexpr double kNoChange = 1e-6;

void smaller_steps_settle(const std::string& repo) {
    const Answers whole = answers_with(repo, 1);
    const Answers half = answers_with(repo, 2);
    const Answers quarter = answers_with(repo, 4);
    Errors errors;

    // Semi-implicit Euler falls short by g h t / 2 after t seconds of steps of h; the
    // limit is the f32 rounding of g and dt.
    for (const auto& [n, answers] : {std::pair{1, whole}, {2, half}, {4, quarter}}) {
        errors.add("free fall at 1/" + std::to_string(120 * n) + " s, beyond g h t / 2 (m)",
                   answers.fall_error_m + 0.5 * kGravity * kDt / n, 1e-6);
    }
    // Each answer must change less from 1/240 to 1/480 s than from 1/120 to 1/240 s, and
    // by no more than its size limit.
    const auto settles = [&](const std::string& name, double Answers::*value, double limit) {
        const double first = std::abs(half.*value - whole.*value);
        const double second = std::abs(quarter.*value - half.*value);
        std::printf("      %-44s %.9g, %.9g, %.9g\n", (name + " at n = 1, 2, 4").c_str(),
                    whole.*value, half.*value, quarter.*value);
        errors.add(name + ": change 240 to 480", second, limit);
        errors.add(name + ": the same, against 120 to 240", second, first + kNoChange);
    };
    // First order at 1/480 s: h T |w|^2 / 2.
    settles("spin drift", &Answers::spin_drift, 0.5 * (kDt / 4.0) * 8.0);
    // Where a step lands can miss the bottom of the bounce by v h.
    settles("peak compression (m)", &Answers::peak_compression_m, kDropSpeedMS * kDt / 4.0);
    // The springs' compression at rest does not depend on the step; the soft tyre contact's
    // sink does, a little (docs/EXPERIMENTS.md). The limit is the rest tests' own.
    settles("rest height (m)", &Answers::rest_height_m, 1e-4);
    errors.require();
}

void the_step_option_keeps_the_tick(const std::string& repo) {
    auto setup = no_air(repo);
    for (const int steps : {0, -1}) {
        setup.mujoco_steps_per_tick = steps;
        check::throws([&] { const Simulator refused(setup); }, "mujoco_steps_per_tick");
    }
    setup.mujoco_steps_per_tick = 4;
    Simulator sim(setup);
    Simulator copy(sim);
    Errors errors;
    for (Simulator* car : {&sim, &copy}) {
        car->reset({.position_m = {0.0, 100.0, 0.0}});
        step_for(*car, 120, lift(1.0F));
        errors.add("time after 120 ticks (s)", car->time_s() - 1.0, 1e-6);
    }
    check::that(sim.qpos() == copy.qpos(), "a copy steps differently");
    // The valve lag follows the step: 480 steps of 1/480 s.
    const double r = std::exp(-kDt / 4.0 / 0.03);
    const double expected_kg = 80.0 * kDt / 4.0 * (480.0 - r / (1.0 - r));
    errors.add("air used in 1 s (kg)", sim.tank().air_used_kg() - expected_kg, 0.01);
    errors.require();
}

}  // namespace

int main(int argc, char** argv) {
    return check::run(
        argc, argv,
        {{"keeps angular momentum", keeps_angular_momentum},
         {"a lift burst gives its impulse", a_lift_burst_gives_its_impulse},
         {"a yaw burst gives its angular impulse", a_yaw_burst_gives_its_angular_impulse},
         {"a level drop gains no energy", a_level_drop_gains_no_energy},
         {"a tilted drop gains no energy", a_tilted_drop_gains_no_energy},
         {"a forward slide gains no energy", a_forward_slide_gains_no_energy},
         {"a sideways slide gains no energy", a_sideways_slide_gains_no_energy},
         {"smaller steps settle", smaller_steps_settle},
         {"the step option keeps the tick", the_step_option_keeps_the_tick}});
}
