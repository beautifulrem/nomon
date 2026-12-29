// The logarithm for Brotli's cost model. The one of the C library differs in its last bit from system to system, and
// with it the choices of the packer would. This one needs only what IEEE 754 defines exactly.
#include "log2.h"

#include <stdint.h>
#include <string.h>

// For whole numbers above zero.
double nomon_log2(double x) {
    uint64_t bits;
    memcpy(&bits, &x, sizeof bits);
    int exponent = (int)(bits >> 52) - 1023;
    bits = (bits & 0x000FFFFFFFFFFFFF) | 0x3FF0000000000000;
    double m;
    memcpy(&m, &bits, sizeof m);
    if (m > 1.4142135623730951) {
        m /= 2;
        exponent++;
    }
    // ln(m) = 2 (s + s^3 / 3 + s^5 / 5 + ...), with |s| < 0.172
    const double s = (m - 1) / (m + 1), square = s * s;
    double sum = 0;
    for (int k = 21; k > 0; k -= 2) sum = sum * square + 1.0 / k;
    return exponent + 2.8853900817779268 * s * sum;
}
