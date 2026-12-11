# PSS por computador (spike de vários computadores numa VM). Roda como root com CAP_SYS_PTRACE no container de fora, que vê todos
# os processos. Agrupa pelo namespace de rede; para o binário `chrome` e para as bibliotecas (.so) soma Rss e Pss dos mapeamentos.
import os, re, sys
def read(p):
    try: return open(p).read()
    except OSError: return ""
names = {}
try: names[os.readlink("/proc/1/ns/net")] = "outer"
except OSError: pass
base = "/run/pods"
for d in sorted(os.listdir(base)) if os.path.isdir(base) else []:
    pid = read(f"{base}/{d}/pid").strip()
    if pid:
        try: names[os.readlink(f"/proc/{pid}/ns/net")] = d
        except OSError: pass
tot = {}
detail = "-v" in sys.argv
rows = []
for pid in filter(str.isdigit, os.listdir("/proc")):
    roll = read(f"/proc/{pid}/smaps_rollup")
    if not roll: continue
    try: ct = names.get(os.readlink(f"/proc/{pid}/ns/net"), "other")
    except OSError: continue
    f = {m.group(1): int(m.group(2)) for m in re.finditer(r"^(\w+):\s+(\d+) kB", roll, re.M)}
    t = tot.setdefault(ct, dict(n=0, pss=0, anon=0, file=0, shmem=0, swap=0, rss=0, chrome_rss=0, chrome_pss=0, so_rss=0, so_pss=0, chrome_n=0))
    cmd = read(f"/proc/{pid}/cmdline").replace("\0", " ")
    t["n"] += 1; t["pss"] += f.get("Pss", 0); t["anon"] += f.get("Pss_Anon", 0); t["file"] += f.get("Pss_File", 0)
    t["shmem"] += f.get("Pss_Shmem", 0); t["swap"] += f.get("SwapPss", 0); t["rss"] += f.get("Rss", 0)
    if "chrome" in cmd: t["chrome_n"] += 1
    rows.append((ct, int(pid), f.get("Pss", 0), cmd[:90]))
    kind = None
    for line in read(f"/proc/{pid}/smaps").splitlines():
        if re.match(r"^[0-9a-f]+-[0-9a-f]+ ", line):
            path = line.split(None, 5)[5] if len(line.split(None, 5)) > 5 else ""
            kind = "chrome" if path.endswith("/chrome") else "so" if (".so" in path) else None
        elif kind and line.startswith("Rss:"): t[kind + "_rss"] += int(line.split()[1])
        elif kind and line.startswith("Pss:"): t[kind + "_pss"] += int(line.split()[1])
mb = lambda k: f"{k/1024:.1f}"
print("CT name procs chrome_procs pss anon file shmem swap_pss rss | chrome_binary_rss chrome_binary_pss | libs_rss libs_pss  (MB)")
allp = dict(pss=0, file=0, anon=0, chrome_pss=0, chrome_rss=0, so_pss=0, so_rss=0)
for ct in sorted(tot):
    t = tot[ct]
    print(f"CT {ct} {t['n']} {t['chrome_n']} {mb(t['pss'])} {mb(t['anon'])} {mb(t['file'])} {mb(t['shmem'])} {mb(t['swap'])} {mb(t['rss'])} | {mb(t['chrome_rss'])} {mb(t['chrome_pss'])} | {mb(t['so_rss'])} {mb(t['so_pss'])}")
    for k in allp: allp[k] += t[k]
print(f"ALL pss={mb(allp['pss'])} anon={mb(allp['anon'])} file={mb(allp['file'])} chrome_binary_rss_sum={mb(allp['chrome_rss'])} chrome_binary_pss_sum={mb(allp['chrome_pss'])} libs_rss_sum={mb(allp['so_rss'])} libs_pss_sum={mb(allp['so_pss'])}")
if detail:
    for ct, pid, pss, cmd in sorted(rows, key=lambda r: (r[0], -r[2])):
        print(f"  {ct} pid {pid} pss {pss/1024:.1f} :: {cmd}")
keys = ("MemTotal", "MemFree", "MemAvailable", "Buffers", "Cached", "Shmem", "AnonPages", "Mapped", "Slab", "SUnreclaim", "KernelStack", "PageTables", "SwapTotal", "SwapFree")
mi = dict(l.split(":") for l in open("/proc/meminfo"))
print("MEMINFO " + " ".join(f"{k}={int(mi[k].split()[0])//1024}" for k in keys if k in mi))
print("BALLOON_MB", next((int(l.split()[1]) * 4 // 1024 for l in open("/proc/vmstat") if l.startswith("nr_balloon_pages")), "?"))
