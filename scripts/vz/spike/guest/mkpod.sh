#!/bin/bash
# mkpod.sh <i>: sobe o computador i DENTRO da mesma VM (spike de vários computadores numa VM). Roda como root com todas as
# capacidades, nos namespaces do container de fora. Cada computador ganha: raiz overlay (camada de baixo = a raiz ext4 da imagem,
# compartilhada e só de leitura na prática; camada de cima = pasta própria num tmpfs), namespaces próprios de rede, pid, montagem,
# uts e ipc, um par veth com NAT, seus tmpfs, sua pasta de trabalho e sua porta vsock (8791 + i) para a admin API.
set -e
i=$1; B=/run/pods; P=$B/c$i
mkdir -p $B
mountpoint -q $B || mount -t tmpfs -o size=3g,mode=755 tmpfs $B
mkdir -p $P/upper $P/work $P/root /work/c$i /run/racky/logs/c$i
chmod 777 /work/c$i 2>/dev/null || true
# uma vez: encaminhamento e NAT para a sub-rede dos computadores
if ! iptables -t nat -C POSTROUTING -s 10.88.0.0/16 -o eth0 -j MASQUERADE 2>/dev/null; then
  mkdir -p /mnt/p2; mountpoint -q /mnt/p2 || mount -t proc proc /mnt/p2
  echo 1 > /mnt/p2/sys/net/ipv4/ip_forward
  iptables -t nat -A POSTROUTING -s 10.88.0.0/16 -o eth0 -j MASQUERADE
  # um computador não fala com outro nem com serviços do container de fora
  iptables -A FORWARD -s 10.88.0.0/16 -d 10.88.0.0/16 -j DROP
  iptables -A INPUT -s 10.88.0.0/16 -j DROP
fi
ip link add vh$i type veth peer name vc$i
ip addr add 10.88.$i.1/30 dev vh$i
ip link set vh$i up
tr '\0' '\n' < /proc/2/environ | grep -v '^RACKY_VSOCK_PORT=' > $P/env
echo "RACKY_VSOCK_PORT=$((8791 + i))" >> $P/env
nohup setsid unshare --net --pid --mount --uts --ipc --fork bash /work/.pod/inner.sh $i > $P/log 2>&1 &
U=$!
echo $U > $P/pid
me=$(readlink /proc/self/ns/net)
for n in $(seq 1 100); do [ "$(readlink /proc/$U/ns/net 2>/dev/null)" != "$me" ] && [ -n "$(readlink /proc/$U/ns/net 2>/dev/null)" ] && break; sleep 0.05; done
ip link set vc$i netns $U
echo "pod c$i: unshare pid $U vsock $((8791 + i)) ip 10.88.$i.2"
