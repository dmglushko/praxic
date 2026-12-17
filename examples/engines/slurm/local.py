"""Run one batch job or a client session in a disposable, offline Slurm cluster."""

import argparse
import os
import pwd
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

RUN = Path("/run/praxic")
USR = RUN / "root/usr"
LIB = USR / "lib/x86_64-linux-gnu"
PLUGINS = LIB / "slurm-wlm"
HERE = Path(__file__).resolve().parent
MIN_JOB_AGE = 3600


def launch():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", action="store_true", help="run a client instead of a job")
    parser.add_argument(
        "--writable",
        type=Path,
        action="append",
        default=[],
        metavar="DIR",
        help="also allow writes to this existing absolute directory",
    )
    parser.add_argument("output", type=Path, help="new absolute directory, also the job's cwd")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="-- /absolute/program [args...]")
    args = parser.parse_args()
    if not os.getuid():
        parser.error("run as an ordinary user")
    if not args.command or not Path(args.command[0]).is_absolute():
        parser.error("supply an absolute executable after the output directory")
    if not args.output.is_absolute() or args.output.exists() or args.output.is_symlink():
        parser.error("output must be a new absolute directory")
    output = args.output.resolve()
    mounts = []
    for path in args.writable:
        if not path.is_absolute() or not path.is_dir() or path.stat().st_uid != os.getuid():
            parser.error(f"expected an absolute directory you own for --writable, got {path}")
        mounts.extend(["--bind", path.resolve(), path.resolve()])
    default = Path.home() / ".cache/praxic/fieldtrial/slurm/root-25.11.4"
    root = Path(os.environ.get("PRAXIC_SLURM_ROOT", default)).resolve()
    if not (root / "usr/sbin/slurmctld-wlm").is_file():
        parser.error(f"no extracted Slurm under {root} (see docs/engines/slurm.md)")
    os.umask(0o077)
    output.mkdir(parents=True)
    (output / "slurm").mkdir()
    hosts = output / "slurm/hosts"
    hosts.write_text("127.0.0.1 praxic localhost\n")

    # glibc's AI_ADDRCONFIG needs a non-127 IPv4 address. Add one to lo only
    # after unshare has created a private network. Drop namespace capabilities
    # and map back to the caller's uid before starting any Slurm process.
    command = [
        "/usr/bin/unshare",
        "--map-root-user",
        "--net",
        "/bin/sh",
        "-eu",
        "-c",
        'ip link set lo up; ip address add 192.0.2.1/32 dev lo; exec "$@"',
        "sh",
        "/usr/bin/bwrap",
        "--unshare-user",
        "--uid",
        str(os.getuid()),
        "--gid",
        str(os.getgid()),
        "--cap-drop",
        "ALL",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--hostname",
        "praxic",
        "--die-with-parent",
        "--new-session",
        "--ro-bind",
        "/",
        "/",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--tmpfs",
        "/run",
        *mounts,
        "--bind",
        output,
        output,
        "--ro-bind",
        hosts,
        "/etc/hosts",
        "--ro-bind",
        root,
        RUN / "root",
        "--ro-bind",
        HERE / "local.py",
        RUN / "local.py",
        "--ro-bind",
        HERE / "client.py",
        RUN / "slurm-job",
        "--chdir",
        output,
        "--",
        "/usr/bin/python3",
        "-IB",
        RUN / "local.py",
        os.readlink("/proc/self/ns/net"),
        "session" if args.session else "job",
        *args.command,
    ]
    env = {"PATH": "/usr/sbin:/usr/bin:/bin", "LANG": "C.UTF-8"}
    if "PYTHONPATH" in os.environ:
        env["PYTHONPATH"] = os.environ["PYTHONPATH"]
    os.execve(command[0], command, env)


def configure():
    user = pwd.getpwuid(os.getuid()).pw_name
    for subdir in ("home", "controller", "worker"):
        (RUN / subdir).mkdir()
    os.environ.update(
        USER=user,
        HOME=str(RUN / "home"),
        PATH=f"{RUN}:{USR}/bin:/usr/bin:/bin",
        LD_LIBRARY_PATH=f"{LIB}:{PLUGINS}",
        SLURM_CONF=str(RUN / "slurm.conf"),
        PRAXIC_SLURM_OUTPUT=str(Path.cwd()),
        PYTHONDONTWRITEBYTECODE="1",
        OMP_NUM_THREADS="1",
        OPENBLAS_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
    )
    os.sched_setaffinity(0, {min(os.sched_getaffinity(0))})
    # Slurm expands %j and other patterns even in the directory part of a log path.
    (RUN / "streams").symlink_to(Path.cwd() / "slurm")
    node = subprocess.check_output([USR / "sbin/slurmd-wlm", "-C"], text=True).splitlines()[0]
    (RUN / "slurm.key").write_bytes(secrets.token_bytes(1024))
    (RUN / "cgroup.conf").write_text("CgroupPlugin=disabled\n")
    (RUN / "slurm.conf").write_text(f"""ClusterName=praxic
SlurmctldHost=praxic(127.0.0.1)
SlurmUser={user}
SlurmdUser={user}
SlurmctldPidFile={RUN}/controller.pid
SlurmdPidFile={RUN}/worker.pid
StateSaveLocation={RUN}/controller
SlurmdSpoolDir={RUN}/worker
PluginDir={PLUGINS}
AuthType=auth/slurm
CredType=cred/slurm
ProctrackType=proctrack/pgid
TaskPlugin=task/none
JobAcctGatherType=jobacct_gather/none
SelectType=select/cons_tres
SelectTypeParameters=CR_CPU
SchedulerType=sched/builtin
MailProg=/bin/true
JobRequeue=0
MinJobAge={MIN_JOB_AGE}
{node} NodeAddr=127.0.0.1 State=UNKNOWN
PartitionName=local Nodes=praxic MaxCPUsPerNode=1 Default=YES MaxTime=00:10:00 State=UP
""")
    (RUN / "batch.sh").write_text(
        '#!/bin/sh\nunset LD_LIBRARY_PATH\nexport PATH=/usr/bin:/bin\nexec "$@"\n'
    )


def start(daemons, name, *options):
    with Path(f"slurm/{name}.log").open("xb") as log:
        process = subprocess.Popen(
            [USR / f"sbin/{name}-wlm", "-D", *options],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    daemons.append(process)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and all(p.poll() is None for p in daemons):
        try:
            probe = subprocess.run(
                [USR / "bin/sinfo", "--noheader", "--format=%T"],
                timeout=2,
                check=False,
                capture_output=True,
                text=True,
            )
            if not probe.returncode and (name == "slurmctld" or probe.stdout.strip() == "idle"):
                return
        except subprocess.TimeoutExpired:
            pass
        time.sleep(0.1)
    raise SystemExit(f"{name} failed to become ready, see {Path.cwd()}/slurm/*.log")


def controller_fields(config):
    fields = {}
    for line in config.splitlines():
        name, _, value = line.partition("=")
        if name.strip() in {"MinJobAge", "PluginDir", "SLURM_VERSION"}:
            fields[name.strip()] = value.strip()
    # Slurm 25.11 starts even when it clamps an invalid MinJobAge to two seconds.
    if fields.get("MinJobAge") != f"{MIN_JOB_AGE} sec":
        raise ValueError(f"unexpected controller MinJobAge: {fields.get('MinJobAge')!r}")
    if fields.get("PluginDir") != str(PLUGINS):
        raise ValueError(f"unexpected controller PluginDir: {fields.get('PluginDir')!r}")
    return fields


def check_controller():
    config = subprocess.check_output(
        [USR / "bin/scontrol", "show", "config"], text=True, timeout=15
    )
    try:
        fields = controller_fields(config)
    except ValueError as error:
        raise SystemExit(str(error)) from None
    for program in ("bin/scontrol", "bin/sbatch", "sbin/slurmd-wlm"):
        version = subprocess.check_output([USR / program, "-V"], text=True, timeout=5)
        if version.split()[-1] != fields.get("SLURM_VERSION"):
            raise SystemExit(f"{program} version differs from the controller")
    Path("slurm/controller.conf").write_text(
        "".join(f"{key} = {value}\n" for key, value in fields.items())
    )


def inside(host_network, mode, *command):
    if (
        not os.getuid()
        or os.readlink("/proc/self/ns/net") == host_network
        or socket.if_nameindex() != [(1, "lo")]
    ):
        raise SystemExit("refusing to start Slurm outside a private loopback network")
    os.umask(0o077)
    configure()
    daemons = []
    try:
        start(daemons, "slurmctld", "-c")
        check_controller()
        start(daemons, "slurmd", "-d", USR / "sbin/slurmstepd-wlm")
        if mode == "session":
            return subprocess.call(command)
        code = subprocess.call(["slurm-job", "submit", *command], stdout=subprocess.DEVNULL)
        return code or subprocess.call(["slurm-job", "wait"])
    finally:
        for daemon in reversed(daemons):
            daemon.terminate()
        for daemon in daemons:
            try:
                daemon.wait(timeout=2)
            except subprocess.TimeoutExpired:
                daemon.kill()
                daemon.wait()


if __name__ == "__main__":
    if HERE == RUN:
        sys.exit(inside(*sys.argv[1:]))
    launch()
