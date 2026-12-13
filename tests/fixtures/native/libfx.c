/* Directly linked shared library of stage_main.
 * FX_VALUE is what the stage writes; FX_SALT changes the library's bytes only. */
#ifndef FX_VALUE
#define FX_VALUE "fx"
#endif
#ifndef FX_SALT
#define FX_SALT 0
#endif

volatile int fx_salt = FX_SALT;

const char *fx_value(void) {
    return FX_VALUE;
}
