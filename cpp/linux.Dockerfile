# The C++ tests with GCC in the Ubuntu that GitHub's runners use, plain and sanitized, by the
# steps of scripts/check.sh. The build context is cpp/; the repository is mounted at /repo.
FROM ubuntu:26.04
RUN apt-get update \
  && apt-get install -y --no-install-recommends ca-certificates cmake g++ libprotobuf-dev \
    libzstd-dev make protobuf-compiler python3-dev python3-venv \
  && rm -rf /var/lib/apt/lists/*
# The versions python/requirements-dev.lock pins; python/tests/test_check_script.py compares
# them. That file is not passed to pip here: it adds the PyTorch index.
RUN python3 -m venv /venv \
  && /venv/bin/pip install --no-cache-dir mujoco==4.2.0 numpy==2.5.5 pybind11==3.1.0
ENV NINELIVES_VENV=/venv NINELIVES_BUILD_DIR=/build
CMD ["bash", "-euc", "\
  for step in cpp-build cpp-test cpp-sanitize; do /repo/scripts/check.sh --step $step; done"]
