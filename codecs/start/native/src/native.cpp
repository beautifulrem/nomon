// The host functions on files, for the native reference programs: PROGRAM INPUT0 INPUT1 OUTPUT.
#include "bytes.h"
#include "host.h"

#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

static int inputs[2];
static FILE* output;

int64_t nomon_input_len(int32_t input) {
    struct stat s;
    if (fstat(inputs[input], &s) != 0) die("cannot ask for the size of an input");
    return s.st_size;
}

int32_t nomon_read(int32_t input, int64_t offset, void* to, int32_t len) {
    int32_t done = 0;
    while (done < len) {
        const ssize_t n = pread(inputs[input], (char*)to + done, (size_t)(len - done), offset + done);
        if (n < 0) die("cannot read an input");
        if (n == 0) break;
        done += (int32_t)n;
    }
    return done;
}

void nomon_write(const void* from, int32_t len) {
    if (fwrite(from, 1, (size_t)len, output) != (size_t)len) die("cannot write the output");
}

int main(int argc, char** argv) {
    if (argc != 4) {
        fprintf(stderr, "usage: %s INPUT0 INPUT1 OUTPUT\n", argv[0]);
        return 2;
    }
    struct stat in, out;
    const bool exists = stat(argv[3], &out) == 0;
    for (int i = 0; i < 2; ++i) {
        if ((inputs[i] = open(argv[1 + i], O_RDONLY)) < 0) die("cannot open an input");
        // Opening the output empties it.
        if (exists && fstat(inputs[i], &in) == 0 && in.st_dev == out.st_dev && in.st_ino == out.st_ino)
            die("the output is one of the inputs");
    }
    output = fopen(argv[3], "wb");
    if (!output) die("cannot create the output");
    const int32_t code = nomon_run();
    if (fclose(output) != 0) die("cannot write the output");
    return code;
}
