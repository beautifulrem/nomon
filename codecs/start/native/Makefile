# The first codec for native code: two Wasm modules, and two native programs of the same source as their reference.
#
#   make                          all of the following
#   make modules                  fetch what is missing, build the modules, check them and compare their hashes
#   make native                   only the native programs
#   make test                     the tests, which run the modules in the runner of this repository
#   make WASI_SDK=/opt/wasi-sdk   with an SDK that is installed already
#
# xz and Brotli are compiled file by file with the settings below. Their own build scripts never run.

OUT := build
DEPS := deps
WASI_SDK := $(DEPS)/wasi-sdk
PYTHON := uv run --locked python
ROOT := $(abspath ../../..)
XZ := $(DEPS)/xz/src
BROTLI := $(DEPS)/brotli/c
HEADERS := $(wildcard src/*.h)

# The files of each program, without their endings.
xz = $(addprefix xz/, $(1))
brotli = $(addprefix brotli/, $(1))
FILES_both := $(call xz, check/check common/common common/filter_common common/stream_flags_common common/vli_size \
	common/block_util common/index delta/delta_common) \
	$(call brotli, common/constants common/context common/dictionary common/platform common/shared_dictionary \
	common/transform)
FILES_pack := pack log2 $(FILES_both) \
	$(call xz, check/crc32_fast common/stream_buffer_encoder common/block_buffer_encoder common/block_encoder \
	common/block_header_encoder common/filter_encoder common/filter_flags_encoder common/index_encoder \
	common/stream_flags_encoder common/vli_encoder lz/lz_encoder lz/lz_encoder_mf lzma/lzma_encoder \
	lzma/lzma_encoder_optimum_normal lzma/lzma_encoder_optimum_fast lzma/lzma_encoder_presets lzma/lzma2_encoder \
	lzma/fastpos_table rangecoder/price_table delta/delta_encoder) \
	$(call brotli, enc/backward_references enc/backward_references_hq enc/bit_cost enc/block_splitter \
	enc/brotli_bit_stream enc/cluster enc/command enc/compound_dictionary enc/compress_fragment \
	enc/compress_fragment_two_pass enc/dictionary_hash enc/encode enc/encoder_dict enc/entropy_encode enc/fast_log \
	enc/histogram enc/literal_cost enc/memory enc/metablock enc/static_dict enc/static_dict_lut enc/static_init \
	enc/utf8_util)
FILES_unpack := unpack $(FILES_both) \
	$(call xz, check/crc32_small common/stream_buffer_decoder common/stream_decoder common/block_decoder \
	common/block_header_decoder common/filter_decoder common/filter_flags_decoder common/index_hash \
	common/stream_flags_decoder common/vli_decoder lz/lz_decoder lzma/lzma2_decoder lzma/lzma_decoder \
	delta/delta_decoder) \
	$(call brotli, dec/bit_reader dec/decode dec/huffman dec/prefix dec/state dec/static_init)

# The packer is built for speed. The unpacker is built for size, because 1% of it counts in every task: the libraries
# then compute their tables at the start instead of storing them.
FLAGS_pack := -O3
FLAGS_unpack := -Os -DHAVE_SMALL -DHAVE_FUNC_ATTRIBUTE_CONSTRUCTOR -DBROTLI_STATIC_INIT=1

# Nothing may be fused: floating point has to give the same numbers on every processor.
FLAGS := -DNDEBUG -ffp-contract=off -DLZMA_API_STATIC
FLAGS_src := $(FLAGS) -std=c++20 -Wall -Wextra -Wshadow -fno-exceptions -fno-rtti \
	-I$(XZ)/liblzma/api -I$(BROTLI)/include
FLAGS_xz := $(FLAGS) -std=gnu11 -DHAVE_STDBOOL_H -DHAVE__BOOL -DHAVE_STDINT_H -DHAVE_INTTYPES_H -DHAVE_VISIBILITY=0 \
	-DHAVE_CHECK_CRC32 -DHAVE_ENCODER_LZMA1 -DHAVE_ENCODER_LZMA2 -DHAVE_ENCODER_DELTA -DHAVE_MF_BT4 \
	-DHAVE_DECODER_LZMA1 -DHAVE_DECODER_LZMA2 -DHAVE_DECODER_DELTA \
	-DTUKLIB_SYMBOL_PREFIX=lzma_ -DTUKLIB_FAST_UNALIGNED_ACCESS \
	$(addprefix -I$(XZ)/, common $(addprefix liblzma/, api common check lz rangecoder lzma delta simple))
# Brotli weighs costs with logarithms. Those of the C library differ from system to system; src/log2.c does not.
FLAGS_brotli := $(FLAGS) -std=gnu11 -I$(BROTLI)/include -include src/log2.h

CC_native := $(CC)
CXX_native := $(CXX)
# The runner refuses extended constants.
CC_wasm := $(WASI_SDK)/bin/clang --target=wasm32-wasip1 -msimd128 -mno-extended-const
CXX_wasm := $(WASI_SDK)/bin/clang++ --target=wasm32-wasip1 -msimd128 -mno-extended-const
# Left alone, clang would run any wasm-opt that it finds on the machine.
LINK_wasm := --no-wasm-opt -nostartfiles -Wl,--no-entry,--strip-all,--stack-first,-z,stack-size=1048576
SUFFIX_wasm := .wasm
NEEDS_wasm := $(WASI_SDK)

all: modules native test

modules: $(OUT)/pack.wasm $(OUT)/unpack.wasm $(OUT)/LICENSE
	$(PYTHON) check_modules.py $(OUT)/pack.wasm $(OUT)/unpack.wasm
	cd $(OUT) && shasum -a 256 -c $(CURDIR)/MODULES.sha256

native: $(OUT)/pack $(OUT)/unpack

# The tests build the runner of this repository themselves, so that none of them is ever skipped.
test: modules native
	cd $(ROOT) && uv run --locked pytest -q codecs/start/native

# How to build a program (2: pack or unpack) for a target (1: wasm or native).
define PROGRAM
$(OUT)/$(1)-$(2)/xz/%.o: $(XZ)/liblzma/%.c | $(NEEDS_$(1))
	@mkdir -p $$(@D)
	$(CC_$(1)) $(FLAGS_$(2)) $(FLAGS_xz) -c $$< -o $$@
$(OUT)/$(1)-$(2)/brotli/%.o: $(BROTLI)/%.c src/log2.h | $(NEEDS_$(1))
	@mkdir -p $$(@D)
	$(CC_$(1)) $(FLAGS_$(2)) $(FLAGS_brotli) -c $$< -o $$@
$(OUT)/$(1)-$(2)/%.o: src/%.c | $(NEEDS_$(1))
	@mkdir -p $$(@D)
	$(CC_$(1)) $(FLAGS_$(2)) $(FLAGS) -c $$< -o $$@
$(OUT)/$(1)-$(2)/%.o: src/%.cpp $(HEADERS) | $(XZ) $(BROTLI) $(NEEDS_$(1))
	@mkdir -p $$(@D)
	$(CXX_$(1)) $(FLAGS_$(2)) $(FLAGS_src) -c $$< -o $$@
$(OUT)/$(2)$(SUFFIX_$(1)): $(addprefix $(OUT)/$(1)-$(2)/, $(1).o $(FILES_$(2):=.o))
	$(CXX_$(1)) $(LINK_$(1)) $$^ -o $$@
endef
$(foreach target, wasm native, $(foreach program, pack unpack, $(eval $(call PROGRAM,$(target),$(program)))))

# The fourth file of a bundle is its manifest (docs/formats.md, section 3).
$(OUT)/LICENSE: ../../../LICENSE NOTICES
	@mkdir -p $(@D)
	cat $^ > $@

$(XZ)/%.c: | $(XZ) ;
$(BROTLI)/%.c: | $(BROTLI) ;
$(XZ):
	./fetch.sh xz $(DEPS)/xz
$(BROTLI):
	./fetch.sh brotli $(DEPS)/brotli
$(DEPS)/wasi-sdk:
	./fetch.sh wasi-sdk $@

.PHONY: all modules native test
.SECONDARY:
