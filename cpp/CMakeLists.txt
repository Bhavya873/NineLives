# The MuJoCo simulator of the car (docs/adr/004). MuJoCo and pybind11 come from the chosen
# Python's installed packages; protobuf and zstd from the system (Homebrew, or apt's
# libprotobuf-dev, protobuf-compiler and libzstd-dev). The only download is the pinned MCAP
# headers, on the first configure.
#
#   cmake -S cpp -B build/cpp -DPython_EXECUTABLE=$PWD/.venv/bin/python
#   cmake --build build/cpp -j && ctest --test-dir build/cpp --output-on-failure
cmake_minimum_required(VERSION 3.25)
project(ninelives_mujoco LANGUAGES CXX)

option(NINELIVES_SANITIZE "Build with AddressSanitizer and UndefinedBehaviorSanitizer" OFF)
option(NINELIVES_TSAN "Build with ThreadSanitizer" OFF)
option(NINELIVES_PYTHON "Build the Python module" ON)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()
# The same source gives the same floating-point operations on every compiler.
add_compile_options(-Wall -Wextra -Wpedantic -Wshadow -Wconversion -Werror -ffp-contract=off)
if(NINELIVES_SANITIZE)
  add_compile_options(-fsanitize=address,undefined -fno-sanitize-recover=all
                      -fno-omit-frame-pointer -g)
  add_link_options(-fsanitize=address,undefined)
endif()

if(NINELIVES_TSAN)
  if(NINELIVES_SANITIZE)
    message(FATAL_ERROR "NINELIVES_TSAN and NINELIVES_SANITIZE cannot be used together")
  endif()
  add_compile_options(-fsanitize=thread -fno-omit-frame-pointer -g)
  add_link_options(-fsanitize=thread)
endif()

# The sanitizers miss a read past the end of a span or string that stays inside a larger
# buffer; the standard library's own checks stop it. GCC's library reads the first name,
# Apple's the second. Release builds have neither, so their speed is unchanged.
if(NINELIVES_SANITIZE OR NINELIVES_TSAN)
  add_compile_definitions(_GLIBCXX_ASSERTIONS
                          _LIBCPP_HARDENING_MODE=_LIBCPP_HARDENING_MODE_DEBUG)
endif()

find_package(Python REQUIRED COMPONENTS Interpreter Development.Module)
execute_process(
  COMMAND "${Python_EXECUTABLE}" -c "import mujoco, pathlib; print(pathlib.Path(mujoco.__file__).parent)"
  OUTPUT_VARIABLE MUJOCO_DIR
  OUTPUT_STRIP_TRAILING_WHITESPACE COMMAND_ERROR_IS_FATAL ANY)
if(APPLE)
  file(GLOB MUJOCO_LIBRARY "${MUJOCO_DIR}/libmujoco.[0-9]*.dylib")
else()
  file(GLOB MUJOCO_LIBRARY "${MUJOCO_DIR}/libmujoco.so.[0-9]*")
endif()
if(NOT MUJOCO_LIBRARY)
  message(FATAL_ERROR "No MuJoCo library in ${MUJOCO_DIR}")
endif()

add_library(mujoco_runtime SHARED IMPORTED)
set_target_properties(mujoco_runtime PROPERTIES
  IMPORTED_LOCATION "${MUJOCO_LIBRARY}"
  INTERFACE_INCLUDE_DIRECTORIES "${MUJOCO_DIR}/include")
if(APPLE)
  # The wheel's library asks to be found inside a framework that the wheel does not ship.
  get_filename_component(MUJOCO_NAME "${MUJOCO_LIBRARY}" NAME)
  set(FRAMEWORK_DIR "${CMAKE_BINARY_DIR}/mujoco.framework/Versions/A")
  file(MAKE_DIRECTORY "${FRAMEWORK_DIR}")
  file(CREATE_LINK "${MUJOCO_LIBRARY}" "${FRAMEWORK_DIR}/${MUJOCO_NAME}" SYMBOLIC)
  set(MUJOCO_RPATH "${CMAKE_BINARY_DIR}")
else()
  set(MUJOCO_RPATH "${MUJOCO_DIR}")
endif()

# Keep free of Python, threads, file access and platform calls: the game may use it.
add_library(ninelives_core STATIC
  src/actuators.cpp
  src/car_model.cpp
  src/config.cpp
  src/drive.cpp
  src/pressure_air.cpp
  src/simulator.cpp
  src/toml.cpp
  src/wind.cpp)
target_include_directories(ninelives_core PUBLIC include)
target_link_libraries(ninelives_core PUBLIC mujoco_runtime)
set_target_properties(ninelives_core PROPERTIES BUILD_RPATH "${MUJOCO_RPATH}")

# The batch adds threads, which the core must not have.
find_package(Threads REQUIRED)
add_library(ninelives_batch STATIC src/batch.cpp src/thread_pool.cpp)
target_link_libraries(ninelives_batch PUBLIC ninelives_core Threads::Threads)

# The recorder (docs/recording.md) adds protobuf, zstd, MCAP and file writing.
include(FetchContent)
FetchContent_Declare(mcap
  URL https://github.com/foxglove/mcap/archive/9b4d3e36c7f7742541df33e0cff35c95de6af2a1.tar.gz
  URL_HASH SHA256=8143569e8a641200b8ff64a90ababbcd53cbc1e0f49d910c1aae32808847acda
  DOWNLOAD_EXTRACT_TIMESTAMP TRUE
  # Headers only: the archive's root has no CMakeLists.txt to add.
  SOURCE_SUBDIR cpp/mcap/include)
FetchContent_MakeAvailable(mcap)

# Newer protobuf ships a CMake config that names its own dependencies; older ones do not.
find_package(Protobuf CONFIG QUIET)
if(NOT Protobuf_FOUND)
  find_package(Protobuf REQUIRED)
endif()
find_library(ZSTD_LIBRARY zstd REQUIRED)
find_path(ZSTD_INCLUDE_DIR zstd.h REQUIRED)

set(PROTO_DIR "${CMAKE_CURRENT_SOURCE_DIR}/proto")
set(PROTO_OUT "${CMAKE_CURRENT_BINARY_DIR}/proto")
set(PROTO_NAMES
  foxglove/Vector3 foxglove/Quaternion foxglove/FrameTransform
  ninelives/recording/v1/recording)
set(PROTO_SOURCES)
foreach(name IN LISTS PROTO_NAMES)
  add_custom_command(
    OUTPUT "${PROTO_OUT}/${name}.pb.cc" "${PROTO_OUT}/${name}.pb.h"
    COMMAND "${CMAKE_COMMAND}" -E make_directory "${PROTO_OUT}"
    COMMAND protobuf::protoc "--proto_path=${PROTO_DIR}" "--cpp_out=${PROTO_OUT}"
            "${PROTO_DIR}/${name}.proto"
    DEPENDS "${PROTO_DIR}/${name}.proto"
    VERBATIM)
  list(APPEND PROTO_SOURCES "${PROTO_OUT}/${name}.pb.cc")
endforeach()
add_library(ninelives_proto STATIC ${PROTO_SOURCES})
# Generated code is not held to this project's warnings.
target_compile_options(ninelives_proto PRIVATE -w)
target_include_directories(ninelives_proto SYSTEM PUBLIC "${PROTO_OUT}")
target_link_libraries(ninelives_proto PUBLIC protobuf::libprotobuf)
if(NINELIVES_SANITIZE)
  # Under ASan protobuf's headers lay messages out differently from the system library,
  # which is built without it; this is protobuf's switch back to the library's layout.
  target_compile_definitions(ninelives_proto PUBLIC PROTOBUF_MESSAGE_GLOBALS_TEMPORARY_OPTOUT)
endif()

add_library(ninelives_recorder STATIC src/recorder.cpp)
target_include_directories(ninelives_recorder SYSTEM PRIVATE
  "${mcap_SOURCE_DIR}/cpp/mcap/include" "${ZSTD_INCLUDE_DIR}")
target_compile_definitions(ninelives_recorder PRIVATE MCAP_COMPRESSION_NO_LZ4)
target_include_directories(ninelives_recorder PUBLIC include)
target_link_libraries(ninelives_recorder
  PUBLIC ninelives_proto Threads::Threads
  PRIVATE "${ZSTD_LIBRARY}")

# The hard hits (docs/research/hard-hits.md): the list, the rules and the measurement,
# used by the report and by its test.
add_library(ninelives_hard_hits STATIC
  hard_hits/hits.cpp hard_hits/run.cpp hard_hits/shapes.cpp)
target_include_directories(ninelives_hard_hits PUBLIC hard_hits tests)
target_link_libraries(ninelives_hard_hits PUBLIC ninelives_core)
add_executable(hard_hits hard_hits/main.cpp)
target_link_libraries(hard_hits PRIVATE ninelives_hard_hits ninelives_batch)
set_target_properties(hard_hits PROPERTIES BUILD_RPATH "${MUJOCO_RPATH}")

enable_testing()
get_filename_component(REPO_ROOT "${CMAKE_CURRENT_SOURCE_DIR}/.." ABSOLUTE)
foreach(name IN ITEMS config actuators trace physics conservation driving batch drawn_car recorder
                      pressure_air)
  add_executable(test_${name} tests/test_${name}.cpp)
  target_link_libraries(test_${name} PRIVATE ninelives_batch ninelives_recorder)
  set_target_properties(test_${name} PROPERTIES BUILD_RPATH "${MUJOCO_RPATH}")
  add_test(NAME ${name} COMMAND test_${name} "${REPO_ROOT}")
endforeach()

# The ramp of its course tests is the hard hits' one.
target_link_libraries(test_batch PRIVATE ninelives_hard_hits)

add_executable(test_hard_hits tests/test_hard_hits.cpp)
target_link_libraries(test_hard_hits PRIVATE ninelives_hard_hits)
set_target_properties(test_hard_hits PROPERTIES BUILD_RPATH "${MUJOCO_RPATH}")
add_test(NAME hard_hits COMMAND test_hard_hits "${REPO_ROOT}")

if(NINELIVES_PYTHON)
  execute_process(
    COMMAND "${Python_EXECUTABLE}" -m pybind11 --cmakedir
    OUTPUT_VARIABLE pybind11_DIR
    OUTPUT_STRIP_TRAILING_WHITESPACE COMMAND_ERROR_IS_FATAL ANY)
  find_package(pybind11 CONFIG REQUIRED)
  pybind11_add_module(ninelives_mujoco python/module.cpp)
  target_link_libraries(ninelives_mujoco PRIVATE ninelives_batch ninelives_recorder)
  set_target_properties(ninelives_mujoco PROPERTIES
    BUILD_RPATH "${MUJOCO_RPATH}"
    LIBRARY_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/python")
  add_test(NAME python_module
    COMMAND "${Python_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_module.py")
  set_tests_properties(python_module PROPERTIES
    ENVIRONMENT "PYTHONPATH=${CMAKE_BINARY_DIR}/python")
endif()
