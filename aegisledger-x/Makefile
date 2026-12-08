.PHONY: env-check bootstrap test-spec

# Later tasks add targets here.

test-spec:
	. scripts/env.sh && cd specification && lake build --wfail SpecTests

env-check:
	sh scripts/check_env.sh

bootstrap:
	sh scripts/bootstrap.sh
