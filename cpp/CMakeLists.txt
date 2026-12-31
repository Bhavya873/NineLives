# The MuJoCo simulator of the car (docs/adr/004). MuJoCo and pybind11 come from the chosen
# Python's installed packages; nothing is downloaded.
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

enable_testing()
get_filename_component(REPO_ROOT "${CMAKE_CURRENT_SOURCE_DIR}/.." ABSOLUTE)
foreach(name IN ITEMS config actuators trace physics conservation driving batch)
  add_executable(test_${name} tests/test_${name}.cpp)
  target_link_libraries(test_${name} PRIVATE ninelives_batch)
  set_target_properties(test_${name} PROPERTIES BUILD_RPATH "${MUJOCO_RPATH}")
  add_test(NAME ${name} COMMAND test_${name} "${REPO_ROOT}")
endforeach()

if(NINELIVES_PYTHON)
  execute_process(
    COMMAND "${Python_EXECUTABLE}" -m pybind11 --cmakedir
    OUTPUT_VARIABLE pybind11_DIR
    OUTPUT_STRIP_TRAILING_WHITESPACE COMMAND_ERROR_IS_FATAL ANY)
  find_package(pybind11 CONFIG REQUIRED)
  pybind11_add_module(ninelives_mujoco python/module.cpp)
  target_link_libraries(ninelives_mujoco PRIVATE ninelives_batch)
  set_target_properties(ninelives_mujoco PROPERTIES
    BUILD_RPATH "${MUJOCO_RPATH}"
    LIBRARY_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/python")
  add_test(NAME python_module
    COMMAND "${Python_EXECUTABLE}" "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_module.py")
  set_tests_properties(python_module PROPERTIES
    ENVIRONMENT "PYTHONPATH=${CMAKE_BINARY_DIR}/python")
endif()
