# pyright: strict
"""Prefab copy of the AI Elements `confirmation` component.

Original: `vercel/ai-elements` at commit `ca8be600bfd01b3131f9bf6134b51602a71f4374`,
`packages/elements/src/confirmation.tsx`. Docs: https://elements.ai-sdk.dev/components/confirmation

The original has seven parts. Each has one function here, with the original's class strings
and the original's rules for when a part shows:

| Original               | Here                    | Shows when                                         |
| :--------------------- | :---------------------- | :------------------------------------------------- |
| `Confirmation`         | `confirmation`          | an approval exists and the state is past input     |
| `ConfirmationTitle`    | `confirmation_title`    | always                                             |
| `ConfirmationRequest`  | `confirmation_request`  | state is `approval-requested`                      |
| `ConfirmationAccepted` | `confirmation_accepted` | approved, and the state is one of the answered ones |
| `ConfirmationRejected` | `confirmation_rejected` | rejected, and the state is one of the answered ones |
| `ConfirmationActions`  | `confirmation_actions`  | state is `approval-requested`                      |
| `ConfirmationAction`   | `confirmation_action`   | always                                             |

The original reads `approval` and `state` from React context. Here they live in Prefab state
under `state_key`, as `{"state": ..., "approved": ...}`, and each part shows through `If`
on a Prefab expression (https://prefab.prefect.io/docs/concepts/expressions.md). `state`
takes the original's values: `input-streaming`, `input-available`, `approval-requested`,
`approval-responded`, `output-available`, `output-error`, `output-denied`.

The original is a shadcn `Alert`. Here it is Prefab's `Alert`. Prefab's `AlertDescription`
holds text only, so `confirmation_title` is a `Div` with shadcn's `AlertDescription` classes.

Functions that take children return the Prefab component that holds them, so parts nest with
`with`, the same way Prefab's own components do.
"""

from __future__ import annotations

from typing import Literal

from prefab_ui.actions import Action
from prefab_ui.components import Alert, Button, Div, If
from prefab_ui.rx import Rx

DEFAULT_STATE_KEY = "confirmation"

ConfirmationActionVariant = Literal["default", "destructive", "outline", "secondary", "ghost", "link"]


def _answered(state_key: str) -> Rx:
    state = Rx(f"{state_key}.state")
    return (state == "approval-responded") | (state == "output-denied") | (state == "output-available")


def confirmation(*, state_key: str = DEFAULT_STATE_KEY, css_class: str | None = None) -> Alert:
    """`Confirmation`: the alert. `state_key` names the approval state its parts share."""
    base = "flex flex-col gap-2"
    state = Rx(f"{state_key}.state")
    with If(Rx(state_key) & (state != "input-streaming") & (state != "input-available")):
        alert = Alert(css_class=f"{base} {css_class}" if css_class else base)
    return alert


def confirmation_title(*, css_class: str | None = None) -> Div:
    """`ConfirmationTitle`: holds the request, accepted and rejected texts."""
    # shadcn's AlertDescription classes with the original's `inline` added. The original merges the two
    # with tailwind-merge, which drops `grid` in favour of `inline`; the merged result is written here.
    base = "text-muted-foreground col-start-2 justify-items-start gap-1 text-sm [&_p]:leading-relaxed inline"
    return Div(css_class=f"{base} {css_class}" if css_class else base)


def confirmation_request(*, state_key: str = DEFAULT_STATE_KEY) -> If:
    """`ConfirmationRequest`: shown only while approval is requested."""
    return If(Rx(f"{state_key}.state") == "approval-requested")


def confirmation_accepted(*, state_key: str = DEFAULT_STATE_KEY) -> If:
    """`ConfirmationAccepted`: shown only after the request was approved."""
    return If((Rx(f"{state_key}.approved") == True) & _answered(state_key))  # noqa: E712 - builds an expression


def confirmation_rejected(*, state_key: str = DEFAULT_STATE_KEY) -> If:
    """`ConfirmationRejected`: shown only after the request was rejected."""
    return If((Rx(f"{state_key}.approved") == False) & _answered(state_key))  # noqa: E712 - builds an expression


def confirmation_actions(*, state_key: str = DEFAULT_STATE_KEY, css_class: str | None = None) -> Div:
    """`ConfirmationActions`: the button row, shown only while approval is requested."""
    base = "flex items-center justify-end gap-2 self-end"
    with If(Rx(f"{state_key}.state") == "approval-requested"):
        actions = Div(css_class=f"{base} {css_class}" if css_class else base)
    return actions


def confirmation_action(
    label: str,
    *,
    variant: ConfirmationActionVariant = "default",
    on_click: Action | list[Action] | None = None,
) -> Button:
    """`ConfirmationAction`: one button."""
    return Button(label, variant=variant, button_type="button", css_class="h-8 px-3 text-sm", on_click=on_click)


__all__ = [
    "DEFAULT_STATE_KEY",
    "ConfirmationActionVariant",
    "confirmation",
    "confirmation_accepted",
    "confirmation_action",
    "confirmation_actions",
    "confirmation_rejected",
    "confirmation_request",
    "confirmation_title",
]
