// Reads and checks the config tables the simulator needs, refusing unknown keys.
#include "ninelives/config.hpp"

#include <cmath>
#include <set>

#include "ninelives/error.hpp"
#include "ninelives/toml.hpp"

namespace ninelives {
namespace {

// One TOML table. It remembers which keys were read, so `finish` can reject the rest.
class Section {
public:
    Section(const toml::Table& table, std::string label)
        : table_(table), label_(std::move(label)) {}

    [[noreturn]] void fail(const std::string& key, const std::string& problem) const {
        throw Error(label_ + "." + key + " " + problem);
    }

    float finite(const std::string& key) {
        const float value = to_float(key, at(key));
        if (!std::isfinite(value)) {
            fail(key, "must be a finite number");
        }
        return value;
    }

    float positive(const std::string& key) {
        const float value = finite(key);
        if (value <= 0.0F) {
            fail(key, "must be greater than zero");
        }
        return value;
    }

    float non_negative(const std::string& key) {
        const float value = finite(key);
        if (value < 0.0F) {
            fail(key, "must be zero or more");
        }
        return value;
    }

    float fraction(const std::string& key) {
        const float value = non_negative(key);
        if (value > 1.0F) {
            fail(key, "must be between 0 and 1");
        }
        return value;
    }

    std::array<float, 3> vector(const std::string& key) { return triple(key, at(key)); }

    // An array of arrays of 3 numbers.
    std::vector<std::array<float, 3>> triples(const std::string& key) {
        const auto* items = std::get_if<std::vector<toml::Value>>(&at(key).data);
        if (items == nullptr) {
            fail(key, "must be an array of arrays");
        }
        std::vector<std::array<float, 3>> result;
        for (const toml::Value& item : *items) {
            result.push_back(triple(key, item));
        }
        return result;
    }

    bool boolean(const std::string& key) {
        const auto* value = std::get_if<bool>(&at(key).data);
        if (value == nullptr) {
            fail(key, "must be true or false");
        }
        return *value;
    }

    std::string text(const std::string& key) {
        const auto* value = std::get_if<std::string>(&at(key).data);
        if (value == nullptr) {
            fail(key, "must be a string");
        }
        return *value;
    }

    bool has(const std::string& key) const { return table_.contains(key); }

    // Keys that belong in this table but that the simulator does not use.
    void ignore(std::initializer_list<const char*> keys) {
        read_.insert(keys.begin(), keys.end());
    }

    void finish() const {
        for (const auto& [key, value] : table_) {
            if (!read_.contains(key)) {
                fail(key, "is not a known setting");
            }
        }
    }

private:
    const toml::Value& at(const std::string& key) {
        const auto found = table_.find(key);
        if (found == table_.end()) {
            fail(key, "is missing");
        }
        read_.insert(key);
        return found->second;
    }

    std::array<float, 3> triple(const std::string& key, const toml::Value& value) const {
        const auto* items = std::get_if<std::vector<toml::Value>>(&value.data);
        if (items == nullptr || items->size() != 3) {
            fail(key, "must be an array of 3 numbers");
        }
        std::array<float, 3> result{};
        for (std::size_t i = 0; i < 3; ++i) {
            result[i] = to_float(key, (*items)[i]);
            if (!std::isfinite(result[i])) {
                fail(key, "must hold finite numbers");
            }
        }
        return result;
    }

    float to_float(const std::string& key, const toml::Value& value) const {
        const auto* number = std::get_if<double>(&value.data);
        if (number == nullptr) {
            fail(key, "must be a number");
        }
        return static_cast<float>(*number);
    }

    const toml::Table& table_;
    std::string label_;
    std::set<std::string> read_;
};

Section section(const toml::Document& document, const std::string& file, const std::string& name) {
    const auto found = document.tables.find(name);
    if (found == document.tables.end()) {
        throw Error(file + ": the [" + name + "] table is missing");
    }
    return {found->second, file + ": " + name};
}

float read_mass(const toml::Document& document) {
    Section chassis = section(document, "vehicle.toml", "chassis");
    const float mass = chassis.positive("dry_mass_kg");
    // The URDF puts the body frame's origin at the centre of mass.
    if (chassis.has("center_of_mass_offset_m") &&
        chassis.vector("center_of_mass_offset_m") != std::array<float, 3>{}) {
        chassis.fail("center_of_mass_offset_m", "must be zero for the MuJoCo car");
    }
    chassis.ignore({"half_extents_m", "roof_half_extents_m", "inertia_kg_m2",
                    "underside_chamfer_m", "ccd_enabled"});
    chassis.finish();
    return mass;
}

DragConfig read_drag(const toml::Document& document) {
    Section drag = section(document, "vehicle.toml", "air_drag");
    const DragConfig config{drag.non_negative("air_density_kg_m3"), drag.vector("drag_area_m2"),
                            drag.vector("center_of_pressure_offset_m")};
    for (const float area : config.drag_area_m2) {
        if (area < 0.0F) {
            drag.fail("drag_area_m2", "must be zero or more");
        }
    }
    drag.finish();
    return config;
}

WheelConfig read_wheels(const toml::Document& document) {
    Section wheels = section(document, "vehicle.toml", "wheels");
    const WheelConfig config{
        wheels.positive("radius_m"),
        wheels.positive("suspension_rest_length_m"),
        wheels.positive("suspension_max_travel_m"),
        wheels.positive("suspension_stiffness_per_kg"),
        wheels.non_negative("suspension_compression_damping_per_kg"),
        wheels.non_negative("suspension_relaxation_damping_per_kg"),
        wheels.positive("max_suspension_force_n"),
        wheels.non_negative("bump_stop_start_m"),
        wheels.non_negative("bump_stop_rate_per_kg"),
        wheels.positive("friction_slip"),
    };
    if (config.bump_stop_start_m >= config.suspension_max_travel_m) {
        wheels.fail("bump_stop_start_m", "must be below suspension_max_travel_m");
    }
    if (wheels.non_negative("side_friction_stiffness") != 1.0F) {
        wheels.fail("side_friction_stiffness", "other than 1 is not modelled in MuJoCo");
    }
    // The URDF already holds the mount points.
    wheels.ignore({"mount_points_m"});
    wheels.finish();
    return config;
}

DriveConfig read_drive(const toml::Document& document) {
    Section drive = section(document, "vehicle.toml", "drive");
    const DriveConfig config{
        drive.non_negative("max_engine_force_per_wheel_n"),
        drive.positive("max_engine_power_w"),
        drive.positive("max_speed_m_s"),
        drive.positive("max_reverse_speed_m_s"),
        drive.non_negative("brake_impulse_per_wheel_n_s"),
        drive.non_negative("rolling_resistance_impulse_per_wheel_n_s"),
        drive.non_negative("reverse_below_speed_m_s"),
    };
    drive.ignore({"boost_max_speed_m_s", "boost_fade_m_s"});
    drive.finish();
    return config;
}

SteeringConfig read_steering(const toml::Document& document) {
    Section steering = section(document, "vehicle.toml", "steering");
    const SteeringConfig config{
        steering.positive("max_angle_low_speed_rad"),
        steering.non_negative("max_angle_high_speed_rad"),
        steering.positive("high_speed_m_s"),
        steering.positive("max_rate_rad_s"),
    };
    if (config.max_angle_high_speed_rad > config.max_angle_low_speed_rad) {
        steering.fail("max_angle_high_speed_rad", "must not be above max_angle_low_speed_rad");
    }
    steering.finish();
    return config;
}

ThrusterConfig read_thrusters(const toml::Document& document) {
    Section thrusters = section(document, "vehicle.toml", "thrusters");
    ThrusterConfig config{thrusters.positive("valve_time_constant_s"),
                          thrusters.positive("exhaust_speed_m_s"),
                          {}};
    thrusters.finish();
    const auto nozzles = document.table_arrays.find("thrusters.nozzles");
    if (nozzles == document.table_arrays.end() || nozzles->second.size() != kNozzleCount) {
        throw Error("vehicle.toml: there must be 10 [[thrusters.nozzles]] tables");
    }
    for (std::size_t i = 0; i < kNozzleCount; ++i) {
        Section nozzle(nozzles->second[i],
                       "vehicle.toml: thrusters.nozzles[" + std::to_string(i) + "]");
        if (nozzle.text("name") != kNozzleNames[i]) {
            nozzle.fail("name", "must be " + std::string(kNozzleNames[i]));
        }
        config.max_force_n[i] = nozzle.non_negative("max_force_n");
        // The URDF already holds where each nozzle is and which way it pushes.
        nozzle.ignore({"position_m", "direction"});
        nozzle.finish();
    }
    return config;
}

// Each row above the one before in all three values.
std::vector<CurvePoint> read_curve(Section& table) {
    constexpr std::size_t kMaxRows = 48;
    const std::vector<std::array<float, 3>> rows = table.triples("curve");
    if (rows.size() < 2 || rows.size() > kMaxRows) {
        table.fail("curve", "must have 2 to 48 rows");
    }
    std::vector<CurvePoint> curve;
    std::array<float, 3> previous{};
    for (const std::array<float, 3>& row : rows) {
        for (std::size_t i = 0; i < 3; ++i) {
            if (!(row[i] > previous[i])) {
                table.fail("curve", "rows must be positive and rise in all three values");
            }
        }
        previous = row;
        curve.push_back({row[0], row[1], row[2]});
    }
    return curve;
}

}  // namespace

VehicleConfig parse_vehicle_config(std::string_view vehicle_toml) {
    const toml::Document document = toml::parse(vehicle_toml, "vehicle.toml");
    return {read_mass(document),  read_drag(document),     read_wheels(document),
            read_drive(document), read_steering(document), read_thrusters(document)};
}

ModeConfig parse_mode_config(std::string_view modes_toml, const std::string& mode) {
    if (mode != "realistic" && mode != "arcade") {
        throw Error("mode must be \"realistic\" or \"arcade\", not \"" + mode + "\"");
    }
    const toml::Document document = toml::parse(modes_toml, "modes.toml");
    Section table = section(document, "modes.toml", mode);
    const float wheels = table.positive("refill_min_wheels");
    if (wheels != std::floor(wheels) || wheels > static_cast<float>(kWheelCount)) {
        table.fail("refill_min_wheels", "must be a whole number from 1 to 4");
    }
    const ModeConfig config{
        table.positive("thrust_scale"),       table.boolean("unlimited_air"),
        table.positive("tank_capacity_kg"),   table.non_negative("refill_kg_s"),
        static_cast<std::size_t>(wheels),     table.non_negative("refill_delay_s"),
        table.fraction("empty_fade_fraction")};
    if (config.empty_fade_fraction <= 0.0F) {
        table.fail("empty_fade_fraction", "must be greater than zero");
    }
    table.ignore({"hop_ff", "hop_s", "hop_cooldown_s", "hop_min_air_kg", "boost_ff"});
    table.finish();
    return config;
}

std::optional<PressureAirConfig> parse_pressure_air(std::string_view modes_toml) {
    const toml::Document document = toml::parse(modes_toml, "modes.toml");
    if (!document.tables.contains("pressure_air")) {
        return std::nullopt;
    }
    Section table = section(document, "modes.toml", "pressure_air");
    const PressureAirConfig config{
        table.positive("tank_volume_m3"),
        table.positive("tank_fill_kg"),
        table.vector("tank_centre_m"),
        table.positive("regulator_pressure_pa"),
        table.positive("nozzle_exit_pressure_pa"),
        table.positive("heat_capacity_ratio"),
        table.positive("nitrogen_gas_constant_j_per_kg_k"),
        table.positive("sea_level_pressure_pa"),
        table.positive("sea_level_temperature_k"),
        table.positive("lapse_rate_k_per_m"),
        table.positive("troposphere_top_m"),
        table.positive("air_gas_constant_j_per_kg_k"),
        table.positive("standard_gravity_m_s2"),
        read_curve(table),
    };
    table.finish();
    if (config.heat_capacity_ratio <= 1.0F) {
        table.fail("heat_capacity_ratio", "must be above 1");
    }
    if (config.nozzle_exit_pressure_pa >= config.regulator_pressure_pa) {
        table.fail("nozzle_exit_pressure_pa", "must be below regulator_pressure_pa");
    }
    if (config.lapse_rate_k_per_m * config.troposphere_top_m >= config.sea_level_temperature_k) {
        table.fail("lapse_rate_k_per_m", "leaves no temperature at troposphere_top_m");
    }
    return config;
}

WindLevelConfig parse_wind_config(std::string_view scenarios_toml, const std::string& level) {
    if (level != "off" && level != "breeze" && level != "storm") {
        throw Error("wind must be \"off\", \"breeze\" or \"storm\", not \"" + level + "\"");
    }
    const toml::Document document = toml::parse(scenarios_toml, "scenarios.toml");
    Section table = section(document, "scenarios.toml", "wind." + level);
    const WindLevelConfig config{table.non_negative("mean_speed_m_s"),
                                 table.non_negative("gust_std_m_s"),
                                 table.positive("gust_time_constant_s")};
    table.finish();
    return config;
}

}  // namespace ninelives
