BUILD_DIR ?= build
ROUNDS ?= 1
export BUILD_DIR ROUNDS

.NOTPARALLEL:
.PHONY: all verify check test release dev sanitize stress echo clean

all: verify

verify:
	bash tools/build.sh verify

check test:
	bash tools/build.sh verify suite
	bash tools/run-tests.sh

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
