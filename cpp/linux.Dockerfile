# The C++ tests with GCC in the Ubuntu that GitHub's runners use, plain and sanitized, as
# scripts/check.sh runs them. The build context is cpp/; the repository is mounted at /repo.
FROM ubuntu:26.04
RUN apt-get update \
  && apt-get install -y --no-install-recommends ca-certificates cmake g++ libprotobuf-dev \
    libzstd-dev make protobuf-compiler python3-dev python3-venv \
  && rm -rf /var/lib/apt/lists/*
# The versions python/requirements-dev.lock pins; python/tests/test_check_script.py compares
# them. That file is not passed to pip here: it adds the PyTorch index.
RUN python3 -m venv /venv \
  && /venv/bin/pip install --no-cache-dir mujoco==4.2.0 numpy==2.5.4 pybind11==3.1.0
CMD ["bash", "-euc", "\
  cmake -S /repo/cpp -B /build/plain -DPython_EXECUTABLE=/venv/bin/python; \
  cmake --build /build/plain -j \"$(nproc)\"; \
  ctest --test-dir /build/plain --output-on-failure; \
  cmake -S /repo/cpp -B /build/sanitize -DPython_EXECUTABLE=/venv/bin/python \
    -DNINELIVES_SANITIZE=ON -DNINELIVES_PYTHON=OFF -DCMAKE_BUILD_TYPE=Debug; \
  cmake --build /build/sanitize -j \"$(nproc)\"; \
  ctest --test-dir /build/sanitize --output-on-failure"]
