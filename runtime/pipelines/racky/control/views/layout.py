"""Posições e fios do canvas. Contas puras: entra o que existe, sai onde fica. As medidas vieram das telas aprovadas (docs/pipelines/telas)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

Node = dict[str, Any]
Path = list[list[Any]]

SERVICE_X, SERVICE_W, COLUMN_X, COLUMN_W = 320, 178, 548, 212
LEFT, SPREAD, RAIL_END = 16, 270, 280
STEP_W, SOURCE_W, START_W = 184, 204, 120
LANE_LABEL, BOX_W, BOX_H = 150, 160, 62


# ---- ao vivo: apps à esquerda, peças da nuvem no meio, o que acontece com o dado à direita


@dataclass
class Group:
    """Um jeito de os dados chegarem: webhooks, perguntas de tempo em tempo, sites sem API."""

    id: str
    mark: dict[str, str]
    title: str
    tiles: list[Node]
    service: Node
    feeds: str | None = None
    colors: dict[str, str] = field(default_factory=dict)


def live(groups: list[Group], cards: list[Node], links: list[tuple[str, str]], ghost: Node | None = None) -> dict[str, Any]:
    titles, nodes, wires, pulses, flow = [], [], [], {}, {}
    stack = _stack(cards)
    at = {card["id"]: card for card in stack}
    paths = _column_paths(stack, links)
    onward = _onward(stack, paths)
    top = 0
    for i, group in enumerate(groups):
        last = i == len(groups) - 1
        tiles, rails, height = _tiles(group.tiles, top)
        service = {**group.service, "x": SERVICE_X, "y": top + 24, "w": SERVICE_W, "h": 92 if len(group.service["rows"]) > 1 else 50}
        hub = service["y"] + service["h"] // 2
        titles.append({"x": 18, "y": top + 9, "mark": group.mark, "text": group.title})
        nodes += [*tiles, service]
        wires += _rails(group.id, tiles, rails, hub)
        for tile in tiles:
            if tile["shape"] == "tile":
                pulses[tile["id"]] = _pulse(tile, rails[tile["id"]], hub, group.colors.get(tile["id"], "#ecedef"))
        target = at.get(group.feeds or (stack[0]["id"] if stack else ""))
        if target:
            path = _to_column(hub, _port(target))
            wires.append(wire(f"{group.id}:feeds", service["id"], target["id"], path=path, arrow=True))
            flow[service["id"]] = [{"path": path, "ms": 420 if abs(hub - _port(target)) < 2 else 620, "flash": target["id"]}, *onward.get(target["id"], [])]
        if last and ghost:
            box, extra = _ghost(ghost, len(group.tiles), top, height)
            nodes.append(box)
            height += extra
        top += height
    if not groups and ghost:
        nodes.append({**ghost, "x": LEFT, "y": 46, "w": 267, "h": 48})
        top = 144
    wires += [wire(f"{a}:{b}", a, b, path=path, arrow=True) for (a, b), path in paths.items()]
    bottom = max((card["y"] + card["h"] for card in stack), default=0)
    right = max((part[-2] for path in paths.values() for part in path), default=0)
    return {"kind": "live", "size": [max(776, right + 8), max(420, top - 12, bottom + 16)], "fit": [0.7, 1.25], "dots": True, "titles": titles, "lanes": [],
            "nodes": [*nodes, *stack], "wires": wires, "pulses": pulses, "flow": flow}


def _tiles(tiles: list[Node], top: int) -> tuple[list[Node], dict[str, int], int]:
    """Até 6 apps numa fila de tiles grandes; depois duas e três filas menores. Passou de 27, o último vira "+N"."""
    shown = tiles
    if len(tiles) > 27:
        rest = len(tiles) - 26
        shown = [*tiles[:26], {"id": "more", "shape": "more", "title": f"+{rest}", "state": "idle", "action": {"id": "ui.apps", "label": f"{rest} more apps", "style": "plain"}}]
    rows = 1 if len(shown) <= 6 else 2 if len(shown) <= 14 else 3
    columns = max(5, -(-len(shown) // rows))
    cell = SPREAD / columns
    size = int(min({1: 48, 2: 34, 3: 26}[rows], cell - (6 if rows < 3 else 4)))
    step = {1: 46, 2: 46, 3: 35}[rows]
    placed, rails = [], {}
    for i, tile in enumerate(shown):
        rail = top + 38 + (i // columns) * step
        x = LEFT + (i % columns) * cell + (cell - size) / 2
        node = {**tile, "x": round(x), "y": rail + 8, "w": size, "h": size}
        if len(shown) > 5:
            node.pop("label", None)
        placed.append(node)
        rails[tile["id"]] = rail
    return placed, rails, 144 if rows < 3 else 152


def _rails(group: str, tiles: list[Node], rails: dict[str, int], hub: int) -> list[dict[str, Any]]:
    """Cada fila tem um trilho até a peça da nuvem. Quem já chega é linha cheia; quem ainda está sendo feito, pontilhada."""
    wires = []
    for rail in sorted(set(rails.values())):
        row = [t for t in tiles if rails[t["id"]] == rail and t["shape"] == "tile" and t["state"] != "idle"]
        on = [t for t in row if t["state"] not in ("building", "needs_you")]
        soon = [t for t in row if t not in on]
        trunk = [["C", 300, rail, 288, hub, 306, hub], ["L", 318, hub]]
        first = min((_middle(t) for t in on), default=None)
        if on:
            wires.append(wire(f"{group}:{rail}", None, None, path=[["M", first, rail], ["L", RAIL_END, rail], *trunk], tone="dim", arrow=True))
            wires.append(wire(f"{group}:{rail}:up", None, None, path=_stubs(on, rail), tone="dim"))
        if soon:
            start = min(_middle(t) for t in soon)
            if first is None:
                wires.append(wire(f"{group}:{rail}:soon", None, None, path=[["M", start, rail], ["L", RAIL_END, rail], *trunk], style="dots", arrow=True))
            elif start < first:
                wires.append(wire(f"{group}:{rail}:soon", None, None, path=[["M", start, rail], ["L", first, rail]], style="dots"))
            wires.append(wire(f"{group}:{rail}:soon:up", None, None, path=_stubs(soon, rail), style="dots"))
    return wires


def _stubs(tiles: list[Node], rail: int) -> Path:
    return [part for t in tiles for part in (["M", _middle(t), rail], ["L", _middle(t), t["y"]])]


def _pulse(tile: Node, rail: int, hub: int, color: str) -> dict[str, Any]:
    x = _middle(tile)
    length = 324 - x + abs(hub - rail)
    path = [["M", x, tile["y"]], ["L", x, rail + 6], ["Q", x, rail, x + 6, rail], ["L", RAIL_END, rail], ["C", 300, rail, 288, hub, 306, hub], ["L", 318, hub]]
    return {"color": color, "ms": round(430 + length * 1.1), "path": path}


def _to_column(hub: int, port: int) -> Path:
    start = SERVICE_X + SERVICE_W
    if abs(hub - port) < 2:
        return [["M", start, hub], ["L", COLUMN_X - 2, hub]]
    turn = min(10, abs(port - hub) // 2) * (1 if port > hub else -1)
    return [["M", start, hub], ["L", 512, hub], ["Q", 522, hub, 522, hub + turn], ["L", 522, port - turn], ["Q", 522, port, 532, port], ["L", COLUMN_X - 2, port]]


def _stack(cards: list[Node]) -> list[Node]:
    y, placed = 24, []
    for card in cards:
        height = _short_height(card)
        placed.append({**card, "x": COLUMN_X, "y": y, "w": COLUMN_W, "h": height})
        y += height + 21
    return placed


def _short_height(card: Node) -> int:
    body = sum(7 + _block(block, slim=True) for block in card.get("body") or ())
    return 52 + body if body else 50


def _column_paths(stack: list[Node], links: list[tuple[str, str]]) -> dict[tuple[str, str], Path]:
    """Vizinho liga em linha reta. Quem pula um cartão vai por fora, cada fio no seu trilho."""
    at = {card["id"]: i for i, card in enumerate(stack)}
    right, x = COLUMN_X + COLUMN_W, COLUMN_X + COLUMN_W // 2
    paths: dict[tuple[str, str], Path] = {}
    rails: list[list[tuple[int, int]]] = []
    for a, b in sorted((l for l in links if l[0] in at and l[1] in at), key=lambda l: (at[l[1]], at[l[0]])):
        one, two = stack[at[a]], stack[at[b]]
        if at[b] - at[a] == 1:
            paths[a, b] = [["M", x, one["y"] + one["h"]], ["L", x, two["y"] - 3]]
            continue
        y1, y2 = one["y"] + one["h"] // 2, two["y"] + two["h"] // 2
        free = next((i for i, rail in enumerate(rails) if all(y2 < up or y1 > down for up, down in rail)), len(rails))
        if free == len(rails):
            rails.append([])
        rails[free].append((y1, y2))
        out = right + 8 + 6 * free
        paths[a, b] = [["M", right, y1], ["Q", out, y1, out, y1 + 8], ["L", out, y2 - 8], ["Q", out, y2, right + 2, y2]]
    return paths


def _onward(stack: list[Node], paths: dict[tuple[str, str], Path]) -> dict[str, list[dict[str, Any]]]:
    """Para cada cartão, os trechos que o dado ainda percorre depois dele, na ordem."""
    ways: dict[str, list[dict[str, Any]]] = {}
    for card in stack:
        seen, way = {card["id"]}, []
        for (a, b), path in paths.items():
            if a in seen and b not in seen:
                seen.add(b)
                way.append({"path": path, "ms": 420, "flash": b})
        ways[card["id"]] = way
    return ways


def _ghost(ghost: Node, count: int, top: int, height: int) -> tuple[Node, int]:
    if 0 < count <= 2:
        x = LEFT + count * 54 + 10
        return {**ghost, "x": x, "y": top + 46, "w": 283 - x, "h": 48}, 0
    return {**ghost, "x": LEFT, "y": top + height, "w": 267, "h": 48}, 60


# ---- passos: colunas da esquerda para a direita


def steps(nodes: list[Node], links: list[tuple[str, str]], *, moved: dict[str, tuple[int, int]] | None = None, ghost: Node | None = None) -> dict[str, Any]:
    """`nodes` na ordem do pipeline, com `role`: start, source, step, check, destination. Conferência de um passo só fica embaixo dele."""
    parents = {n["id"]: [a for a, b in links if b == n["id"]] for n in nodes}
    role = {n["id"]: n["role"] for n in nodes}
    column, under = _columns(nodes, parents, role)
    boxes = {n["id"]: {**{k: v for k, v in n.items() if k != "role"}, "w": _width(role[n["id"]]), "h": _tall_height(n)} for n in nodes}
    if ghost:
        boxes[ghost["id"]] = {**ghost, "w": STEP_W, "h": 72}
        column[ghost["id"]] = max(column.values(), default=0)
    count = max(column.values(), default=0) + 1
    stacks = [[i for i in boxes if column[i] == c] for c in range(count)]
    for c in range(1, count):
        stacks[c] = _uncross(stacks[c], stacks[c - 1], parents, under)
    gaps = [40 if len(s) > 2 else 66 if s and role.get(s[0]) == "source" else 64 for s in stacks]
    totals = [sum(boxes[i]["h"] for i in s) + g * (len(s) - 1) for s, g in zip(stacks, gaps)]
    height = max(456, *(t + 56 for t in totals)) if totals else 456
    x = 14
    for c, stack in enumerate(stacks):
        y = (height - totals[c]) // 2 if c == 0 else min(40, (height - totals[c]) // 2)
        for i in stack:
            boxes[i]["x"], boxes[i]["y"] = x, y
            y += boxes[i]["h"] + gaps[c]
        x += max((boxes[i]["w"] for i in stack), default=0) + (42 if c == 0 else 48)
    width = x - 48 + 16
    for i, (left, up) in (moved or {}).items():
        if i in boxes:
            boxes[i]["x"], boxes[i]["y"] = max(0, left), max(0, up)
    right = max((b["x"] + b["w"] + 16 for b in boxes.values()), default=0)
    bottom = max((b["y"] + b["h"] + 24 for b in boxes.values()), default=0)
    wires = [_step_wire(boxes[a], boxes[b], "down" if under.get(b) == a else "side") for a, b in links]
    if ghost and links:
        ends = [n["id"] for n in nodes if role[n["id"]] in ("check", "step")] or [nodes[-1]["id"]]
        wires.append(wire(f"{ends[-1]}:{ghost['id']}", ends[-1], ghost["id"], curve="side", style="dash", tone="dim"))
    return {"kind": "steps", "size": [max(860, width, right), max(height, bottom)], "fit": [0.7, 1.25], "dots": True, "titles": [], "lanes": [],
            "nodes": list(boxes.values()), "wires": wires, "pulses": {}, "flow": {}}


def _columns(nodes: list[Node], parents: dict[str, list[str]], role: dict[str, str]) -> tuple[dict[str, int], dict[str, str]]:
    column: dict[str, int] = {}
    under: dict[str, str] = {}
    for node in nodes:
        i, above = node["id"], parents[node["id"]]
        if role[i] == "start":
            column[i] = 0
        elif role[i] == "check" and len(above) == 1 and role[above[0]] == "step" and above[0] not in under.values():
            column[i], under[i] = column[above[0]], above[0]
        else:
            column[i] = 1 + max((column[p] for p in above), default=0)
    return column, under


def _uncross(stack: list[str], before: list[str], parents: dict[str, list[str]], under: dict[str, str]) -> list[str]:
    """Quem vem de cima fica em cima: menos fio cruzado. Conferência anda colada no passo dela."""
    place = {i: n for n, i in enumerate(before)}

    def weight(i: str) -> float:
        known = [place[p] for p in parents.get(i, ()) if p in place]
        return sum(known) / len(known) if known else len(before)
    heads = sorted((i for i in stack if i not in under), key=lambda i: (weight(i), stack.index(i)))
    return [j for i in heads for j in (i, *(c for c in stack if under.get(c) == i))]


def _width(role: str) -> int:
    return {"start": START_W, "source": SOURCE_W}.get(role, STEP_W)


def _tall_height(node: Node) -> int:
    body = node.get("body") or ()
    if any(block["type"] == "page" for block in body):
        return 206
    if body:
        return 81 + sum(9 + _block(block, slim=False) for block in body)
    return {"start": 92, "source": 108}.get(node["role"], 104)


def _step_wire(a: Node, b: Node, curve: str) -> dict[str, Any]:
    going = b["state"] == "running" and a["state"] == "ok"
    tone = "live" if going else "strong" if a["state"] == "ok" and b["state"] != "waiting" else "dim"
    return wire(f"{a['id']}:{b['id']}", a["id"], b["id"], curve=curve, tone=tone, ports=True, flow=going)


# ---- onde roda: uma faixa por peça do lugar


def where(lanes: list[dict[str, Any]], start: Node | None, steps_: list[Node], data: list[Node], links: list[tuple[str, str]], *, making: bool = False) -> dict[str, Any]:
    """`lanes`: relógio primeiro, os dados por último. Cada passo tem `lane`. Uma coluna por passo; faixa vazia diz que não custa nada."""
    gap = (860 - 324) / 3 if len(steps_) <= 4 else 178
    columns = [round(LANE_LABEL + i * gap) for i in range(max(len(steps_), len(data), 1))]
    y, tops, drawn = 0, {}, []
    for i, lane in enumerate(lanes):
        height = 66 if i == 0 else 96 if i == len(lanes) - 1 else 98
        tops[lane["id"]] = (y, height)
        drawn.append({"id": lane["id"], "y": y, "h": height, "mark": lane["mark"], "title": lane["title"], "text": lane["text"], "empty": None, "drop": lane.get("drop")})
        y += height
    boxes: dict[str, Node] = {}
    if start:
        boxes[start["id"]] = {**start, "x": columns[0], "y": 10, "w": BOX_W, "h": 46}
    for x, node in zip(columns, steps_):
        top, height = tops[node["lane"]]
        boxes[node["id"]] = {**{k: v for k, v in node.items() if k != "lane"}, "x": x, "y": top + (height - BOX_H) // 2, "w": BOX_W, "h": BOX_H, "drag": True}
    top, height = tops[lanes[-1]["id"]]
    for x, node in zip(columns[len(columns) - len(data):], data):
        boxes[node["id"]] = {**node, "x": x, "y": top + (height - BOX_H) // 2, "w": BOX_W, "h": BOX_H}
    order = list(boxes)
    tone = "live" if making else "strong"
    wires = [wire(f"{a}:{b}", a, b, path=_between(boxes[a], boxes[b], start and start["id"], order), tone=tone, ports=True, flow=making)
             for a, b in links if a in boxes and b in boxes]
    for lane in drawn[1:-1]:
        if not any(s["lane"] == lane["id"] for s in steps_):
            lane["empty"] = {"x": _quiet_column(lane, columns, wires), "text": "Empty, costs nothing"}
    return {"kind": "where", "size": [max(860, columns[-1] + BOX_W + 14), y], "fit": [0.7, 1.2], "dots": False, "titles": [], "lanes": drawn,
            "nodes": list(boxes.values()), "wires": wires, "pulses": {}, "flow": {}}


def here(lane: dict[str, Any], nodes: list[Node], links: list[tuple[str, str]]) -> dict[str, Any]:
    """Tudo num lugar só (este Mac): uma faixa, colunas da esquerda para a direita na ordem em que o dado anda."""
    parents = {n["id"]: [a for a, b in links if b == n["id"]] for n in nodes}
    column: dict[str, int] = {}
    for node in nodes:
        column[node["id"]] = 1 + max((column[p] for p in parents[node["id"]] if p in column), default=-1)
    stacks = [[n for n in nodes if column[n["id"]] == c] for c in range(max(column.values(), default=-1) + 1)]
    height = max(456, *(len(s) * (BOX_H + 26) + 44 for s in stacks)) if stacks else 456
    boxes: dict[str, Node] = {}
    for c, stack in enumerate(stacks):
        top = (height - len(stack) * (BOX_H + 26) + 26) // 2
        for i, node in enumerate(stack):
            boxes[node["id"]] = {**node, "x": LANE_LABEL + c * 194, "y": top + i * (BOX_H + 26), "w": BOX_W, "h": BOX_H, "drag": False}
    wires = [wire(f"{a}:{b}", a, b, curve="side", tone="strong", ports=True) for a, b in links if a in boxes and b in boxes]
    drawn = {"id": lane["id"], "y": 0, "h": height, "mark": lane["mark"], "title": lane["title"], "text": lane["text"], "empty": None, "drop": None}
    return {"kind": "where", "size": [max(860, LANE_LABEL + len(stacks) * 194 - 20), height], "fit": [0.7, 1.2], "dots": False, "titles": [], "lanes": [drawn],
            "nodes": list(boxes.values()), "wires": wires, "pulses": {}, "flow": {}}


def _quiet_column(lane: dict[str, Any], columns: list[int], wires: list[dict[str, Any]]) -> int:
    """A primeira coluna da faixa por onde nenhum fio passa: o texto não fica riscado."""
    busy = set()
    for w in wires:
        points = [part[-2:] for part in w["path"]]
        if min(y for _, y in points) < lane["y"] + lane["h"] and max(y for _, y in points) > lane["y"]:
            busy |= {x for x, _ in points}
    free = [c for c in columns if not any(c - 10 < x < c + BOX_W for x in busy)]
    return (free or columns)[0]


def _between(a: Node, b: Node, start: str | None, order: list[str]) -> Path:
    ax, bx, right, middle = _middle(a), _middle(b), a["x"] + a["w"], a["y"] + a["h"] // 2
    if ax == bx:
        up, down = (a, b) if a["y"] < b["y"] else (b, a)
        line = [["M", ax, up["y"] + up["h"]], ["L", ax, down["y"]]]
        return line if up is a else [["M", *line[1][1:]], ["L", *line[0][1:]]]
    if a["id"] == start:
        return [["M", right, middle], ["C", bx, middle, bx, middle, bx, b["y"]]]
    if a["y"] == b["y"] and bx > ax:
        if order.index(b["id"]) == order.index(a["id"]) + 1:
            return [["M", right, middle], ["L", b["x"], middle]]
        floor = a["y"] + a["h"]
        return [["M", ax, floor], ["C", ax, floor + 20, bx, floor + 20, bx, floor]]
    if b["h"] == BOX_H and b["y"] > a["y"] and not b.get("drag"):
        y, side = b["y"] - 17, 16 if bx > ax else -16
        return [["M", ax, a["y"] + a["h"]], ["L", ax, y - 16], ["Q", ax, y, ax + side, y], ["L", bx - side, y], ["Q", bx, y, bx, b["y"]]]
    y1, y2 = (a["y"] + a["h"], b["y"]) if b["y"] > a["y"] else (a["y"], b["y"] + b["h"])
    bend = max(16, abs(y2 - y1) // 2) * (1 if y2 > y1 else -1)
    return [["M", ax, y1], ["C", ax, y1 + bend, bx, y2 - bend, bx, y2]]


# ---- comum


def wire(id: str, a: str | None, b: str | None, *, path: Path | None = None, curve: str | None = None, style: str = "solid", tone: str = "normal",
         arrow: bool = False, ports: bool = False, flow: bool = False) -> dict[str, Any]:
    return {"id": id, "from": a, "to": b, "path": path, "curve": curve, "style": style, "tone": tone, "arrow": arrow, "ports": ports, "flow": flow}


def _block(block: dict[str, Any], *, slim: bool) -> int:
    lines = len(block.get("lines") or ())
    return {"changes": 10 + 15 * lines, "pairs": 6 + 18 * lines, "checks": 17 * lines, "count": 24 if slim else 26}.get(block["type"], 26)


def _middle(node: Node) -> int:
    return round(node["x"] + node["w"] / 2)


def _port(card: Node) -> int:
    return card["y"] + min(46, card["h"] // 2)
