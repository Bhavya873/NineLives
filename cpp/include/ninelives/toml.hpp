// A strict reader for the part of TOML that configs/*.toml use: comments, [tables],
// [[arrays of tables]] and `key = value` with numbers, booleans, plain strings and arrays.
// Anything else is an error, never silently skipped.
#pragma once

#include <map>
#include <string>
#include <string_view>
#include <variant>
#include <vector>

namespace ninelives::toml {

struct Value {
    std::variant<double, bool, std::string, std::vector<Value>> data;
};

using Table = std::map<std::string, Value, std::less<>>;

struct Document {
    std::map<std::string, Table, std::less<>> tables;
    std::map<std::string, std::vector<Table>, std::less<>> table_arrays;
};

// `file_name` only labels errors. Throws ninelives::Error.
Document parse(std::string_view text, std::string_view file_name);

}  // namespace ninelives::toml
