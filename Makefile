BUILD_DIR ?= build
ROUNDS ?= 1
export BUILD_DIR ROUNDS

.NOTPARALLEL:
.PHONY: all verify check proof-check test release dev sanitize stress echo clean faults

all: verify

verify:
	bash tools/build.sh verify

proof-check:
	PYTHON="$(PYTHON)" bash tools/build.sh verify proof-check

check test:
	bash tools/build.sh verify suite
	bash tools/run-tests.sh
	bash tools/run-faults.sh

faults:
	bash tools/run-faults.sh

release:
	bash tools/build.sh release suite
	bash tools/run-tests.sh

dev:
	bash tools/build.sh dev suite
	bash tools/run-tests.sh

sanitize:
	BUILD_DIR="$(BUILD_DIR)/sanitize" CFLAGS="-g -fsanitize=address,undefined -fno-omit-frame-pointer" LDFLAGS="-fsanitize=address,undefined" bash tools/build.sh dev suite
	BUILD_DIR="$(BUILD_DIR)/sanitize" ASAN_OPTIONS="detect_leaks=1:halt_on_error=1" UBSAN_OPTIONS="halt_on_error=1" bash tools/run-tests.sh

stress:
	bash tools/build.sh release suite
	ROUNDS=100 bash tools/run-tests.sh

echo:
	bash tools/build.sh verify examples/echo.rt echo
	"$(BUILD_DIR)/echo"

clean:
	rm -rf -- build

BENCH_ROUNDS ?= 18
BENCH_CPU_ROUNDS ?= 6
BENCH_ARGS ?=
BENCH_OUT ?= $(BUILD_DIR)/bench/results
PYTHON ?= python3

.PHONY: bench bench-build bench-run bench-report bench-check

bench: bench-build
	$(MAKE) bench-run

bench-build:
	PYTHON="$(PYTHON)" bash bench/build.sh

bench-run:
	$(PYTHON) -B bench/run.py --rounds "$(BENCH_ROUNDS)" --out "$(BENCH_OUT)" $(BENCH_ARGS)
	$(PYTHON) -B bench/costs.py "$(BENCH_OUT)" --rounds "$(BENCH_CPU_ROUNDS)"
	$(PYTHON) -B bench/report.py "$(BENCH_OUT)"

bench-report:
	$(PYTHON) -B bench/report.py "$(BENCH_OUT)"

bench-check:
	$(PYTHON) -B -m unittest discover -s bench -p 'test_*.py'
