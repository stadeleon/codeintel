# Image of the script tests: the service image plus the tools the host scripts need (curl, jq, make).
# Built by run.sh (needs the network once, for apt); the tests themselves run with `--network none`.
# make: the Demo runner calls the targets of codeintel.mk, and the test of `make -n` references needs the real one.
FROM codeintel-rules:0.2.0
RUN apt-get update && apt-get install -y --no-install-recommends curl jq make \
 && rm -rf /var/lib/apt/lists/*
