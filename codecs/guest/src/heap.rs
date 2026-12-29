//! Memory for `alloc` inside a module.
//!
//! It hands out memory upwards and takes back or grows only the latest block. That is enough,
//! because a run is short and all memory goes with it. And it is small, which counts, because every
//! task pays for a part of the unpacker's size.
use core::alloc::{GlobalAlloc, Layout};
use core::arch::wasm32::{memory_grow, memory_size};
use core::cell::Cell;

const PAGE: usize = 65536;

unsafe extern "C" {
    static __heap_base: u8;
}

struct Heap {
    /// End of the latest block, 0 before the first one.
    top: Cell<usize>,
}

// SAFETY: a module has one thread, because the sandbox does not offer more.
unsafe impl Sync for Heap {}

#[global_allocator]
static HEAP: Heap = Heap { top: Cell::new(0) };

impl Heap {
    /// Moves the end to `top`, with more memory from the host if needed.
    fn reach(&self, top: usize) -> bool {
        let have = memory_size(0) * PAGE;
        if top > have && memory_grow(0, (top - have).div_ceil(PAGE)) == usize::MAX {
            return false;
        }
        self.top.set(top);
        true
    }
}

// SAFETY: blocks start at or above the end of the one before, so they never overlap, and `reach`
// makes sure that the memory exists.
unsafe impl GlobalAlloc for Heap {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        let base = match self.top.get() {
            0 => (&raw const __heap_base) as usize,
            top => top,
        };
        let start = base.next_multiple_of(layout.align());
        match start.checked_add(layout.size()) {
            Some(end) if self.reach(end) => start as *mut u8,
            _ => core::ptr::null_mut(),
        }
    }

    unsafe fn dealloc(&self, block: *mut u8, layout: Layout) {
        if block as usize + layout.size() == self.top.get() {
            self.top.set(block as usize);
        }
    }

    unsafe fn realloc(&self, block: *mut u8, layout: Layout, size: usize) -> *mut u8 {
        let start = block as usize;
        if start + layout.size() == self.top.get() {
            return match start.checked_add(size) {
                Some(end) if self.reach(end) => block,
                _ => core::ptr::null_mut(),
            };
        }
        // SAFETY: the caller keeps the rules of `realloc`, which are those of the three calls here.
        unsafe {
            let new = self.alloc(Layout::from_size_align_unchecked(size, layout.align()));
            if !new.is_null() {
                new.copy_from_nonoverlapping(block, layout.size().min(size));
            }
            new
        }
    }
}
