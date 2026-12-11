# PSS por processo, agrupado (roda como root na VM de experimento). Saída: uma linha por grupo e uma por processo relevante.
import os, re, sys
def read(p):
    try: return open(p, "rb").read()
    except OSError: return b""
import ctypes
libc = ctypes.CDLL(None, use_errno=True)
def as_owner(pid, path):
    # Root aqui não tem CAP_SYS_PTRACE: o smaps de processo de outro usuário só abre com o fsuid/fsgid do dono.
    try:
        st = open(f"/proc/{pid}/status").read()
        uid = int(re.search(r"^Uid:\s+(\d+)", st, re.M).group(1)); gid = int(re.search(r"^Gid:\s+(\d+)", st, re.M).group(1))
    except (OSError, AttributeError):
        return b""
    libc.setfsgid(gid); libc.setfsuid(uid)
    try: return read(path)
    finally: libc.setfsuid(0); libc.setfsgid(0)
rows = []
denied = 0
for pid in filter(str.isdigit, os.listdir("/proc")):
    cmd = read(f"/proc/{pid}/cmdline").replace(b"\0", b" ").decode("utf-8", "replace").strip()
    roll = as_owner(pid, f"/proc/{pid}/smaps_rollup").decode()
    if not roll and cmd:
        denied += 1
        try: open(f"/proc/{pid}/smaps_rollup").read()
        except OSError as e: why = f"as root: {e.strerror}"
        else: why = "?"
        st = read(f"/proc/{pid}/status").decode()
        print("UNREADABLE", pid, cmd[:60], why, " ".join(l.replace("\t", " ") for l in st.splitlines() if l.startswith(("Uid", "Gid", "CapPrm", "CapEff", "CapAmb", "VmRSS", "RssAnon", "RssFile", "RssShmem", "VmSwap"))))
    if not roll: continue  # thread do kernel
    f = {m.group(1): int(m.group(2)) for m in re.finditer(r"^(\w+):\s+(\d+) kB", roll, re.M)}
    rows.append((int(pid), cmd, f.get("Pss", 0), f.get("Pss_Anon", 0), f.get("Pss_File", 0), f.get("Pss_Shmem", 0), f.get("SwapPss", 0), f.get("Rss", 0)))
def group(cmd):
    if "chrome" in cmd or "chromium" in cmd:
        m = re.search(r"--type=([\w-]+)", cmd)
        if "chrome_crashpad_handler" in cmd: return "chromium: crashpad handler"
        if not m: return "chromium: browser process"
        t = m.group(1)
        if t == "utility":
            s = re.search(r"--utility-sub-type=([\w.]+)", cmd)
            return "chromium: utility " + (s.group(1) if s else "?")
        return "chromium: " + t
    if re.search(r"\bXvfb\b|Xorg", cmd): return "display: Xvfb"
    if "openbox" in cmd: return "display: openbox (window manager)"
    if "x11vnc" in cmd: return "display: x11vnc (VNC server)"
    if "racky_supervisor.vsock" in cmd: return "runtime: vsock bridge (python)"
    if "websockify" in cmd: return "display: websockify"
    if "racky_egress" in cmd: return "egress: recording proxy (python)"
    if "racky_runtime" in cmd: return "runtime: control server (python)"
    if "racky_supervisor" in cmd: return "runtime: supervisor (python)"
    if "node" in cmd and ("driver" in cmd or "playwright" in cmd or "patchright" in cmd): return "runtime: patchright driver (node)"
    if "vminitd" in cmd: return "init: vminitd"
    if "cz-init" in cmd: return "init: container init (.cz-init)"
    if "dbg.py" in cmd or "pss.py" in cmd or ".dbg" in cmd or "smaps" in cmd or cmd.startswith(("bash -c", "sh -c")): return "zz measurement hook (not in the shipped image)"
    return "other: " + (cmd.split(" ")[0][-40:] or "?")
groups = {}
for pid, cmd, pss, anon, file, shm, swap, rss in rows:
    g = groups.setdefault(group(cmd), [0, 0, 0, 0, 0, 0, 0])
    for i, v in enumerate((1, pss, anon, file, shm, swap, rss)): g[i] += v
print("GROUP n pss_mb anon file shmem swap_pss rss_mb")
tot = [0] * 7
for name in sorted(groups):
    g = groups[name]
    print(f"{name} | {g[0]} | {g[1]/1024:.1f} | {g[2]/1024:.1f} | {g[3]/1024:.1f} | {g[4]/1024:.1f} | {g[5]/1024:.1f} | {g[6]/1024:.1f}")
    if not name.startswith("zz"):
        for i in range(7): tot[i] += g[i]
print(f"TOTAL (without the hook) | {tot[0]} | {tot[1]/1024:.1f} | {tot[2]/1024:.1f} | {tot[3]/1024:.1f} | {tot[4]/1024:.1f} | {tot[5]/1024:.1f} | {tot[6]/1024:.1f}")
if "-v" in sys.argv:
    for pid, cmd, pss, anon, file, shm, swap, rss in sorted(rows, key=lambda r: -r[2])[:16]:
        print(f"  pid {pid} pss {pss/1024:.1f} MB swap {swap/1024:.1f} :: {cmd[:150]}")
print("UNREADABLE_PROCESSES", denied)
keys = ("MemTotal", "MemFree", "MemAvailable", "Buffers", "Cached", "SwapCached", "Shmem", "AnonPages", "Mapped", "Slab", "SReclaimable", "SUnreclaim", "KernelStack", "PageTables", "SwapTotal", "SwapFree")
mi = dict(l.split(":") for l in open("/proc/meminfo"))
print("MEMINFO " + " ".join(f"{k}={int(mi[k].split()[0])//1024}MB" for k in keys if k in mi))
print("BALLOON_MB", next((int(l.split()[1]) * 4 // 1024 for l in open("/proc/vmstat") if l.startswith("nr_balloon_pages")), "?"))
