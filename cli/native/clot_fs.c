// Minimal libc-only POSIX filesystem helpers for clot (zero extra DT_NEEDED libs).
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <fcntl.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static int clot_copy_cpath(const uint8_t *p, size_t len, char out[4096]) {
    if (!p || len == 0 || len >= 4096) return -EINVAL;
    if (memchr(p, '\0', len) != NULL) return -EINVAL;
    memcpy(out, p, len);
    out[len] = '\0';
    return 0;
}

// Sets executable mode 0755 on path (used for .git/hooks/pre-commit).
// Returns 0 on success or negated errno.
int32_t clot_fs_chmod_exec_s(const uint8_t *path, size_t path_len) {
    char buf[4096];
    int rc = clot_copy_cpath(path, path_len, buf);
    if (rc != 0) return rc;
    if (chmod(buf, 0755) == 0) return 0;
    return -errno;
}

// Opens directory path and calls fsync() on its fd for crash durability.
// Returns 0 on success or negated errno.
int32_t clot_fs_sync_dir_s(const uint8_t *path, size_t path_len) {
    char buf[4096];
    int rc = clot_copy_cpath(path, path_len, buf);
    if (rc != 0) return rc;
    int fd = open(buf, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (fd < 0) return -errno;
    int frc = fsync(fd);
    int e = (frc == 0) ? 0 : errno;
    close(fd);
    return (frc == 0) ? 0 : -e;
}

// Fast existence probe via access(path, F_OK) == 0.
// Returns 1 if path exists, 0 otherwise.
int32_t clot_fs_exists_fast_s(const uint8_t *path, size_t path_len) {
    char buf[4096];
    if (clot_copy_cpath(path, path_len, buf) != 0) return 0;
    return (access(buf, F_OK) == 0) ? 1 : 0;
}
