/* Tiny native stage for the Praxic cache tests.
 *
 * usage: stage_main <out> <tag> [<log>]
 * Writes "<tag>:<fx_value()>\n" to <out> and appends <tag> to <log>.
 * STAGE_VARIANT changes the binary's bytes without changing what it writes. */
#include <stdio.h>

const char *fx_value(void);

#ifndef STAGE_VARIANT
#define STAGE_VARIANT 1
#endif

volatile int stage_variant = STAGE_VARIANT;

int main(int argc, char **argv) {
    if (argc < 3) {
        fprintf(stderr, "usage: %s <out> <tag> [<log>]\n", argv[0]);
        return 2;
    }
    if (argc > 3) {
        FILE *log = fopen(argv[3], "a");
        if (log != NULL) {
            fprintf(log, "%s\n", argv[2]);
            fclose(log);
        }
    }
    FILE *out = fopen(argv[1], "w");
    if (out == NULL) {
        return 3;
    }
    fprintf(out, "%s:%s\n", argv[2], fx_value());
    return fclose(out) == 0 ? 0 : 4;
}
