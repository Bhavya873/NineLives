// Owning pointers for every MuJoCo object the simulator creates.
#pragma once

#include <mujoco/mujoco.h>

#include <memory>

namespace ninelives {

struct SpecDeleter {
    void operator()(mjSpec* spec) const { mj_deleteSpec(spec); }
};
struct ModelDeleter {
    void operator()(mjModel* model) const { mj_deleteModel(model); }
};
struct DataDeleter {
    void operator()(mjData* data) const { mj_deleteData(data); }
};

using SpecPtr = std::unique_ptr<mjSpec, SpecDeleter>;
using ModelPtr = std::unique_ptr<mjModel, ModelDeleter>;
using DataPtr = std::unique_ptr<mjData, DataDeleter>;

}  // namespace ninelives
