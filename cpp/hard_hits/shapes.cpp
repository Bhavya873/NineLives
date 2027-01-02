#include "shapes.hpp"

#include <algorithm>
#include <cmath>

#include "ninelives/error.hpp"
#include "ninelives/toml.hpp"

namespace hard_hits {
namespace {

using ninelives::Error;
using ninelives::Hull;
using ninelives::toml::Table;
using ninelives::toml::Value;
using Array = std::vector<Value>;

constexpr double kShapesVersion = 1.0;
// A unit normal's length, and its lean along +X, may be off by the exporter's rounding.
constexpr double kNormalTolerance = 1e-5;

// One table of the file, naming itself in every error.
class Reader {
public:
    Reader(const Table& table, std::string place) : table_(table), place_(std::move(place)) {}

    [[noreturn]] void refuse(const std::string& problem) const {
        throw Error(place_ + ": " + problem);
    }

    template <typename T>
    const T& get(const std::string& key) {
        const auto found = table_.find(key);
        if (found == table_.end()) {
            refuse("is missing " + key);
        }
        ++read_;
        return as<T>(found->second, key);
    }

    template <typename T>
    const T& as(const Value& value, const std::string& key) const {
        const T* typed = std::get_if<T>(&value.data);
        if (typed == nullptr) {
            refuse(key + " has the wrong type");
        }
        return *typed;
    }

    // Three finite numbers.
    Vec3 point(const Value& value, const std::string& key) const {
        const Array& items = as<Array>(value, key);
        if (items.size() != 3) {
            refuse(key + " needs points of three numbers");
        }
        Vec3 result{};
        for (std::size_t i = 0; i < 3; ++i) {
            result[i] = as<double>(items[i], key);
            if (!std::isfinite(result[i])) {
                refuse(key + " holds a number that is not finite");
            }
        }
        return result;
    }

    // Every key of the table has been read.
    void done() const {
        if (read_ != table_.size()) {
            refuse("has a key this file does not use");
        }
    }

private:
    const Table& table_;
    std::string place_;
    std::size_t read_ = 0;
};

std::vector<ninelives::Solid> read_hulls(Reader& reader) {
    std::vector<ninelives::Solid> hulls;
    for (const Value& item : reader.get<Array>("hulls")) {
        Hull hull;
        for (const Value& corner : reader.as<Array>(item, "hulls")) {
            hull.points_m.push_back(reader.point(corner, "hulls"));
        }
        if (hull.points_m.size() < 4) {
            reader.refuse("a hull needs at least four points");
        }
        hulls.emplace_back(std::move(hull));
    }
    if (hulls.empty()) {
        reader.refuse("hulls is empty");
    }
    return hulls;
}

std::vector<Vec3> read_normals(Reader& reader) {
    std::vector<Vec3> normals;
    for (const Value& item : reader.get<Array>("normals")) {
        const Vec3 normal = reader.point(item, "normals");
        if (std::abs(std::hypot(normal[0], normal[1], normal[2]) - 1.0) > kNormalTolerance) {
            reader.refuse("a normal is not of length 1");
        }
        if (normal[0] > kNormalTolerance) {
            reader.refuse("a normal leans along +X");
        }
        normals.push_back(normal);
    }
    return normals;
}

AttitudeSet read_attitudes(Reader& reader) {
    const std::string& name = reader.get<std::string>("attitudes");
    if (name == "slope") {
        return AttitudeSet::slope;
    }
    if (name == "kicker") {
        return AttitudeSet::kicker;
    }
    reader.refuse("attitudes must be \"slope\" or \"kicker\", not \"" + name + "\"");
}

// The variation this table belongs to, by its obstacle and variation names.
Variation& variation_of(Reader& reader, Shapes& shapes) {
    const std::string& obstacle = reader.get<std::string>("obstacle");
    const std::string& name = reader.get<std::string>("variation");
    const auto found = std::find_if(
        shapes.variations.begin(), shapes.variations.end(),
        [&](const Variation& v) { return v.obstacle == obstacle && v.name == name; });
    if (found == shapes.variations.end()) {
        reader.refuse("no [[variations]] table lists " + obstacle + "/" + name);
    }
    return *found;
}

void read_shape(Reader& reader, Shapes& shapes) {
    Variation& variation = variation_of(reader, shapes);
    Shape shape;
    shape.obstacle.name = reader.get<std::string>("name");
    shape.attitudes = read_attitudes(reader);
    shape.side = reader.get<double>("side");
    if (shape.side != 1.0 && shape.side != -1.0) {
        reader.refuse("side must be 1 or -1");
    }
    shape.obstacle.last_climb_m = reader.get<double>("last_climb_m");
    if (!(shape.obstacle.last_climb_m >= 0.0 && std::isfinite(shape.obstacle.last_climb_m))) {
        reader.refuse("last_climb_m must be zero or more");
    }
    const double dropped = reader.get<double>("dropped_normals");
    if (!(dropped >= 0.0 && dropped <= 1e6 && dropped == std::floor(dropped))) {
        reader.refuse("dropped_normals must be a count");
    }
    shape.dropped_normals = static_cast<int>(dropped);
    shape.obstacle.built = read_hulls(reader);
    shape.obstacle.slope_normals = read_normals(reader);
    reader.done();
    variation.shapes.push_back(std::move(shape));
}

void read_variations(const ninelives::toml::Document& document, const std::string& file,
                     Shapes& shapes) {
    const auto found = document.table_arrays.find("variations");
    if (found == document.table_arrays.end()) {
        throw Error(file + ": holds no [[variations]]");
    }
    for (const Table& table : found->second) {
        Reader reader(table, file + " [[variations]]");
        Variation variation{.obstacle = reader.get<std::string>("obstacle"),
                            .name = reader.get<std::string>("variation"),
                            .shapes = {}};
        reader.done();
        shapes.variations.push_back(std::move(variation));
    }
}

void refuse_unknown_tables(const ninelives::toml::Document& document, const std::string& file) {
    for (const auto& [name, table] : document.tables) {
        if (!name.empty()) {
            throw Error(file + ": has no use for the table [" + name + "]");
        }
    }
    for (const auto& [name, tables] : document.table_arrays) {
        if (name != "variations" && name != "throws") {
            throw Error(file + ": has no use for [[" + name + "]]");
        }
    }
}

std::vector<Attitude> attitudes_of(const Shape& shape) {
    std::vector<Attitude> attitudes =
        shape.attitudes == AttitudeSet::slope ? slope_attitudes() : kicker_attitudes();
    for (Attitude& attitude : attitudes) {
        attitude.yaw_deg *= shape.side;
        attitude.roll_deg *= shape.side;
        attitude.lateral_m *= shape.side;
    }
    return attitudes;
}

}  // namespace

Shapes parse_shapes(std::string_view text, std::string_view file_name) {
    const std::string file(file_name);
    const ninelives::toml::Document document = ninelives::toml::parse(text, file_name);
    refuse_unknown_tables(document, file);
    const auto root = document.tables.find("");
    if (root == document.tables.end()) {
        throw Error(file + ": is empty");
    }
    Reader header(root->second, file);
    if (header.get<double>("version") != kShapesVersion) {
        header.refuse("version must be 1");
    }
    Shapes shapes{.hash = header.get<std::string>("shapes_hash"), .variations = {}};
    header.done();
    read_variations(document, file, shapes);
    const auto throws = document.table_arrays.find("throws");
    if (throws != document.table_arrays.end()) {
        for (std::size_t i = 0; i < throws->second.size(); ++i) {
            Reader reader(throws->second[i], file + " [[throws]] " + std::to_string(i + 1));
            read_shape(reader, shapes);
        }
    }
    return shapes;
}

std::vector<Hit> variation_hits(const Variation& variation) {
    std::vector<Hit> list;
    for (const Shape& shape : variation.shapes) {
        const std::vector<Hit> added =
            at_every_speed(shape.obstacle, attitudes_of(shape), kPieceSpeedsMS);
        list.insert(list.end(), added.begin(), added.end());
    }
    return list;
}

}  // namespace hard_hits
