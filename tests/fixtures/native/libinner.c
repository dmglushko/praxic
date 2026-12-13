/* Transitive dependency: linked by libouter, not by the stage executable itself. */
#ifndef INNER_SALT
#define INNER_SALT 0
#endif

volatile int inner_salt = INNER_SALT;

const char *inner_value(void) {
    return "inner";
}
