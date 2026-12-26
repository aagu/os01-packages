/* Minimal 128-bit unsigned division (__udivti3) for standalone mbedTLS bignum link. */
unsigned __int128 __udivti3(unsigned __int128 dividend, unsigned __int128 divisor)
{
    unsigned __int128 quotient = 0;
    unsigned __int128 remainder = 0;
    int i;

    if (divisor == 0) {
        return 0;
    }
    for (i = 127; i >= 0; i--) {
        remainder = (remainder << 1) | ((dividend >> i) & 1u);
        if (remainder >= divisor) {
            remainder -= divisor;
            quotient |= ((unsigned __int128)1) << i;
        }
    }
    return quotient;
}

#include <stddef.h>

size_t wcslen(const __WCHAR_TYPE__ *s)
{
    size_t n = 0;
    while (s[n] != 0) {
        n++;
    }
    return n;
}
