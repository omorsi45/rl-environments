.PHONY: env-check bootstrap test-spec test-python test-oracle test-behavioral test build

# Later tasks add targets here.

test-spec:
	. scripts/env.sh && cd specification && lake build --wfail SpecTests

env-check:
	sh scripts/check_env.sh

bootstrap:
	sh scripts/bootstrap.sh

test-python:
	. scripts/env.sh && python -m pytest tests -q --basetemp="$$AEGIS_BUILD/pytest-python"

# test-oracle and test-behavioral succeed while their directory is missing or holds no tests
# yet (pytest exit 5, or no directory); any other failure is reported.
test-oracle:
	. scripts/env.sh && if [ -d independent_oracle ]; then python -m pytest independent_oracle -q --basetemp="$$AEGIS_BUILD/pytest-oracle"; rc=$$?; [ $$rc -eq 0 ] || [ $$rc -eq 5 ] || exit $$rc; else echo "independent_oracle: no tests yet"; fi

test-behavioral:
	. scripts/env.sh && if [ -d verifier/behavioral ]; then python -m pytest verifier/behavioral -q --basetemp="$$AEGIS_BUILD/pytest-behavioral"; rc=$$?; [ $$rc -eq 0 ] || [ $$rc -eq 5 ] || exit $$rc; else echo "verifier/behavioral: no tests yet"; fi

test: test-spec test-python test-oracle test-behavioral

# Usage: make build SOL=<solution dir>
build:
	@test -n "$(SOL)" || { echo "usage: make build SOL=<solution dir>" >&2; exit 2; }
	sh scripts/build_solution.sh "$(SOL)"
