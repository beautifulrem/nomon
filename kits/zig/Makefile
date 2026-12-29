# The kit in Zig: two Wasm modules without the standard library, which import only the functions of the module `nomon`.
#
#   make                 build build/pack.wasm, build/unpack.wasm and build/LICENSE
#   make ZIG=/path/zig   with a Zig that is installed already; another version gives other bytes
#   make clean           remove build/

OUT := build
ZIG ?= ../deps/zig/zig
export ZIG_GLOBAL_CACHE_DIR := $(CURDIR)/$(OUT)/cache
export ZIG_LOCAL_CACHE_DIR := $(ZIG_GLOBAL_CACHE_DIR)

# The runner refuses extended constants.
ZIG_FLAGS := -target wasm32-freestanding -mcpu=generic-extended_const -O ReleaseSmall -fno-entry -fstrip \
	--export=nomon_run --export-memory

all: $(OUT)/LICENSE $(OUT)/pack.wasm $(OUT)/unpack.wasm

$(OUT)/%.wasm: %.zig nomon.zig | $(ZIG)
	@mkdir -p $(OUT)
	$(ZIG) build-exe $(ZIG_FLAGS) -femit-bin=$@ $<

$(OUT)/LICENSE: LICENSE
	@mkdir -p $(OUT)
	cp LICENSE $@

../deps/zig/zig:
	../fetch.sh zig ../deps/zig

clean:
	rm -rf $(OUT)

.PHONY: all clean
