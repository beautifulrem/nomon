# Two of the small modules of this folder as a codec that our hostile miners enter. The .wasm
# files are the texts beside them, translated; runner/tests/suite/hostile.rs compares them.
build/LICENSE: LICENSE | build
	cp $< $@
build/pack.wasm: ../$(PACK).wasm | build
	cp $< $@
build/unpack.wasm: ../$(UNPACK).wasm | build
	cp $< $@
build:
	mkdir -p $@
