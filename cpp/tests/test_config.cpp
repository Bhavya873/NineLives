// The config reader takes the repo's files and refuses anything it would misread.
#include <string>

#include "check.hpp"
#include "ninelives/toml.hpp"

namespace {

using ninelives::parse_mode_config;
using ninelives::parse_vehicle_config;
using ninelives::parse_wind_config;

std::string vehicle_toml(const std::string& repo) {
    return check::read(repo + "/configs/vehicle.toml");
}

void reads_the_repo_configs(const std::string& repo) {
    const auto vehicle = parse_vehicle_config(vehicle_toml(repo));
    check::near(vehicle.dry_mass_kg, 1800.0, 0.0, "dry mass");
    check::near(vehicle.thrusters.max_force_n[9], 8000.0, 0.0, "B_R force");
    check::near(vehicle.drag.drag_area_m2[2], 5.5, 0.0, "side drag area");

    const std::string modes = check::read(repo + "/configs/modes.toml");
    check::that(parse_mode_config(modes, "arcade").unlimited_air, "arcade has unlimited air");

    const std::string scenarios = check::read(repo + "/configs/scenarios.toml");
    check::near(parse_wind_config(scenarios, "storm").mean_speed_m_s, 15.0, 0.0, "storm wind");
}

void names_the_field_of_a_bad_value(const std::string& repo) {
    const std::string good = vehicle_toml(repo);
    const auto rejects = [&good](const std::string& from, const std::string& to,
                                 const std::string& words) {
        check::throws([&] { parse_vehicle_config(check::replaced(good, from, to)); }, words);
    };
    rejects("dry_mass_kg = 1800.0", "dry_mass_kg = -5.0", "chassis.dry_mass_kg");
    rejects("max_speed_m_s = 103.0", "max_speed_m_s = inf", "drive.max_speed_m_s");
    rejects("[drive]", "[drive]\nturbo = true", "drive.turbo");
    rejects("radius_m = 0.34\n", "", "wheels.radius_m is missing");
    rejects("radius_m = 0.34", "radius_m = \"big\"", "wheels.radius_m must be a number");
    rejects("name = \"L_FL\"", "name = \"L_FR\"", "nozzles[0].name");
    rejects("max_force_n = 8000.0", "max_force_n = -1.0", "max_force_n must be zero or more");
    rejects("side_friction_stiffness = 1.0", "side_friction_stiffness = 0.5",
            "side_friction_stiffness");
    rejects("bump_stop_start_m = 0.14", "bump_stop_start_m = 0.3", "bump_stop_start_m");
}

void reads_a_nozzle_with_no_force(const std::string& repo) {
    const auto vehicle = parse_vehicle_config(
        check::replaced(vehicle_toml(repo), "max_force_n = 8000.0", "max_force_n = 0.0"));
    check::near(vehicle.thrusters.max_force_n[8], 0.0, 0.0, "B_L force");
}

void refuses_toml_it_does_not_know(const std::string&) {
    for (const char* text : {"a = 1_000", "a = { b = 1 }", "a = 'x'", "a = 1 2", "a = 1\na = 2",
                             "[t]\n[t]", "a = [1, 2", "a = \"x\\n\"", "a = 0x10"}) {
        check::throws([text] { ninelives::toml::parse(text, "test.toml"); }, "test.toml line");
    }
}

void refuses_unknown_preset_names(const std::string& repo) {
    const std::string modes = check::read(repo + "/configs/modes.toml");
    const std::string scenarios = check::read(repo + "/configs/scenarios.toml");
    check::throws([&] { parse_mode_config(modes, "turbo"); }, "turbo");
    check::throws([&] { parse_wind_config(scenarios, "hurricane"); }, "hurricane");
}

void refuses_a_urdf_that_does_not_fit_the_config(const std::string& repo) {
    auto heavier = check::repo_setup(repo);
    heavier.vehicle_toml =
        check::replaced(heavier.vehicle_toml, "dry_mass_kg = 1800.0", "dry_mass_kg = 1900.0");
    check::throws([&] { ninelives::Simulator{heavier}; }, "regenerate");

    auto broken = check::repo_setup(repo);
    broken.urdf = "<robot";
    check::throws([&] { ninelives::Simulator{broken}; }, "URDF");

    auto renamed = check::repo_setup(repo);
    renamed.urdf = check::replaced(renamed.urdf, "name=\"steering_fl\"", "name=\"other\"");
    check::throws([&] { ninelives::Simulator{renamed}; }, "steering_fl");
}

}  // namespace

int main(int argc, char** argv) {
    return check::run(argc, argv,
                      {{"reads the repo configs", reads_the_repo_configs},
                       {"names the field of a bad value", names_the_field_of_a_bad_value},
                       {"reads a nozzle with no force", reads_a_nozzle_with_no_force},
                       {"refuses TOML it does not know", refuses_toml_it_does_not_know},
                       {"refuses unknown preset names", refuses_unknown_preset_names},
                       {"refuses a URDF that does not fit the config",
                        refuses_a_urdf_that_does_not_fit_the_config}});
}
