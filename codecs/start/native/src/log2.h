// Put before every file of Brotli, so that it calls our logarithm. <math.h> comes first, because the one of glibc cannot
// stand a macro of this name.
#pragma once
#include <math.h>

double nomon_log2(double x);
#define log2 nomon_log2
