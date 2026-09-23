.PHONY: test lint py38 py39 py311

# Resolve Python 3.8/3.9/3.11 interpreters to run the gate under:
#   1. python3.<minor> on PATH
#   2. `uv python find 3.<minor>` (a uv-managed install not on PATH)
#   3. fail with guidance
UV := $(shell command -v uv 2>/dev/null || echo $(HOME)/.local/bin/uv)
PY38 := $(shell command -v python3.8 2>/dev/null || $(UV) python find 3.8 2>/dev/null)
PY39 := $(shell command -v python3.9 2>/dev/null || $(UV) python find 3.9 2>/dev/null)
PY311 := $(shell command -v python3.11 2>/dev/null || $(UV) python find 3.11 2>/dev/null)

# Prefer a dedicated test venv (has pytest installed) when present; otherwise
# fall back to the bare interpreter (compileall/check_imports need no deps).
PY38_TEST := $(shell [ -x .venv38/bin/python ] && echo .venv38/bin/python || echo $(PY38))
PY39_TEST := $(shell [ -x .venv39/bin/python ] && echo .venv39/bin/python || echo $(PY39))
PY311_TEST := $(shell [ -x .venv311/bin/python ] && echo .venv311/bin/python || echo $(PY311))

# Default-interpreter run: prefer the project's .venv (has pytest installed)
# over a bare `python3`, which may not exist on PATH at all.
PY_DEFAULT := $(shell [ -x .venv/bin/python ] && echo .venv/bin/python || echo python3)

py38:
	@[ -n "$(PY38)" ] || { echo "python3.8 not found; run: uv python install 3.8 && uv venv --python 3.8 .venv38 && uv pip install --python .venv38/bin/python -e '.[test]'"; exit 1; }

py39:
	@[ -n "$(PY39)" ] || { echo "python3.9 not found; run: uv python install 3.9 && uv venv --python 3.9 .venv39 && uv pip install --python .venv39/bin/python -e '.[test]'"; exit 1; }

py311:
	@[ -n "$(PY311)" ] || { echo "python3.11 not found; run: uv python install 3.11 && uv venv --python 3.11 .venv311 && uv pip install --python .venv311/bin/python -e '.[test]'"; exit 1; }

# `make gate` is THE routine gate: the WHOLE suite on the syntax floor. Running a subset of directories
# is not a gate -- for months the habit was four of eleven, and a broken installer test sat undetected in
# one of the seven that were skipped (X5, 2026-09-23).
.PHONY: gate
gate: export OPENACE_REQUIRE_UPSTREAM_EMULATOR=1
gate: py38
	$(PY38_TEST) -m pytest -q

# 3.8 is the syntax floor, 3.9 is the ZR-Ultra's klippy-env, 3.11 is what Moonraker reports on the U1.
# OPENACE_REQUIRE_UPSTREAM_EMULATOR turns a missing ACEResearch checkout into a failure rather than a
# skip: after task 3 the V1 baseline is part of the gate (R14).
test: export OPENACE_REQUIRE_UPSTREAM_EMULATOR=1
test: py38 py39 py311
	$(PY38_TEST) -m pytest -q
	$(PY39_TEST) -m pytest -q
	$(PY311_TEST) -m pytest -q
	$(PY_DEFAULT) -m pytest -q

# The three gates report separately, because they fail for different reasons and a single number hides
# which (R14): the phase-2 extraction must stay behaviour-identical, the full-extra integration exercises
# the composed runtime, and the pure suites must never need Klipper or a serial port.
.PHONY: gate-extraction gate-integration gate-pure
gate-extraction:
	$(PY_DEFAULT) -m pytest -q tests/binding tests/klipper/test_commands.py \
		tests/klipper/test_lifecycle.py tests/klipper/test_temp_wrapper.py \
		tests/klipper/test_publisher.py tests/klipper/test_ownership.py \
		tests/klipper/test_openace_load.py tests/klipper/test_u1_profile.py
gate-integration:
	$(PY_DEFAULT) -m pytest -q tests/klipper/test_full_extra.py tests/klipper/test_runtime_reactor.py \
		tests/klipper/test_zr_ultra_printer.py tests/klipper/test_unit_identity.py
gate-pure:
	$(PY_DEFAULT) -m pytest -q tests/model tests/protocol tests/coordinator tests/emulator tests/lint

lint: py38
	$(PY38) -m compileall -q openace tests klipper install scripts
	$(PY38) scripts/check_imports.py openace --allow-in serial=openace/transport/serial_port.py
	$(PY38) scripts/check_imports.py klipper --forbid serial
	$(PY_DEFAULT) scripts/verify_plan_correspondence.py --work . --check-tree
	@if grep -rn "bash -c" install; then echo "install scripts must pass paths as arguments, not interpolate them into a shell string"; exit 1; fi
	bash -n install/install.sh && bash -n install/uninstall.sh
