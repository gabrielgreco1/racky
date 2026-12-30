"""O Firestore de mentira: só o que o Racky usa, com as regras das páginas do Google e o que o emulador oficial respondeu."""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Callable
from typing import Any

from tests.fakes.gcp.wire import Wrong

_PATH = re.compile(r"(projects/[^/]+/databases/([^/]+)/documents)(?:/racky/[^/]+/parts/[^/]+)?")
_FIELD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|`(?:[^`\\]|\\.)+`")


class Firestore:
    def __init__(self, now: Callable[[], float]):
        self._now = now
        self._last = 0
        self.databases: dict[str, dict[str, dict[str, Any]]] = {}

    def answer(self, path: str, verb: str, body: dict[str, Any]) -> Any:
        found = _PATH.fullmatch(path)
        if not found:
            raise Wrong(404, "NOT_FOUND", f"no such path {path}")
        root, database = found[1], found[2]
        if database not in self.databases:
            raise Wrong(404, "NOT_FOUND", f"The database {database} does not exist for project.")
        docs = self.databases[database]
        if verb == "listCollectionIds":
            only(body, "pageSize", "pageToken")
            return {"collectionIds": sorted({name.removeprefix(f"{root}/").partition("/")[0] for name in docs})} if docs else {}
        if verb == "batchGet":
            only(body, "documents")
            return [{**({"found": docs[name]} if name in docs else {"missing": name}), "readTime": self._stamp()}
                    for name in body["documents"] if self._good(root, name)]
        if verb == "commit":
            only(body, "writes")
            return self._commit(root, docs, body["writes"])
        if verb == "runQuery":
            only(body, "structuredQuery")
            rows = self._query(path, docs, body["structuredQuery"])
            said = [{"document": docs[name], "readTime": self._stamp()} for name in rows] or [{"readTime": self._stamp()}]
            return [*said[:-1], {**said[-1], "done": True}]
        if verb == "runAggregationQuery":
            ask = body["structuredAggregationQuery"]
            only(ask, "structuredQuery", "aggregations")
            if ask["aggregations"] != [{"alias": "n", "count": {}}]:
                raise Wrong(400, "INVALID_ARGUMENT", "unexpected aggregation")
            rows = self._query(path, docs, ask["structuredQuery"])
            return [{"result": {"aggregateFields": {"n": {"integerValue": str(len(rows))}}}, "readTime": self._stamp(), "done": True}]
        raise Wrong(404, "NOT_FOUND", f"no such verb {verb}")

    def expire(self, database: str) -> None:
        """O que a política de TTL faz, quando ela resolve passar."""
        now = self._now()
        docs = self.databases[database]
        for name in [name for name, doc in docs.items() if "expires" in doc["fields"]]:
            if dt.datetime.fromisoformat(docs[name]["fields"]["expires"]["timestampValue"]).timestamp() <= now:
                del docs[name]

    def forget(self, database: str, groups: list[str]) -> None:
        """O `bulk-delete`: tudo o que está em coleções com estes nomes, em qualquer lugar do banco."""
        docs = self.databases[database]
        for name in [name for name in docs if name.split("/")[-2] in groups]:
            del docs[name]

    def _commit(self, root: str, docs: dict[str, Any], writes: list[dict[str, Any]]) -> dict[str, Any]:
        after, results, at = dict(docs), [], self._stamp()
        for write in writes:
            only(write, "update", "updateMask", "updateTransforms", "delete", "currentDocument")
            name = write["delete"] if "delete" in write else write["update"]["name"]
            self._good(root, name)
            self._check(after.get(name), write.get("currentDocument"), name)
            if "delete" in write:
                after.pop(name, None)
                results.append({})
                continue
            fields, sums = self._changed(after.get(name), write)
            old = after.get(name)
            same = old is not None and old["fields"] == fields
            after[name] = {"name": name, "fields": fields, "createTime": old["createTime"] if old else at,
                           "updateTime": old["updateTime"] if same else at}
            results.append({"updateTime": after[name]["updateTime"], **({"transformResults": sums} if sums else {})})
        docs.clear()
        docs.update(after)
        return {"writeResults": results, "commitTime": at}

    def _check(self, old: dict[str, Any] | None, rule: dict[str, Any] | None, name: str) -> None:
        if not rule:
            return
        only(rule, "exists", "updateTime")
        if rule.get("exists") is False and old is not None:
            raise Wrong(409, "ALREADY_EXISTS", f"Document already exists: {name}")
        if "updateTime" in rule:
            if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,9})?Z", rule["updateTime"]):
                raise Wrong(400, "INVALID_ARGUMENT", "Invalid value at 'writes[0].current_document.update_time' (TYPE_TIMESTAMP)")
            if old is None or old["updateTime"] != rule["updateTime"]:
                raise Wrong(400, "FAILED_PRECONDITION", "the stored version does not match the required base version")

    def _changed(self, old: dict[str, Any] | None, write: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        new = write["update"].get("fields", {})
        for value in new.values():
            if len(value.get("stringValue", "").encode()) > 1_048_487:
                raise Wrong(400, "INVALID_ARGUMENT", 'The value of property "data" is longer than 1048487 bytes.')
        fields = dict(new)
        if "updateMask" in write:  # só os campos da máscara mudam
            paths = write["updateMask"].get("fieldPaths", [])
            fields = {**json.loads(json.dumps(old["fields"] if old else {})), **{path: new[path] for path in paths if path in new}}
        sums = []
        for change in write.get("updateTransforms", ()):
            only(change, "fieldPath", "increment")
            steps = _FIELD.findall(change["fieldPath"])
            if ".".join(steps) != change["fieldPath"] or len(steps) != 2:
                raise Wrong(400, "INVALID_ARGUMENT", f"Invalid property path {change['fieldPath']}")
            field = re.sub(r"\\(.)", r"\1", steps[1][1:-1]) if steps[1].startswith("`") else steps[1]
            inside = fields.setdefault(steps[0], {"mapValue": {"fields": {}}})["mapValue"].setdefault("fields", {})
            total = int(inside.get(field, {"integerValue": "0"})["integerValue"]) + int(change["increment"]["integerValue"])
            inside[field] = {"integerValue": str(total)}
            sums.append(inside[field])
        return fields, sums

    def _query(self, parent: str, docs: dict[str, Any], ask: dict[str, Any]) -> list[str]:
        only(ask, "from", "where", "orderBy", "limit")
        (source,) = ask["from"]
        only(source, "collectionId", "allDescendants")
        here = f"{parent}/{source['collectionId']}"
        rows = sorted((name for name in docs if name.rpartition("/")[0] == here or source.get("allDescendants") and name.startswith(f"{parent}/")
                       and name.split("/")[-2] == source["collectionId"]), key=str.encode)
        for one in ask.get("where", {}).get("compositeFilter", {}).get("filters", ()):
            rule = one["fieldFilter"]
            edge = rule["value"]["referenceValue"]
            if rule["field"] != {"fieldPath": "__name__"} or edge.rpartition("/")[0] != here:
                raise Wrong(400, "INVALID_ARGUMENT", "The __name__ filter value must be a document of the same collection.")
            keep = {"GREATER_THAN": lambda name, edge: name > edge, "LESS_THAN_OR_EQUAL": lambda name, edge: name <= edge}[rule["op"]]
            rows = [name for name in rows if keep(name.encode(), edge.encode())]
        return rows[:ask.get("limit", len(rows))]

    def _good(self, root: str, name: str) -> bool:
        pieces = name.removeprefix(root + "/").split("/")
        # A regra do Google é só ter um número par de pedaços. O caminho é o nosso: cada pipeline mora no canto dele.
        bad = len(pieces) != 6 or pieces[::2] != ["racky", "parts", f"racky-{pieces[1]}"]
        bad = bad or any(not one or one in (".", "..") or re.fullmatch("__.*__", one) or len(one.encode()) > 1500 for one in pieces)
        if bad:
            raise Wrong(400, "INVALID_ARGUMENT", f'Document name "{name}" is not valid.')
        return True

    def _stamp(self) -> str:
        """Sempre maior que a anterior, em microssegundos, como a de verdade."""
        self._last = max(self._last + 1, int(self._now() * 1_000_000))
        moment = dt.datetime.fromtimestamp(self._last // 1_000_000, dt.timezone.utc)
        return f"{moment:%Y-%m-%dT%H:%M:%S}.{self._last % 1_000_000:06d}Z"


def only(body: dict[str, Any], *names: str) -> None:
    """O Google recusa campo que não conhece."""
    for name in body:
        if name not in names:
            raise Wrong(400, "INVALID_ARGUMENT", f'Invalid JSON payload received. Unknown name "{name}": Cannot find field.')
