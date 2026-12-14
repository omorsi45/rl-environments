.PHONY: env-check bootstrap test-spec test-python test-oracle test-behavioral test-formal test test-fast build grade clean-scratch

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

# Removes what test runs create under $AEGIS_BUILD (left behind by an interrupted run or by
# AEGIS_KEEP_SCRATCH=1): fixtures, test builds, grade work directories, pytest's temporary
# directories and the grader's default trusted reference (rebuilt on demand). Nothing else: the
# toolchain and the venv live in the main checkout's toolchain.nosync/, and other builds and logs in
# $AEGIS_BUILD are kept.
clean-scratch:
	@. scripts/env.sh && test -n "$$AEGIS_BUILD" && \
	if [ -d "$$AEGIS_BUILD" ]; then \
		cd "$$AEGIS_BUILD" && \
		rm -rf fixtures audit-mutant-* pytest-* grade-* ref-a-proofs-* ref-a-checks-* p4-engine-a-* \
			p4-toy-* p4-wf-* trusted-ref trusted-ref-* trusted-ref.tmp-* tamper-* test-assemble-* \
			test-assemble-link-* bs-* sorry-* policy-*.json behavioral-* trusted-only oracle_engine_a oracle_engine_b \
			oracle_toy toy_engine_cli down_engine_cli mutants && \
		for m in $$(ls "$$AEGIS_REPO/qa/incorrect_controls"); do rm -rf "./$$m"; done && \
		echo "[make $@] $$(du -sh "$$AEGIS_BUILD" | cut -f1) left in $$AEGIS_BUILD"; \
	fi
