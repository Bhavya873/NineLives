// Runs every hard hit under the settings from before and under each fix tried, then the
// speeds in between and the course pieces under the shipped settings, and writes
// results/hard_hits.json.
// docs/research/hard-hits.md reads the results.
//
//   build/cpp/hard_hits <repo root>
#include <cmath>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <string>
#include <vector>

#include "ninelives/error.hpp"
#include "run.hpp"

namespace {

using hard_hits::Form;
using hard_hits::Hit;
using hard_hits::HitResult;
using ninelives::ContactResponse;
using ninelives::Error;
using ninelives::SimulatorSetup;

struct Variant {
    std::string name;
    std::string change;
    SimulatorSetup setup;
    Form form = Form::built;
};

std::string read(const std::filesystem::path& path) {
    std::ifstream file(path, std::ios::binary);
    if (!file) {
        throw Error("cannot read " + path.string());
    }
    std::ostringstream text;
    text << file.rdbuf();
    return text.str();
}

// The repo's car in still, empty air, so nothing outside it pushes but gravity and solids.
SimulatorSetup car_without_air(const std::filesystem::path& repo) {
    SimulatorSetup setup{.urdf = read(repo / "assets/car/car.urdf"),
                         .vehicle_toml = read(repo / "configs/vehicle.toml"),
                         .modes_toml = read(repo / "configs/modes.toml"),
                         .scenarios_toml = read(repo / "configs/scenarios.toml")};
    const std::string air = "air_density_kg_m3 = 1.2";
    const std::size_t at = setup.vehicle_toml.find(air);
    if (at == std::string::npos) {
        throw Error("configs/vehicle.toml no longer holds: " + air);
    }
    setup.vehicle_toml.replace(at, air.size(), "air_density_kg_m3 = 0.0");
    return setup;
}

// The settings from before this list was first run, and each fix applied to them.
std::vector<Variant> variants(SimulatorSetup before) {
    before.scene.contact.speculative = false;
    std::vector<Variant> list = {{"before", "no speculative contacts, 1 step", before}};
    const auto add = [&](const std::string& name, const std::string& change,
                         const auto& apply) {
        Variant variant{name, change, before};
        apply(variant);
        list.push_back(std::move(variant));
    };
    // Contact settings, for the body and the tyres apart.
    struct Response {
        const char* name;
        const char* change;
        ContactResponse response;
    };
    const std::vector<Response> responses = {
        {"stiff", "solref 0.004 1", {.solref = {0.004, 1.0}}},
        {"soft", "solref 0.05 1", {.solref = {0.05, 1.0}}},
        {"overdamped", "solref 0.02 3", {.solref = {0.02, 3.0}}},
        {"hard", "solimp 0.99 0.999 0.001", {.solimp = {0.99, 0.999, 0.001, 0.5, 2.0}}},
        {"progressive", "solimp 0.1 0.95 0.2", {.solimp = {0.1, 0.95, 0.2, 0.5, 2.0}}}};
    for (const Response& r : responses) {
        add(std::string("body_") + r.name, std::string("body ") + r.change,
            [&](Variant& v) { v.setup.scene.contact.body = r.response; });
        add(std::string("tyre_") + r.name, std::string("tyre ") + r.change,
            [&](Variant& v) { v.setup.scene.contact.tyre = r.response; });
    }
    add("body_slippery", "body friction 0.3",
        [](Variant& v) { v.setup.scene.contact.body_friction = 0.3; });
    // Smaller steps.
    for (const int steps : {2, 4, 8}) {
        add("steps_" + std::to_string(steps),
            std::to_string(steps) + " MuJoCo steps in each tick",
            [&](Variant& v) { v.setup.mujoco_steps_per_tick = steps; });
    }
    // Contacts before the surfaces meet.
    add("margin_5cm", "obstacles push from 0.05 m away",
        [](Variant& v) { v.setup.scene.contact.early_margin_m = 0.05; });
    add("margin_20cm", "obstacles push from 0.2 m away",
        [](Variant& v) { v.setup.scene.contact.early_margin_m = 0.2; });
    const auto speculative = [](Variant& v) { v.setup.scene.contact.speculative = true; };
    add("speculative", "mjENBL_SPECULATIVE", speculative);
    add("other_shapes", "boxes for slopes, convex pieces for walls and tables",
        [](Variant& v) { v.form = Form::swapped; });
    // The fixes that helped on their own, together.
    const auto progressive = [](Variant& v) {
        v.setup.scene.contact.body.solimp = {0.1, 0.95, 0.2, 0.5, 2.0};
    };
    for (const int steps : {2, 4}) {
        add("speculative_steps_" + std::to_string(steps),
            "speculative and " + std::to_string(steps) + " steps", [&](Variant& v) {
                speculative(v);
                v.setup.mujoco_steps_per_tick = steps;
            });
    }
    add("speculative_progressive", "speculative and the progressive body", [&](Variant& v) {
        speculative(v);
        progressive(v);
    });
    add("speculative_margin_5cm", "speculative and the 0.05 m margin", [&](Variant& v) {
        speculative(v);
        v.setup.scene.contact.early_margin_m = 0.05;
    });
    add("steps_4_progressive", "4 steps and the progressive body", [&](Variant& v) {
        v.setup.mujoco_steps_per_tick = 4;
        progressive(v);
    });
    return list;
}

std::string number(double value) {
    if (!std::isfinite(value)) {
        throw Error("a result is not a finite number");
    }
    std::array<char, 32> text{};
    std::snprintf(text.data(), text.size(), "%.6g", value);
    return text.data();
}

std::string quoted(const std::string& text) {
    std::string out = "\"";
    for (const char c : text) {
        if (c == '"' || c == '\\') {
            out += '\\';
        }
        out += static_cast<unsigned char>(c) < 0x20 ? ' ' : c;
    }
    return out + "\"";
}

template <std::size_t N>
std::string numbers(const std::array<double, N>& values) {
    std::string out = "[";
    for (std::size_t i = 0; i < N; ++i) {
        out += (i == 0 ? "" : ", ") + number(values[i]);
    }
    return out + "]";
}

std::string response_json(const ContactResponse& response) {
    return "{\"solref\": " + numbers(response.solref) +
           ", \"solimp\": " + numbers(response.solimp) + "}";
}

std::string settings_json(const Variant& variant) {
    const ninelives::ContactSettings& contact = variant.setup.scene.contact;
    return "{\"body\": " + response_json(contact.body) +
           ", \"tyre\": " + response_json(contact.tyre) +
           ", \"body_friction\": " + number(contact.body_friction) +
           ", \"early_margin_m\": " + number(contact.early_margin_m) +
           ", \"speculative\": " + (contact.speculative ? "true" : "false") +
           ", \"mujoco_steps_per_tick\": " +
           std::to_string(variant.setup.mujoco_steps_per_tick) + ", \"shapes\": " +
           quoted(variant.form == Form::built ? "built" : "swapped") + "}";
}

std::string hit_json(const Hit& hit, const HitResult& result) {
    const hard_hits::Outcome& o = result.worst;
    return "{\"obstacle\": " + quoted(hit.obstacle.name) +
           ", \"attitude\": " + quoted(hit.attitude.name) +
           ", \"speed_m_s\": " + number(hit.speed_m_s) +
           ", \"peak_force_n\": " + number(o.peak_force_n) +
           ", \"peak_tick_force_n\": " + number(o.peak_tick_force_n) +
           ", \"overlap_m\": " + number(o.overlap_m) +
           ", \"energy_gain_j\": " + number(o.energy_gain_j) +
           ", \"energy_allowance_j\": " + number(o.energy_allowance_j) +
           ", \"correction_work_j\": " + number(o.correction_work_j) +
           ", \"approach_m_s\": " + number(o.approach_m_s) +
           ", \"rebound_m_s\": " + number(o.rebound_m_s) +
           ", \"lift_m_s\": " + number(o.lift_m_s) +
           ", \"passed_through\": " + (o.passed_through ? "true" : "false") +
           ", \"error\": " + (o.error.empty() ? "null" : quoted(o.error)) +
           ", \"failed_offsets\": " + std::to_string(result.failed_offsets) +
           ", \"pass\": " + (result.failed_offsets == 0 ? "true" : "false") + "}";
}

// Runs every hit under one variant; returns its JSON and prints how many passed.
std::string variant_json(const Variant& variant, const std::vector<Hit>& hits) {
    std::string rows;
    int passed = 0;
    for (const Hit& hit : hits) {
        const HitResult result = hard_hits::run_hit(variant.setup, hit, variant.form);
        passed += result.failed_offsets == 0 ? 1 : 0;
        rows += (rows.empty() ? "" : ",\n") + std::string("    ") + hit_json(hit, result);
    }
    std::printf("%-24s %3d of %zu hits pass\n", variant.name.c_str(), passed, hits.size());
    std::fflush(stdout);
    return "  {\"name\": " + quoted(variant.name) + ", \"change\": " + quoted(variant.change) +
           ",\n   \"settings\": " + settings_json(variant) +
           ",\n   \"passed\": " + std::to_string(passed) + ",\n   \"hits\": [\n" + rows +
           "\n   ]}";
}

// Replaces the file only once the whole text is written.
void write(const std::filesystem::path& path, const std::string& text) {
    const std::filesystem::path partial = path.string() + ".partial";
    std::ofstream file(partial, std::ios::binary | std::ios::trunc);
    file << text;
    file.close();
    if (!file) {
        throw Error("cannot write " + partial.string());
    }
    std::filesystem::rename(partial, path);
}

void report(const std::filesystem::path& repo) {
    const SimulatorSetup shipped = car_without_air(repo);
    const std::vector<Hit> hits = hard_hits::hits(hard_hits::kSpeedsMS);
    std::string runs;
    for (const Variant& variant : variants(shipped)) {
        runs += (runs.empty() ? "" : ",\n") + variant_json(variant, hits);
    }
    const std::string between = variant_json(
        {"shipped_between_speeds", "the shipped settings at the speeds in between", shipped},
        hard_hits::hits(hard_hits::kBetweenSpeedsMS));
    const std::string pieces = variant_json(
        {"shipped_course_pieces", "the shipped settings on the course pieces", shipped},
        hard_hits::piece_hits());
    write(repo / "results/hard_hits.json",
          "{\n \"mujoco\": " + quoted(mj_versionString()) +
              ",\n \"start_offsets\": " + std::to_string(hard_hits::kStartOffsets) +
              ",\n \"variants\": [\n" + runs + "\n ],\n \"between_speeds\":\n" + between +
              ",\n \"course_pieces\":\n" + pieces + "\n}\n");
}

}  // namespace

int main(int argc, char** argv) {
    if (argc != 2) {
        std::fprintf(stderr, "usage: %s <repo root>\n", argv[0]);
        return 2;
    }
    try {
        report(argv[1]);
    } catch (const std::exception& error) {
        std::fprintf(stderr, "hard_hits: %s\n", error.what());
        return 1;
    }
    return 0;
}
