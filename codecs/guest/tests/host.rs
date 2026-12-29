//! What the library does with a request that the host cannot take, and after a failed run.
use nomon_guest::native::run;
use nomon_guest::{Error, OLD, PATCH, Result, output_len, write};

/// The host counts in 31 bits. A longer buffer was cut to its low bits, without a word.
#[test]
#[should_panic(expected = "2 GiB")]
fn a_buffer_that_the_host_cannot_count_is_refused() {
    fn read_much() -> Result<()> {
        // Zero pages that nobody touches: this reserves addresses and no memory.
        OLD.read(0, &mut vec![0; 1 << 31]);
        Ok(())
    }
    _ = run(read_much, b"old", b"");
}

#[test]
fn a_failed_run_leaves_nothing_in_the_host() {
    fn write_and_fail() -> Result<()> {
        write(b"partial");
        Err(Error::Patch)
    }
    assert_eq!(run(write_and_fail, b"old", b"patch"), Err(Error::Patch));
    assert_eq!((OLD.len(), PATCH.len(), output_len()), (0, 0, 0));
}
