// A small recursive-descent reader for the TOML subset in toml.hpp.
#include "ninelives/toml.hpp"

#include <cctype>
#include <cstdio>
#include <limits>
#include <locale>
#include <sstream>
#include <utility>

#include "ninelives/error.hpp"

namespace ninelives::toml {
namespace {

bool is_key_char(char c) {
    return std::isalnum(static_cast<unsigned char>(c)) != 0 || c == '_' || c == '-';
}

bool is_number_char(char c) {
    return std::isalnum(static_cast<unsigned char>(c)) != 0 || c == '+' || c == '-' || c == '.' ||
           c == '_';
}

class Parser {
public:
    Parser(std::string_view text, std::string_view file_name) : text_(text), file_(file_name) {}

    Document run() {
        Table* table = &document_.tables[""];
        for (skip_blank_lines(); !done(); skip_blank_lines()) {
            if (peek() == '[') {
                table = &header();
            } else {
                entry(*table);
            }
            end_of_line();
        }
        return std::move(document_);
    }

private:
    [[noreturn]] void fail(const std::string& problem) const {
        throw Error(std::string(file_) + " line " + std::to_string(line_) + ": " + problem);
    }

    bool done() const { return at_ >= text_.size(); }
    char peek() const { return done() ? '\0' : text_[at_]; }

    bool take(char wanted) {
        if (peek() != wanted) {
            return false;
        }
        ++at_;
        return true;
    }

    void expect(char wanted) {
        if (!take(wanted)) {
            fail(std::string("expected '") + wanted + "'");
        }
    }

    void skip_spaces_and_comment() {
        while (peek() == ' ' || peek() == '\t' || peek() == '\r') {
            ++at_;
        }
        if (peek() == '#') {
            while (!done() && peek() != '\n') {
                ++at_;
            }
        }
    }

    void skip_blank_lines() {
        skip_spaces_and_comment();
        while (take('\n')) {
            ++line_;
            skip_spaces_and_comment();
        }
    }

    void end_of_line() {
        skip_spaces_and_comment();
        if (!done() && peek() != '\n') {
            fail("unexpected text after the value");
        }
    }

    std::string word(bool (*accepts)(char), const char* what) {
        const std::size_t start = at_;
        while (!done() && accepts(peek())) {
            ++at_;
        }
        if (at_ == start) {
            fail(std::string("expected ") + what);
        }
        return std::string(text_.substr(start, at_ - start));
    }

    Table& header() {
        expect('[');
        const bool is_array = take('[');
        std::string name = word(is_key_char, "a table name");
        while (take('.')) {
            name += '.' + word(is_key_char, "a table name");
        }
        expect(']');
        if (is_array) {
            expect(']');
            return document_.table_arrays[name].emplace_back();
        }
        const auto [place, added] = document_.tables.try_emplace(name);
        if (!added) {
            fail("table [" + name + "] appears twice");
        }
        return place->second;
    }

    void entry(Table& table) {
        const std::string key = word(is_key_char, "a key");
        skip_spaces_and_comment();
        expect('=');
        skip_spaces_and_comment();
        if (!table.try_emplace(key, value(0)).second) {
            fail("key '" + key + "' appears twice");
        }
    }

    Value value(int depth) {
        if (peek() == '"') {
            return Value{quoted()};
        }
        if (peek() == '[') {
            return Value{array(depth + 1)};
        }
        const std::string token = word(is_number_char, "a value");
        if (token == "true" || token == "false") {
            return Value{token == "true"};
        }
        return Value{number(token)};
    }

    std::string quoted() {
        expect('"');
        const std::size_t start = at_;
        while (!done() && peek() != '"' && peek() != '\n') {
            if (peek() == '\\') {
                fail("escapes in strings are not supported");
            }
            ++at_;
        }
        const std::string content(text_.substr(start, at_ - start));
        expect('"');
        return content;
    }

    std::vector<Value> array(int depth) {
        constexpr int kMaxDepth = 4;
        if (depth > kMaxDepth) {
            fail("arrays are nested too deeply");
        }
        expect('[');
        std::vector<Value> items;
        for (skip_blank_lines(); !take(']'); skip_blank_lines()) {
            items.push_back(value(depth));
            skip_blank_lines();
            if (!take(',') && peek() != ']') {
                fail("expected ',' or ']' in an array");
            }
        }
        return items;
    }

    double number(const std::string& token) const {
        const bool signed_token = token[0] == '+' || token[0] == '-';
        const std::string body = token.substr(signed_token ? 1 : 0);
        const double sign = token[0] == '-' ? -1.0 : 1.0;
        if (body == "inf") {
            return sign * std::numeric_limits<double>::infinity();
        }
        if (body == "nan") {
            return std::numeric_limits<double>::quiet_NaN();
        }
        // The classic locale always reads "." as the decimal point.
        std::istringstream stream(body);
        stream.imbue(std::locale::classic());
        double result = 0.0;
        // The stream alone would also read hexadecimal.
        const bool decimal = !body.empty() &&
                             std::isdigit(static_cast<unsigned char>(body[0])) != 0 &&
                             body.find_first_not_of("0123456789.eE+-") == std::string::npos;
        if (!decimal || !(stream >> result) || stream.peek() != EOF) {
            fail("'" + token + "' is not a value this reader knows");
        }
        return sign * result;
    }

    std::string_view text_;
    std::string_view file_;
    std::size_t at_ = 0;
    int line_ = 1;
    Document document_;
};

}  // namespace

Document parse(std::string_view text, std::string_view file_name) {
    return Parser(text, file_name).run();
}

}  // namespace ninelives::toml
