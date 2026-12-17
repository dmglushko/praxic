/* A serial, process-local Adiak snapshot at normal exit on glibc Linux. */
#define _GNU_SOURCE
#include <adiak.h>
#include <adiak_tool.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <link.h>
#include <nettle/sha2.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/auxv.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <unistd.h>

static pid_t owner;
static char *output;
static const char *probe;

struct library {
    const char *path; /* The name from Adiak, including any symlinks. */
    uintptr_t address;
    bool vdso;
    dev_t device;
    ino_t inode;
    char digest[65];
};

static void quote(FILE *out, const char *s)
{
    fputc('"', out);
    for (const unsigned char *p = (const unsigned char *)s; *p; ++p) {
        if (*p < 32 || *p == '"' || *p == '\\')
            fprintf(out, "\\u%04x", *p);
        else
            fputc(*p, out);
    }
    fputc('"', out);
}

static void failure(FILE *out, const char *reason, const char *path)
{
    fputs("{\"error\":", out);
    quote(out, reason);
    fputs(",\"path\":", out);
    quote(out, path);
    fputs("}\n", out);
}

static struct library *adiak_objects(void)
{
    adiak_datatype_t *type;
    adiak_value_t *value;
    if (adiak_libraries() || adiak_get_nameval("libraries", &type, &value, NULL, NULL) ||
        type->dtype != adiak_set)
        return NULL;
    int count = adiak_num_subvals(type);
    if (count < 1)
        return NULL;
    struct library *libs = calloc((size_t)count + 1, sizeof(*libs));
    if (!libs)
        return NULL;
    for (int i = 0; i < count; ++i) {
        adiak_datatype_t *subtype;
        adiak_value_t subval;
        if (adiak_get_subval(type, value, i, &subtype, &subval) ||
            subtype->dtype != adiak_path || !subval.v_ptr) {
            free(libs);
            return NULL;
        }
        libs[i].path = subval.v_ptr;
    }
    return libs;
}

/* Associate each Adiak name with its actual ELF program header mapping.
 * The loader path alone could now refer to a replacement file. */
static int locate(struct dl_phdr_info *info, size_t size, void *data)
{
    (void)size;
    /* Adiak 0.5.0 counts objects and then copies their names in separate passes.
     * Run both inside glibc's recursive loader lock to keep that list stable. */
    struct library **libs = data;
    if (!*libs) {
        *libs = adiak_objects();
        if (!*libs)
            return 1;
    }
    if (!info->dlpi_name || !*info->dlpi_name)
        return 0;
    for (struct library *lib = *libs; lib->path; ++lib) {
        if (strcmp(lib->path, info->dlpi_name) == 0) {
            lib->address = (uintptr_t)info->dlpi_phdr;
            lib->vdso = info->dlpi_addr && info->dlpi_addr == getauxval(AT_SYSINFO_EHDR);
            break;
        }
    }
    return 0;
}

static bool identify(struct library *libs)
{
    FILE *maps = fopen("/proc/self/maps", "re");
    if (!maps)
        return false;
    char *line = NULL;
    size_t capacity = 0;
    while (getline(&line, &capacity, maps) >= 0) {
        uintptr_t start, end;
        unsigned major, minor;
        uintmax_t inode;
        if (sscanf(line, "%" SCNxPTR "-%" SCNxPTR " %*s %*s %x:%x %ju",
                   &start, &end, &major, &minor, &inode) != 5)
            continue;
        for (struct library *lib = libs; lib->path; ++lib) {
            if (start <= lib->address && lib->address < end) {
                lib->device = makedev(major, minor);
                lib->inode = inode;
            }
        }
    }
    free(line);
    bool ok = feof(maps) && !ferror(maps);
    fclose(maps);
    return ok;
}

static const char *hash_file(const char *path, const struct library *lib, char hex[65])
{
    int fd = open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0)
        return "cannot open mapped file";

    struct stat before, after;
    const char *error = "cannot stat regular file";
    if (fstat(fd, &before) || !S_ISREG(before.st_mode))
        goto done;
    error = "file does not match loaded mapping";
    if (lib && (!lib->inode || lib->device != before.st_dev || lib->inode != before.st_ino))
        goto done;

    struct sha256_ctx ctx;
    sha256_init(&ctx);
    unsigned char buf[8192], digest[SHA256_DIGEST_SIZE];
    off_t total = 0;
    for (;;) {
        ssize_t n = read(fd, buf, sizeof(buf));
        if (n < 0 && errno == EINTR)
            continue;
        if (n < 0) {
            error = "cannot read mapped file";
            goto done;
        }
        if (!n)
            break;
        sha256_update(&ctx, (size_t)n, buf);
        total += n;
    }
    error = "file changed while hashing";
    if (fstat(fd, &after) || total != before.st_size || total != after.st_size ||
        before.st_mtim.tv_sec != after.st_mtim.tv_sec ||
        before.st_mtim.tv_nsec != after.st_mtim.tv_nsec ||
        before.st_ctim.tv_sec != after.st_ctim.tv_sec ||
        before.st_ctim.tv_nsec != after.st_ctim.tv_nsec)
        goto done;
    sha256_digest(&ctx, sizeof(digest), digest);
    for (size_t i = 0; i < sizeof(digest); ++i)
        snprintf(hex + 2 * i, 3, "%02x", digest[i]);
    error = NULL;
done:
    close(fd);
    return error;
}

static const char *get_string(const char *name, adiak_type_t expected)
{
    adiak_datatype_t *type;
    adiak_value_t *value;
    if (adiak_get_nameval(name, &type, &value, NULL, NULL) || type->dtype != expected)
        return NULL;
    return value->v_ptr;
}

static void snapshot(FILE *out)
{
    if (adiak_adiakversion() || adiak_hostname() || adiak_executablepath()) {
        failure(out, "Adiak could not collect metadata", "");
        return;
    }
    const char *version = get_string("adiakversion", adiak_version);
    const char *hostname = get_string("hostname", adiak_string);
    const char *exe = get_string("executablepath", adiak_path);
    if (!version || !hostname || !exe) {
        failure(out, "incomplete Adiak metadata", "");
        return;
    }

    char exe_digest[65];
    const char *error = hash_file("/proc/self/exe", NULL, exe_digest);
    if (error) {
        failure(out, error, exe);
        return;
    }
    struct library *libs = NULL;
    if (dl_iterate_phdr(locate, &libs) || !libs) {
        failure(out, "Adiak could not enumerate libraries", "");
        return;
    }
    if (!identify(libs)) {
        failure(out, "cannot read process mappings", "/proc/self/maps");
        goto done;
    }

    const char *vdso = NULL;
    for (struct library *lib = libs; lib->path; ++lib) {
        if (lib->vdso) {
            vdso = lib->path;
            continue;
        }
        error = hash_file(lib->path, lib, lib->digest);
        if (error) {
            failure(out, error, lib->path);
            goto done;
        }
    }

    fprintf(out, "{\"schema\":\"praxic.adiak.v1\",\"pid\":%ld,\"version\":", (long)owner);
    quote(out, version);
    fputs(",\"hostname\":", out);
    quote(out, hostname);
    fputs(",\"executable\":", out);
    quote(out, exe);
    fprintf(out, ",\"executable_digest\":\"%s\",\"probe\":", exe_digest);
    quote(out, probe);
    fputs(",\"vdso\":", out);
    if (vdso)
        quote(out, vdso);
    else
        fputs("null", out);
    fputs(",\"library_digests\":{", out);
    bool comma = false;
    for (struct library *lib = libs; lib->path; ++lib) {
        if (lib->vdso)
            continue;
        if (comma)
            fputc(',', out);
        quote(out, lib->path);
        fprintf(out, ":\"%s\"", lib->digest);
        comma = true;
    }
    fputs("}}\n", out);
done:
    free(libs);
}

static void finish(void)
{
    if (getpid() != owner)
        return; /* fork() also copies atexit handlers. */

    /* Publish a complete record without ever replacing an existing target. */
    char *temporary;
    if (asprintf(&temporary, "%s.XXXXXX", output) < 0) {
        perror("Praxic Adiak cannot allocate output path");
        free(output);
        return;
    }
    int fd = mkostemp(temporary, O_CLOEXEC);
    FILE *out = fd < 0 ? NULL : fdopen(fd, "w");
    if (!out) {
        perror("Praxic Adiak cannot create observation");
        if (fd >= 0)
            close(fd);
    } else {
        /* Adiak looks up this global symbol even in a static build. Avoid
         * sharing state with, or finalizing, an application's own Adiak. */
        if (dlsym(RTLD_DEFAULT, "adiak_public")) {
            failure(out, "application already exports Adiak", "");
        } else {
            adiak_init(NULL);
            snapshot(out);
            adiak_fini();
            adiak_clean();
        }
        bool failed = ferror(out);
        if (fclose(out) || failed || link(temporary, output))
            perror("Praxic Adiak cannot publish observation");
    }
    if (fd >= 0)
        unlink(temporary);
    free(temporary);
    free(output);
}

__attribute__((constructor)) static void start(void)
{
    const char *path = getenv("PRAXIC_ADIAK_OUTPUT");
    if (!path || *path != '/')
        return;
    owner = getpid();
    output = strdup(path);
    Dl_info self;
    const char *preload = getenv("LD_PRELOAD");
    if (!output || !dladdr(&owner, &self) || !preload || strcmp(preload, self.dli_fname)) {
        fputs("Praxic Adiak requires its own LD_PRELOAD entry\n", stderr);
        free(output);
        return;
    }
    probe = self.dli_fname;
    /* MPI launch helpers and other exec'd children must not start a new probe. */
    unsetenv("PRAXIC_ADIAK_OUTPUT");
    unsetenv("LD_PRELOAD");
    if (atexit(finish)) {
        fputs("Praxic Adiak cannot register exit handler\n", stderr);
        free(output);
    }
}
