# Start-line codec for Android apps: two pure-integer Wasm modules, two native reference programs, and the dated 01-09
# HDiffPatch-as-Wasm fallback bundle.
#
#   make                          all of the following
#   make modules                  fetch what is missing, build the modules, check them and compare their hashes
#   make fallback                 build and check the dated 01-09 HDiffPatch-as-Wasm fallback modules
#   make native                   only the native programs (including dex_check)
#   make test                     the tests, which run the modules in the runner of this repository
#   make WASI_SDK=/opt/wasi-sdk   with an SDK that is installed already

OUT := build
DEPS := deps
WASI_SDK := $(DEPS)/wasi-sdk
PYTHON := uv run --locked python
ROOT := $(abspath ../../..)
NATIVE := ../native/src
XZ := $(DEPS)/xz/src
HDIFF := $(DEPS)/hdiffpatch
HEADERS := $(wildcard src/*.h) $(wildcard $(NATIVE)/*.h)

xz = $(addprefix xz/, $(1))
XZ_both := $(call xz, check/check common/common common/filter_common common/stream_flags_common common/vli_size \
	common/block_util common/index delta/delta_common)
XZ_pack := $(XZ_both) \
	$(call xz, check/crc32_fast common/stream_buffer_encoder common/block_buffer_encoder common/block_encoder \
	common/block_header_encoder common/filter_encoder common/filter_flags_encoder common/index_encoder \
	common/stream_flags_encoder common/vli_encoder lz/lz_encoder lz/lz_encoder_mf lzma/lzma_encoder \
	lzma/lzma_encoder_optimum_normal lzma/lzma_encoder_optimum_fast lzma/lzma_encoder_presets lzma/lzma2_encoder \
	lzma/fastpos_table rangecoder/price_table delta/delta_encoder)
XZ_unpack := $(XZ_both) \
	$(call xz, check/crc32_small common/stream_buffer_decoder common/stream_decoder common/block_decoder \
	common/block_header_decoder common/filter_decoder common/filter_flags_decoder common/index_hash \
	common/stream_flags_decoder common/vli_decoder lz/lz_decoder lzma/lzma2_decoder lzma/lzma_decoder \
	delta/delta_decoder)

FILES_pack := pack $(XZ_pack)
FILES_unpack := unpack $(XZ_unpack)

HDIFF_c := libHDiffPatch/HPatch/patch libHDiffPatch/HDiff/private_diff/limit_mem_diff/adler_roll \
	libHDiffPatch/HPatchLite/hpatch_lite
HDIFF_cpp := libHDiffPatch/HDiff/diff \
	libHDiffPatch/HDiff/private_diff/match_block \
	libHDiffPatch/HDiff/private_diff/bytes_rle \
	libHDiffPatch/HDiff/private_diff/compress_detect \
	libHDiffPatch/HDiff/private_diff/suffix_string \
	libHDiffPatch/HDiff/private_diff/window_diff/window_matcher \
	libHDiffPatch/HDiff/private_diff/window_diff/covers_range \
	libHDiffPatch/HDiff/private_diff/libdivsufsort/divsufsort64 \
	libHDiffPatch/HDiff/private_diff/libdivsufsort/divsufsort \
	libHDiffPatch/HDiff/private_diff/limit_mem_diff/stream_serialize \
	libHDiffPatch/HDiff/private_diff/limit_mem_diff/digest_matcher

FLAGS_pack := -O3
FLAGS_unpack := -Os -DHAVE_SMALL -DHAVE_FUNC_ATTRIBUTE_CONSTRUCTOR
FLAGS_cpp_pack := -O3
FLAGS_cpp_unpack := -O3

INC := $(OUT)/inc
FLAGS := -DNDEBUG -DLZMA_API_STATIC
FLAGS_src := $(FLAGS) -std=c++20 -Wall -Wextra -Wshadow -fno-exceptions -fno-rtti \
	-I$(INC) -I$(XZ)/liblzma/api
FLAGS_xz := $(FLAGS) -std=gnu11 -DHAVE_STDBOOL_H -DHAVE__BOOL -DHAVE_STDINT_H -DHAVE_INTTYPES_H -DHAVE_VISIBILITY=0 \
	-DHAVE_CHECK_CRC32 -DHAVE_ENCODER_LZMA1 -DHAVE_ENCODER_LZMA2 -DHAVE_ENCODER_DELTA -DHAVE_MF_BT4 \
	-DHAVE_DECODER_LZMA1 -DHAVE_DECODER_LZMA2 -DHAVE_DECODER_DELTA \
	-DTUKLIB_SYMBOL_PREFIX=lzma_ -DTUKLIB_FAST_UNALIGNED_ACCESS \
	$(addprefix -I$(XZ)/, common $(addprefix liblzma/, api common check lz rangecoder lzma delta simple))
FLAGS_hdiff_c := $(FLAGS) -std=gnu11 -D_IS_USED_MULTITHREAD=0 -isystem $(HDIFF)
FLAGS_hdiff_cpp := $(FLAGS) -std=c++20 -fno-exceptions -fno-rtti -Wno-nontrivial-memcall -D_IS_USED_MULTITHREAD=0 \
	-isystem $(HDIFF) -I$(INC) -I$(XZ)/liblzma/api -include $(CURDIR)/fallback/no_throw.h

CC_native := $(CC)
CXX_native := $(CXX)
CC_wasm := $(WASI_SDK)/bin/clang --target=wasm32-wasip1 -msimd128 -mno-extended-const
CXX_wasm := $(WASI_SDK)/bin/clang++ --target=wasm32-wasip1 -msimd128 -mno-extended-const
LINK_wasm := --no-wasm-opt -nostartfiles -Wl,--no-entry,--strip-all,--stack-first,-z,stack-size=1048576
SUFFIX_wasm := .wasm
NEEDS_wasm := $(WASI_SDK)

all: modules fallback native test

modules: $(OUT)/pack.wasm $(OUT)/unpack.wasm $(OUT)/LICENSE
	$(PYTHON) check_modules.py $(OUT)/pack.wasm $(OUT)/unpack.wasm
	cd $(OUT) && shasum -a 256 -c $(CURDIR)/MODULES.sha256

fallback: $(OUT)/fallback/pack.wasm $(OUT)/fallback/unpack.wasm $(OUT)/fallback/LICENSE
	$(PYTHON) check_modules.py $(OUT)/fallback/pack.wasm $(OUT)/fallback/unpack.wasm
	cd $(OUT)/fallback && shasum -a 256 -c $(CURDIR)/fallback/MODULES.sha256

native: $(OUT)/pack $(OUT)/unpack $(OUT)/dex_check

test: modules fallback native
	cd $(ROOT) && uv run --locked pytest -q codecs/start/android

$(INC)/.stamp: $(HEADERS)
	@mkdir -p $(INC)
	cp -f $(NATIVE)/*.h src/*.h $(INC)/
	@touch $@

define PROGRAM
$(OUT)/$(1)-$(2)/xz/%.o: $(XZ)/liblzma/%.c | $(NEEDS_$(1))
	@mkdir -p $$(@D)
	$(CC_$(1)) $(FLAGS_$(2)) $(FLAGS_xz) -c $$< -o $$@
$(OUT)/$(1)-$(2)/%.o: src/%.cpp $(INC)/.stamp | $(XZ) $(NEEDS_$(1))
	@mkdir -p $$(@D)
	$(CXX_$(1)) $(FLAGS_cpp_$(2)) $(FLAGS_src) -c $$< -o $$@
$(OUT)/$(1)-$(2)/$(1).o: $(NATIVE)/$(1).cpp $(INC)/.stamp | $(NEEDS_$(1))
	@mkdir -p $$(@D)
	$(CXX_$(1)) $(FLAGS_$(2)) $(FLAGS_src) -c $$< -o $$@
$(OUT)/$(2)$(SUFFIX_$(1)): $(addprefix $(OUT)/$(1)-$(2)/, $(1).o $(FILES_$(2):=.o))
	$(CXX_$(1)) $(LINK_$(1)) $$^ -o $$@
endef
$(foreach target, wasm native, $(foreach program, pack unpack, $(eval $(call PROGRAM,$(target),$(program)))))

# Dated 01-09 HDiffPatch-as-Wasm fallback rules
$(OUT)/fb-c/%.o: $(HDIFF)/%.c | $(HDIFF) $(WASI_SDK)
	@mkdir -p $(@D)
	$(CC_wasm) -Os $(FLAGS_hdiff_c) -c $< -o $@
$(OUT)/fb-cpp/%.o: $(HDIFF)/%.cpp fallback/no_throw.h $(INC)/.stamp | $(HDIFF) $(WASI_SDK)
	@mkdir -p $(@D)
	$(CXX_wasm) -O3 $(FLAGS_hdiff_cpp) -c $< -o $@
$(OUT)/fb-wrap/pack.o: fallback/pack.cpp fallback/no_throw.h $(INC)/.stamp | $(HDIFF) $(XZ) $(WASI_SDK)
	@mkdir -p $(@D)
	$(CXX_wasm) -O3 $(FLAGS_hdiff_cpp) -c $< -o $@
$(OUT)/fb-wrap/unpack.o: fallback/unpack.cpp $(INC)/.stamp | $(HDIFF) $(XZ) $(WASI_SDK)
	@mkdir -p $(@D)
	$(CXX_wasm) -Os $(FLAGS_src) -D_IS_USED_MULTITHREAD=0 -isystem $(HDIFF) -c $< -o $@
$(OUT)/fallback/pack.wasm: $(OUT)/wasm-pack/wasm.o $(OUT)/fb-wrap/pack.o \
	$(addprefix $(OUT)/wasm-pack/, $(XZ_pack:=.o)) \
	$(addprefix $(OUT)/fb-c/, $(HDIFF_c:=.o)) \
	$(addprefix $(OUT)/fb-cpp/, $(HDIFF_cpp:=.o))
	@mkdir -p $(@D)
	$(CXX_wasm) $(LINK_wasm) $^ -o $@
$(OUT)/fallback/unpack.wasm: $(OUT)/wasm-unpack/wasm.o $(OUT)/fb-wrap/unpack.o \
	$(addprefix $(OUT)/wasm-unpack/, $(XZ_unpack:=.o)) \
	$(OUT)/fb-c/libHDiffPatch/HPatch/patch.o
	@mkdir -p $(@D)
	$(CXX_wasm) $(LINK_wasm) $^ -o $@
$(OUT)/fallback/LICENSE: ../../../LICENSE fallback/NOTICES
	@mkdir -p $(@D)
	cat $^ > $@

$(OUT)/dex_check: src/dex_check.cpp $(INC)/.stamp
	@mkdir -p $(@D)
	$(CXX_native) -O3 $(FLAGS_src) $< -o $@

$(OUT)/LICENSE: ../../../LICENSE NOTICES
	@mkdir -p $(@D)
	cat $^ > $@

$(XZ)/%.c: | $(XZ) ;
$(HDIFF)/%.c: | $(HDIFF) ;
$(HDIFF)/%.cpp: | $(HDIFF) ;
$(XZ):
	./fetch.sh xz $(DEPS)/xz
$(HDIFF):
	./fetch.sh hdiffpatch $(DEPS)/hdiffpatch
$(DEPS)/wasi-sdk:
	./fetch.sh wasi-sdk $@

.PHONY: all modules fallback native test
.SECONDARY:
