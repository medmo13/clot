// Fail-closed Linux Landlock sandbox and external hook executor for `clot`.
// Links against libc.so.6 ONLY (uses raw Linux Landlock syscalls + PR_SET_NO_NEW_PRIVS).
#define _GNU_SOURCE
#include <errno.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#ifdef __linux__
#include <fcntl.h>
#include <linux/landlock.h>
#include <sys/prctl.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>

#ifndef __NR_landlock_create_ruleset
#define __NR_landlock_create_ruleset 444
#endif
#ifndef __NR_landlock_add_rule
#define __NR_landlock_add_rule 445
#endif
#ifndef __NR_landlock_restrict_self
#define __NR_landlock_restrict_self 446
#endif

static int clot_ll_create(const struct landlock_ruleset_attr *attr, size_t size, uint32_t flags) {
    return (int)syscall(__NR_landlock_create_ruleset, attr, size, flags);
}

static int clot_ll_add(int ruleset_fd, enum landlock_rule_type type, const void *attr, uint32_t flags) {
    return (int)syscall(__NR_landlock_add_rule, ruleset_fd, type, attr, flags);
}

static int clot_ll_restrict(int ruleset_fd, uint32_t flags) {
    return (int)syscall(__NR_landlock_restrict_self, ruleset_fd, flags);
}

static void clot_allow_path(int rs, const char *path, uint64_t access) {
    if (!path || path[0] == '\0') return;
    int fd = open(path, O_PATH | O_CLOEXEC);
    if (fd < 0) return;
    struct landlock_path_beneath_attr pb;
    memset(&pb, 0, sizeof(pb));
    pb.allowed_access = access;
    pb.parent_fd = fd;
    (void)clot_ll_add(rs, LANDLOCK_RULE_PATH_BENEATH, &pb, 0);
    close(fd);
}

// Probes kernel Landlock ABI version (>= 1 when available, < 0 when unavailable).
int32_t clot_sandbox_probe_abi(void) {
    return (int32_t)clot_ll_create(NULL, 0, LANDLOCK_CREATE_RULESET_VERSION);
}

// Applies fail-closed Linux Landlock restrictions to the current process.
// Allows read-only system directories and read+write strictly for repo_dir and /tmp.
// Blocks access to sensitive home paths (~/.ssh, ~/.aws, ~/.gnupg, etc.).
// Returns 0 on success, -126 on any failure (fail-closed).
int32_t clot_sandbox_apply(const char *repo_dir) {
    int abi = clot_ll_create(NULL, 0, LANDLOCK_CREATE_RULESET_VERSION);
    if (abi < 1) {
        return -126;
    }

    uint64_t fs_ro =
        LANDLOCK_ACCESS_FS_EXECUTE |
        LANDLOCK_ACCESS_FS_READ_FILE |
        LANDLOCK_ACCESS_FS_READ_DIR;
    uint64_t fs_all = fs_ro |
        LANDLOCK_ACCESS_FS_WRITE_FILE |
        LANDLOCK_ACCESS_FS_REMOVE_DIR |
        LANDLOCK_ACCESS_FS_REMOVE_FILE |
        LANDLOCK_ACCESS_FS_MAKE_CHAR |
        LANDLOCK_ACCESS_FS_MAKE_DIR |
        LANDLOCK_ACCESS_FS_MAKE_REG |
        LANDLOCK_ACCESS_FS_MAKE_SOCK |
        LANDLOCK_ACCESS_FS_MAKE_FIFO |
        LANDLOCK_ACCESS_FS_MAKE_BLOCK |
        LANDLOCK_ACCESS_FS_MAKE_SYM;
#ifdef LANDLOCK_ACCESS_FS_REFER
    if (abi >= 2) fs_all |= LANDLOCK_ACCESS_FS_REFER;
#endif
#ifdef LANDLOCK_ACCESS_FS_TRUNCATE
    if (abi >= 3) fs_all |= LANDLOCK_ACCESS_FS_TRUNCATE;
#endif

    struct landlock_ruleset_attr attr;
    memset(&attr, 0, sizeof(attr));
    attr.handled_access_fs = fs_all;

    int rs = clot_ll_create(&attr, sizeof(attr), 0);
    if (rs < 0) {
        return -126;
    }

    // Read-only system runtime trees (deliberately excludes /home so ~/.ssh, ~/.aws are blocked).
    static const char *const ro_dirs[] = {
        "/usr", "/bin", "/sbin", "/lib", "/lib64", "/lib32",
        "/etc", "/proc", "/sys", "/dev", "/opt", "/run",
        "/var/lib", "/var/cache"
    };
    size_t n_ro = sizeof(ro_dirs) / sizeof(ro_dirs[0]);
    for (size_t i = 0; i < n_ro; i++) {
        clot_allow_path(rs, ro_dirs[i], fs_ro);
    }

    // Standard device nodes needed by shells and interpreters.
    uint64_t dev_rw = LANDLOCK_ACCESS_FS_READ_FILE | LANDLOCK_ACCESS_FS_WRITE_FILE;
    clot_allow_path(rs, "/dev/null", dev_rw);
    clot_allow_path(rs, "/dev/zero", dev_rw);
    clot_allow_path(rs, "/dev/urandom", LANDLOCK_ACCESS_FS_READ_FILE);
    clot_allow_path(rs, "/dev/random", LANDLOCK_ACCESS_FS_READ_FILE);

    // Read+write strictly for /tmp and the target repository directory.
    clot_allow_path(rs, "/tmp", fs_all);
    clot_allow_path(rs, "/var/tmp", fs_all);
    if (repo_dir && repo_dir[0] != '\0') {
        clot_allow_path(rs, repo_dir, fs_all);
    }

    if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0) {
        close(rs);
        return -126;
    }
    if (clot_ll_restrict(rs, 0) != 0) {
        close(rs);
        return -126;
    }
    close(rs);
    return 0;
}

// Forks a child, optionally applies fail-closed Landlock, and runs cmd_line via /bin/sh -c.
// Returns child exit code, 126 on fail-closed sandbox denial, or 127 if exec fails.
int32_t clot_sandbox_run_cmd(const char *cmd_line, const char *repo_dir, int32_t use_sandbox) {
    if (!cmd_line || cmd_line[0] == '\0') {
        return 2;
    }
    pid_t pid = fork();
    if (pid < 0) {
        return 126;
    }
    if (pid == 0) {
        if (repo_dir && repo_dir[0] != '\0') {
            if (chdir(repo_dir) != 0) {
                _exit(126);
            }
        }
        if (use_sandbox != 0) {
            if (clot_sandbox_apply(".") != 0) {
                _exit(126);
            }
        }
        execl("/bin/sh", "sh", "-c", cmd_line, (char *)NULL);
        _exit(127);
    }

    int status = 0;
    while (waitpid(pid, &status, 0) < 0) {
        if (errno == EINTR) continue;
        return 1;
    }
    if (WIFEXITED(status)) {
        return (int32_t)WEXITSTATUS(status);
    }
    if (WIFSIGNALED(status)) {
        return (int32_t)(128 + WTERMSIG(status));
    }
    return 1;
}

#else

int32_t clot_sandbox_probe_abi(void) {
    return -1;
}

int32_t clot_sandbox_apply(const char *repo_dir) {
    (void)repo_dir;
    return -126;
}

int32_t clot_sandbox_run_cmd(const char *cmd_line, const char *repo_dir, int32_t use_sandbox) {
    (void)cmd_line;
    (void)repo_dir;
    (void)use_sandbox;
    return 126;
}

#endif
