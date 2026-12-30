// The valve, tank, wind and driver rules on their own, against hand-worked values.
#include <cmath>
#include <limits>

#include "check.hpp"
#include "ninelives/drive.hpp"

namespace {

using ninelives::AirTank;
using ninelives::Throttles;
using ninelives::Valves;

ninelives::ModeConfig realistic(const std::string& repo) {
    return ninelives::parse_mode_config(check::read(repo + "/configs/modes.toml"), "realistic");
}

ninelives::VehicleConfig vehicle(const std::string& repo) {
    return ninelives::parse_vehicle_config(check::read(repo + "/configs/vehicle.toml"));
}

void a_valve_reaches_63_percent_after_one_time_constant(const std::string&) {
    Valves valves;
    Throttles command{};
    command[0] = 1.0F;
    for (int i = 0; i < 300; ++i) {
        valves.update(command, 0.0001F, 0.03F);
    }
    check::near(valves.effective()[0], 1.0 - std::exp(-1.0), 1e-4, "opening");
}

void bad_commands_are_clamped_or_closed(const std::string&) {
    Valves valves;
    Throttles command{};
    command[0] = std::numeric_limits<float>::quiet_NaN();
    command[1] = 5.0F;
    command[2] = -2.0F;
    valves.update(command, 10.0F, 0.03F);
    check::near(valves.effective()[0], 0.0, 0.0, "NaN command");
    check::near(valves.effective()[1], 1.0, 1e-6, "command above 1");
    check::near(valves.effective()[2], 0.0, 0.0, "command below 0");
}

void thrust_fades_over_the_last_two_percent_of_the_tank(const std::string& repo) {
    AirTank tank(realistic(repo));
    tank.set_air_kg(5.2F);  // 2% of 260 kg
    check::near(tank.thrust_gate(), 1.0, 1e-6, "gate at the fade start");
    tank.set_air_kg(2.6F);
    check::near(tank.thrust_gate(), 0.5, 1e-6, "gate halfway");
    tank.set_air_kg(0.0F);
    check::near(tank.thrust_gate(), 0.0, 0.0, "gate empty");
    check::throws([&] { tank.set_air_kg(std::numeric_limits<float>::infinity()); }, "air_kg");
}

void never_uses_more_air_than_the_tank_holds(const std::string& repo) {
    AirTank tank(realistic(repo));
    tank.set_air_kg(1.0F);
    tank.use_air(48'000.0F, 600.0F, 1.0F);
    check::near(tank.air_kg(), 0.0, 0.0, "air left");
    check::near(tank.air_used_kg(), 1.0, 0.0, "air used");
}

void refills_only_on_three_wheels_after_the_delay(const std::string& repo) {
    AirTank tank(realistic(repo));
    tank.set_air_kg(100.0F);
    tank.use_air(12'000.0F, 600.0F, 0.1F);  // 2 kg
    tank.refill(4, 0.4F);
    tank.refill(4, 0.2F);
    check::near(tank.air_kg(), 98.0, 1e-4, "air while waiting 0.5 s");
    tank.refill(2, 1.0F);
    check::near(tank.air_kg(), 98.0, 1e-4, "air on two wheels");
    tank.refill(3, 1.0F);
    check::near(tank.air_kg(), 118.0, 1e-4, "air after 1 s at 20 kg/s");
}

void steering_is_rate_limited_and_narrows_with_speed(const std::string& repo) {
    const auto steering = vehicle(repo).steering;
    check::near(ninelives::next_steering_angle(steering, 0.0F, 1.0F, 0.0F, 0.1F), 0.3, 1e-6,
                "angle after 0.1 s at 3 rad/s");
    check::near(ninelives::next_steering_angle(steering, 0.25F, 1.0F, 50.0F, 1.0F), 0.25, 1e-6,
                "limit at 50 m/s");
    check::near(ninelives::next_steering_angle(steering, 0.0F, -1.0F, 25.0F, 1.0F), -0.375, 1e-6,
                "limit halfway, turning right");
}

void the_pedal_drives_brakes_and_reverses(const std::string& repo) {
    const auto drive = vehicle(repo).drive;
    const auto command = [&drive](float pedal, float speed_m_s) {
        return ninelives::engine_and_brake(drive, pedal, speed_m_s);
    };
    check::near(command(1.0F, 0.0F).engine_force_n, 7200.0, 0.0, "launch force");
    check::near(command(1.0F, 50.0F).engine_force_n, 4000.0, 1e-3, "800 kW / 4 / 50 m/s");
    check::near(command(1.0F, 103.0F).engine_force_n, 0.0, 0.0, "force at the speed cap");
    check::near(command(-0.5F, 10.0F).brake_impulse_n_s, 20.0, 0.0, "half brake");
    check::near(command(-1.0F, 0.0F).engine_force_n, -7200.0, 0.0, "reverse when stopped");
    check::near(command(-1.0F, -8.0F).engine_force_n, 0.0, 0.0, "reverse speed cap");
    check::near(command(0.0F, 10.0F).brake_impulse_n_s, 1.5, 0.0, "rolling resistance");
}

void wind_blows_its_heading_and_gusts_repeat_with_the_seed(const std::string&) {
    ninelives::Wind steady({5.0F, 0.0F, 1.0F}, 7);
    steady.set_direction(static_cast<float>(std::acos(0.0)));  // left, towards -Z
    check::near(steady.velocity_m_s()[0], 0.0, 1e-6, "wind x");
    check::near(steady.velocity_m_s()[2], -5.0, 1e-6, "wind z");

    const ninelives::WindLevelConfig storm{0.0F, 5.0F, 1.5F};
    ninelives::Wind first(storm, 3);
    ninelives::Wind second(storm, 3);
    ninelives::Wind other(storm, 4);
    double sum_of_squares = 0.0;
    constexpr int kSteps = 200'000;
    for (int i = 0; i < kSteps; ++i) {
        first.step(0.1F);
        second.step(0.1F);
        other.step(0.1F);
        sum_of_squares += std::pow(first.velocity_m_s()[0], 2);
    }
    check::that(first.velocity_m_s() == second.velocity_m_s(), "same seed, same gusts");
    check::that(first.velocity_m_s() != other.velocity_m_s(), "other seed, other gusts");
    check::near(std::sqrt(sum_of_squares / kSteps), 5.0, 0.15, "gust size");
}

}  // namespace

int main(int argc, char** argv) {
    return check::run(
        argc, argv,
        {{"a valve reaches 63% after one time constant",
          a_valve_reaches_63_percent_after_one_time_constant},
         {"bad commands are clamped or closed", bad_commands_are_clamped_or_closed},
         {"thrust fades near empty", thrust_fades_over_the_last_two_percent_of_the_tank},
         {"never uses more air than it holds", never_uses_more_air_than_the_tank_holds},
         {"refills only on three wheels", refills_only_on_three_wheels_after_the_delay},
         {"steering is rate limited", steering_is_rate_limited_and_narrows_with_speed},
         {"the pedal drives, brakes and reverses", the_pedal_drives_brakes_and_reverses},
         {"wind blows and gusts", wind_blows_its_heading_and_gusts_repeat_with_the_seed}});
}
