.PHONY: env-check bootstrap test-spec test-python test-oracle test-behavioral test-formal test test-fast build grade

# Later tasks add targets here.
#
# Every test target prints its own wall time. `make test-fast` runs the same four targets without
# the tests marked `slow` (real `lake build` runs, the full behavioral suite, the mutants); `make
# test` runs everything. PYTEST_ARGS is appended to every pytest command line.

PYTEST_ARGS ?=

test-spec:
	@s=$$(date +%s); { . scripts/env.sh && cd specification && lake build --wfail SpecTests; }; rc=$$?; \
	echo "[make $@] wall time: $$(( $$(date +%s) - s )) s"; exit $$rc

env-check:
	sh scripts/check_env.sh

bootstrap:
	sh scripts/bootstrap.sh

test-python:
	@s=$$(date +%s); { . scripts/env.sh && python -m pytest tests -q --basetemp="$$AEGIS_BUILD/pytest-python" $(PYTEST_ARGS); }; rc=$$?; \
	echo "[make $@] wall time: $$(( $$(date +%s) - s )) s"; exit $$rc

test-oracle:
	@s=$$(date +%s); { . scripts/env.sh && python -m pytest independent_oracle -q --basetemp="$$AEGIS_BUILD/pytest-oracle" $(PYTEST_ARGS); }; rc=$$?; \
	echo "[make $@] wall time: $$(( $$(date +%s) - s )) s"; exit $$rc

test-behavioral:
	@s=$$(date +%s); { . scripts/env.sh && python -m pytest verifier/behavioral -q --basetemp="$$AEGIS_BUILD/pytest-behavioral" $(PYTEST_ARGS); }; rc=$$?; \
	echo "[make $@] wall time: $$(( $$(date +%s) - s )) s"; exit $$rc

test-formal:
	@s=$$(date +%s); { . scripts/env.sh && python -m pytest verifier/formal -q --basetemp="$$AEGIS_BUILD/pytest-formal" $(PYTEST_ARGS); }; rc=$$?; \
	echo "[make $@] wall time: $$(( $$(date +%s) - s )) s"; exit $$rc

test: test-spec test-python test-oracle test-behavioral test-formal

test-fast:
	@s=$$(date +%s); $(MAKE) PYTEST_ARGS='-m "not slow"' test-spec test-python test-oracle test-behavioral test-formal; rc=$$?; \
	echo "[make $@] wall time: $$(( $$(date +%s) - s )) s"; exit $$rc

# Usage: make build SOL=<solution dir>
build:
	@test -n "$(SOL)" || { echo "usage: make build SOL=<solution dir>" >&2; exit 2; }
	sh scripts/build_solution.sh "$(SOL)"

# Usage: make grade SUB=<submission dir> [OUT=<output dir>]
# Grades the submission in local-authoring mode; the results (reward.json and the logs) go to OUT,
# by default $AEGIS_BUILD/grades/<basename of SUB>.
grade:
	@test -n "$(SUB)" || { echo "usage: make grade SUB=<submission dir> [OUT=<output dir>]" >&2; exit 2; }
	@. scripts/env.sh && out="$${OUT:-$$AEGIS_BUILD/grades/$$(basename "$(SUB)")}" && \
	python -m verifier.formal.grade --submission "$(SUB)" --out-dir "$$out" && \
	echo "results: $$out/reward.json"
