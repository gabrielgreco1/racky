#!/bin/bash
# inner.sh <i>: já dentro dos namespaces novos do computador i (ainda com a raiz do container de fora). Monta a raiz e troca para ela.
set -e
i=$1; P=/run/pods/c$i; R=$P/root
mount --make-rprivate /
mount -t overlay overlay -o lowerdir=/,upperdir=$P/upper,workdir=$P/work $R
mount -t proc proc $R/proc
mount -t sysfs sysfs $R/sys 2>/dev/null || mount --rbind /sys $R/sys
mount --rbind /dev $R/dev
mount -t tmpfs -o nosuid,nodev,noexec,size=65536k tmpfs $R/dev/shm
mount -t tmpfs -o nosuid,size=1048576k tmpfs $R/tmp; chmod 1777 $R/tmp
mount -t tmpfs -o nosuid,size=262144k,mode=755,uid=10001,gid=10001 tmpfs $R/home/agent
mount -t tmpfs -o nosuid,noexec,size=65536k,mode=700,uid=10003,gid=10003 tmpfs $R/run/racky
for f in /run/racky/*; do [ -f "$f" ] && cp -a "$f" $R/run/racky/; done
mkdir -p $R/run/racky/logs $R/opt/dbgtools
mount --bind /run/racky/logs/c$i $R/run/racky/logs
mount --bind /work/c$i $R/work
mount --bind /run/abx-secrets $R/run/abx-secrets
mount --bind /work/.pod $R/opt/dbgtools
hostname computer-c$i
for n in $(seq 1 200); do ip link show vc$i >/dev/null 2>&1 && break; sleep 0.05; done
ip link set lo up
ip link set vc$i name eth0
ip addr add 10.88.$i.2/30 dev eth0
ip link set eth0 up
ip route add default via 10.88.$i.1
echo 1 > $R/proc/sys/net/ipv6/conf/all/disable_ipv6 2>/dev/null || true
while IFS= read -r l; do export "$l"; done < $P/env
cd $R
exec chroot $R setpriv --bounding-set=-all,+net_admin,+setuid,+setgid,+setpcap,+kill --inh-caps=-all --no-new-privs python -m racky_supervisor
