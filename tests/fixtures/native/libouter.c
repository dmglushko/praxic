/* Directly linked library that forwards to libinner (a transitive dependency of the stage). */
const char *inner_value(void);

const char *fx_value(void) {
    return inner_value();
}
