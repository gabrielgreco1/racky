"""A folha de um login em andamento (SignInDoc). Conta pura sobre `signin.Flow`: o que a pessoa digitou nunca volta para cá."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from racky.control import words

if TYPE_CHECKING:
    from racky.control.signin import Flow

SAYS = {
    "browser": "Continue in your browser. This closes by itself.",
    "code": "Type this code on the page that opened.",
    "window": "Sign in on the window that opened. Racky never sees the password.",
    "checking": "Checking with {subject}",
    "confirm": "Confirm on this Mac.",
    "done": "Signed in",
}


def document(flow: Flow) -> dict[str, Any]:
    form = flow.fields if flow.state in ("app", "key") else ()
    text = flow.text or SAYS.get(flow.state, "").format(subject=flow.subject) or None
    return {"id": flow.id, "mark": flow.mark, "title": flow.title, "state": flow.state, "text": text,
            "steps": [{"text": one["text"], "url": _link(one.get("url"))} for one in flow.steps], "url": _link(flow.url), "code": flow.code or None,
            "fields": [{"id": one["name"], "label": one["title"], "secret": bool(one.get("secret")), "help": one.get("help")} for one in form],
            "account": words.visible(flow.account) or None, "goes_to": _goes(flow), "actions": _actions(flow)}


def _goes(flow: Flow) -> dict[str, Any] | None:
    """Todos os endereços, sem "and 3 more": é aqui que a pessoa vê quem recebe."""
    if not flow.goes:
        return None
    return {"text": f"Goes only to {words.listed([words.visible(one) for one in flow.goes], most=len(flow.goes))}.",
            "by": f"Connector written by {words.AGENTS.get(flow.by, 'an agent')}." if flow.by else None}


def _actions(flow: Flow) -> list[dict[str, Any]]:
    def act(id: str, label: str, style: str, **more: Any) -> dict[str, Any]:
        return {"id": id, "label": label, "style": style, "args": {"id": flow.id}, **more}

    if flow.state == "done":
        return [act("sign_in.close", "Done", "primary")]
    if flow.choices:
        return [act(one["id"], one["label"], one["style"], args={"id": flow.id, **one.get("args", {})}, **({"off": one["off"]} if one.get("off") else {}))
                for one in flow.choices]
    found = [act("sign_in.cancel", "Cancel", "plain")]
    if flow.state in ("app", "key"):
        found += [act("sign_in.other", flow.other, "plain")] if flow.other else []
        found += [act("sign_in.next", "Connect" if flow.state == "key" else "Continue", "primary")]
    elif flow.state == "browser" and _link(flow.url):
        found += [act("ui.open", "Open again", "outline", args={"url": flow.url})]
    elif flow.state in ("install", "failed"):
        found += [act("sign_in.again", "Check again" if flow.state == "install" else "Try again", "primary")]
    return found


def _link(url: Any) -> str | None:
    """Só `https:` vira botão."""
    return url if isinstance(url, str) and url.startswith("https://") and not any(one.isspace() for one in url) else None
