// The one exception type the simulator throws: bad input or a broken simulation.
#pragma once

#include <stdexcept>

namespace ninelives {

class Error : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

}  // namespace ninelives
