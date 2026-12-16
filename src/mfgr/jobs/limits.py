"""Per-worker resource limits: a memory cap, a lower scheduling priority, and no orphans.

Windows: each worker process is put in its own job object (``WorkerJob``) with a job memory
limit, a priority class and kill-on-close. The supervisor holds the only handle, so when the
API process dies, for whatever reason, the kernel kills the worker and anything it started.

POSIX: the worker caps its own address space with ``RLIMIT_AS``, lowers its priority with
``nice`` and (on Linux) asks to be killed when its parent dies (``PR_SET_PDEATHSIG``).

Everything here is best effort: a limit that cannot be applied is logged, never fatal.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys

log = logging.getLogger(__name__)

PRIORITIES = {"idle": (0x40, 19), "below_normal": (0x4000, 10), "normal": (0x20, 0)}


# ---------- Windows job objects ----------

if os.name == "nt":
    from ctypes import wintypes

    class _IO(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rb", "wb", "ob")]

    class _BASIC(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class _EXT(ctypes.Structure):
        _fields_ = [("Basic", _BASIC), ("Io", _IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    class _PMC(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateJobObjectW.restype = wintypes.HANDLE
    _k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _k32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                               ctypes.c_void_p]
    _k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]

    _JOB_EXT = 9
    _LIMIT_JOB_MEMORY = 0x200
    _LIMIT_PRIORITY = 0x20
    _LIMIT_KILL_ON_CLOSE = 0x2000
    _PROCESS_SET_QUOTA = 0x0001
    _PROCESS_TERMINATE = 0x0100
    _PROCESS_MINIMAL = _PROCESS_SET_QUOTA | _PROCESS_TERMINATE  # 0x0101

    _psapi = ctypes.WinDLL("psapi", use_last_error=True)
    _psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]


class WorkerJob:
    """The OS-level container of one worker process (a job object on Windows, nothing on
    POSIX where the worker limits itself). ``kill()`` ends the worker and its children."""

    def __init__(self, pid: int, mem_mb: int, priority: str = "below_normal"):
        self.pid = pid
        self.handle = None
        if os.name != "nt":
            return
        job = None
        try:
            job = _k32.CreateJobObjectW(None, None)
            if not job:
                raise OSError(ctypes.get_last_error(), "CreateJobObject")
            info = _EXT()
            flags = _LIMIT_KILL_ON_CLOSE
            if mem_mb > 0:
                flags |= _LIMIT_JOB_MEMORY
                info.JobMemoryLimit = mem_mb * 1024 * 1024
            pclass = PRIORITIES.get(priority, PRIORITIES["below_normal"])[0]
            if priority != "normal":
                flags |= _LIMIT_PRIORITY
                info.Basic.PriorityClass = pclass
            info.Basic.LimitFlags = flags
            if not _k32.SetInformationJobObject(job, _JOB_EXT, ctypes.byref(info), ctypes.sizeof(info)):
                raise OSError(ctypes.get_last_error(), "SetInformationJobObject")
            # REM-OT-1410: child should be created with CREATE_SUSPENDED to
            # prevent PID-reuse TOCTOU; verify identity before assignment.
            proc = _k32.OpenProcess(_PROCESS_MINIMAL, False, pid)
            if not proc:
                raise OSError(ctypes.get_last_error(), "OpenProcess")
            try:
                if not _k32.AssignProcessToJobObject(job, proc):
                    raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject")
            finally:
                _k32.CloseHandle(proc)
            self.handle = job
        except OSError as exc:
            log.warning("worker %s: job object not applied (%s); memory cap and orphan kill are off", pid, exc)
        finally:
            # REM-OT-1408: close job handle on failure paths
            if job is not None and self.handle is None:
                _k32.CloseHandle(job)

    def peak_mb(self) -> float | None:
        """Peak commit-charge memory the worker (and its children) used, in MB.

        On Windows this is the job-object commit-charge peak (PeakJobMemoryUsed),
        which differs from the working-set (resident) semantics returned by
        rss_mb() on POSIX.  None when unknown.
        """
        if self.handle is None:
            return None
        info = _EXT()
        if not _k32.QueryInformationJobObject(self.handle, _JOB_EXT, ctypes.byref(info), ctypes.sizeof(info), None):
            return None
        return info.PeakJobMemoryUsed / 1048576

    def kill(self) -> None:
        if self.handle is not None:
            _k32.TerminateJobObject(self.handle, 1)
            _k32.CloseHandle(self.handle)
            self.handle = None

    def close(self) -> None:
        if self.handle is not None:
            _k32.CloseHandle(self.handle)
            self.handle = None


# ---------- in the worker ----------

def limit_self(mem_mb: int, priority: str = "below_normal", parent_pid: int | None = None) -> None:
    """Called first thing in a worker on POSIX (Windows is limited from outside by WorkerJob)."""
    if os.name == "nt":
        return
    try:
        import resource

        if mem_mb > 0:
            b = mem_mb * 1024 * 1024
            # NOTE: RLIMIT_AS caps virtual address space, not resident memory.
            # This is a coarse upper bound; actual RSS may be lower.
            # Windows JobMemoryLimit uses commit-charge semantics which differ.
            resource.setrlimit(resource.RLIMIT_AS, (b, b))
    except (ImportError, ValueError, OSError) as exc:
        sys.stderr.write(f"mfgr worker: memory limit {mem_mb} MB not applied ({exc})\n")
    try:
        os.nice(PRIORITIES.get(priority, PRIORITIES["below_normal"])[1])
    except OSError as exc:
        sys.stderr.write(f"mfgr worker: priority not lowered ({exc})\n")
    if sys.platform.startswith("linux"):
        expected_ppid = parent_pid if parent_pid is not None else os.getppid()
        try:
            import signal

            _libc = ctypes.CDLL("libc.so.6", use_errno=True)
            rc = _libc.prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG
            if rc != 0:
                errno = ctypes.get_errno()
                sys.stderr.write(f"mfgr worker: prctl(PR_SET_PDEATHSIG) failed (rc={rc}, errno={errno})\n")
            # REM-OT-1414: handle parent-death race — if parent already died
            # before PR_SET_PDEATHSIG took effect, ppid changes away from expected_ppid
            # (never assume ppid==1 means dead since pytest/supervisor may be PID 1 in containers).
            if os.getppid() != expected_ppid:
                os.kill(os.getpid(), signal.SIGKILL)
        except OSError as exc:
            sys.stderr.write(f"mfgr worker: parent-death signal not set ({exc})\n")


def rss_mb(pid: int | None = None) -> float | None:
    """Resident memory of a process in MB (this one when ``pid`` is None); None when unknown."""
    pid = pid or os.getpid()
    if os.name == "nt":
        h = _k32.OpenProcess(0x1000 | 0x0010, False, pid)  # QUERY_LIMITED_INFORMATION | VM_READ
        if not h:
            return None
        try:
            pmc = _PMC()
            pmc.cb = ctypes.sizeof(pmc)
            if not _psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
                return None
            return pmc.WorkingSetSize / 1048576
        finally:
            _k32.CloseHandle(h)
    try:
        with open(f"/proc/{pid}/status", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except (OSError, ValueError, IndexError):
        return None
    return None
