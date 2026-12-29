#![cfg_attr(target_arch = "wasm32", no_std)]
#![cfg_attr(target_arch = "wasm32", no_main)]

#[cfg(target_arch = "wasm32")]
static mut BUF: [u8; nomon_kit_rust::CHUNK] = [0; nomon_kit_rust::CHUNK];

#[cfg(target_arch = "wasm32")]
#[unsafe(no_mangle)]
extern "C" fn nomon_run() -> i32 {
    unsafe {
        let buf = &mut *core::ptr::addr_of_mut!(BUF);
        nomon_kit_rust::unpack_with(&nomon_kit_rust::WasmHost, buf)
    }
}

#[cfg(target_arch = "wasm32")]
#[panic_handler]
fn panic(_: &core::panic::PanicInfo) -> ! {
    core::arch::wasm32::unreachable()
}

#[cfg(not(target_arch = "wasm32"))]
fn main() {}
