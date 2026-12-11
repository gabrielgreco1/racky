# Chamada à admin API de dentro da VM (como `egress`). Só para o experimento.
import json, sys, time, urllib.request, urllib.error
T0 = time.time()
TOKEN = open("/run/racky/token").read().strip()
method, path = sys.argv[1], sys.argv[2]
import base64
arg = sys.argv[3] if len(sys.argv) > 3 else None
payload = json.loads(base64.b64decode(arg[4:]) if arg and arg.startswith("b64:") else arg) if arg else None
req = urllib.request.Request("http://127.0.0.1:8790" + path, data=json.dumps(payload).encode() if payload is not None else None, method=method,
                             headers={"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"})
try:
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=120) as r:
        raw, status = r.read(), r.status
except urllib.error.HTTPError as e:
    raw, status = e.read(), e.code
text = raw.decode("utf-8", "replace")
try:
    obj = json.loads(text)
    for k in ("content", "jpeg_b64"):
        if isinstance(obj, dict) and isinstance(obj.get(k), str): obj[k] = obj[k][:120] + f"...({len(obj[k])} chars)"
    text = json.dumps(obj)
except ValueError:
    pass
print(status, f"took={time.time() - T0:.1f}s", text[:1800])
