# The kit in C: two Wasm modules without a C library, which import only the functions of the module `nomon`.
#
#   make                 build build/pack.wasm, build/unpack.wasm and build/LICENSE
#   make ZIG=/path/zig   with a Zig that is installed already; another version gives other bytes
#   make clean           remove build/

OUT := build
ZIG ?= ../deps/zig/zig
export ZIG_GLOBAL_CACHE_DIR := $(CURDIR)/$(OUT)/cache
export ZIG_LOCAL_CACHE_DIR := $(ZIG_GLOBAL_CACHE_DIR)

# The runner refuses extended constants.
CFLAGS := -target wasm32-freestanding -O2 -std=c11 -Wall -Wextra -Werror -ffreestanding -fno-builtin -nostdlib \
	-mno-extended-const
LDFLAGS := -Wl,--no-entry -Wl,--export=nomon_run -Wl,--strip-all

all: $(OUT)/LICENSE $(OUT)/pack.wasm $(OUT)/unpack.wasm

$(OUT)/%.wasm: %.c nomon.h | $(ZIG)
	@mkdir -p $(OUT)
	$(ZIG) cc $(CFLAGS) $(LDFLAGS) $< -o $@

$(OUT)/LICENSE: LICENSE
	@mkdir -p $(OUT)
	cp LICENSE $@

../deps/zig/zig:
	../fetch.sh zig ../deps/zig

clean:
	rm -rf $(OUT)

.PHONY: all clean
