# pyright: strict
"""Prefab copy of the AI Elements `plan` component.

Original: `vercel/ai-elements` at commit `ca8be600bfd01b3131f9bf6134b51602a71f4374`,
`packages/elements/src/plan.tsx`. Docs: https://elements.ai-sdk.dev/components/plan

The original has eight parts. Each has one function here, with the original's class strings,
icon and hidden label:

| Original          | Here               |
| :---------------- | :----------------- |
| `Plan`            | `plan`             |
| `PlanHeader`      | `plan_header`      |
| `PlanTitle`       | `plan_title`       |
| `PlanDescription` | `plan_description` |
| `PlanAction`      | `plan_action`      |
| `PlanContent`     | `plan_content`     |
| `PlanFooter`      | `plan_footer`      |
| `PlanTrigger`     | `plan_trigger`     |

The original is a shadcn `Card` inside a Radix `Collapsible`. Here the card parts are Prefab's
own `Card`, `CardHeader`, `CardTitle`, `CardDescription`, `CardContent` and `CardFooter`
(https://prefab.prefect.io/docs/components/card.md). The open state is a Prefab state key:
the trigger is an icon `Button` whose click runs `ToggleState`, and the content is shown with
`If`. Prefab has no `CardAction`, so `plan_action` is a `Div` with shadcn's `CardAction` classes.

Functions that take children return the Prefab component that holds them, so parts nest with
`with`, the same way Prefab's own components do.
"""

from __future__ import annotations

from prefab_ui.actions import SetState, ToggleState
from prefab_ui.components import (
    Button,
    Card,
    CardContent,
    CardDescription,
    CardFooter,
    CardHeader,
    CardTitle,
    Div,
    If,
)

DEFAULT_STATE_KEY = "plan_open"


def plan(*, default_open: bool = False, state_key: str = DEFAULT_STATE_KEY, css_class: str | None = None) -> Card:
    """`Plan`: the card. `state_key` names the open and closed state its parts share."""
    base = "shadow-none"
    return Card(
        css_class=f"{base} {css_class}" if css_class else base,
        on_mount=SetState(state_key, True) if default_open else None,
    )


def plan_header(*, css_class: str | None = None) -> CardHeader:
    """`PlanHeader`: holds the title, the description and the trigger."""
    base = "flex items-start justify-between"
    return CardHeader(css_class=f"{base} {css_class}" if css_class else base)


def plan_title(title: str, *, css_class: str | None = None) -> CardTitle:
    """`PlanTitle`: the plan's name."""
    return CardTitle(title, css_class=css_class)


def plan_description(description: str, *, css_class: str | None = None) -> CardDescription:
    """`PlanDescription`: what the plan does."""
    base = "text-balance"
    return CardDescription(description, css_class=f"{base} {css_class}" if css_class else base)


def plan_action(*, css_class: str | None = None) -> Div:
    """`PlanAction`: holds the plan's action buttons."""
    base = "col-start-2 row-span-2 row-start-1 self-start justify-self-end"
    return Div(css_class=f"{base} {css_class}" if css_class else base)


def plan_content(*, state_key: str = DEFAULT_STATE_KEY, css_class: str | None = None) -> CardContent:
    """`PlanContent`: the body, shown while the plan is open."""
    with If(state_key):
        content = CardContent(css_class=css_class)
    return content


def plan_footer(*, css_class: str | None = None) -> CardFooter:
    """`PlanFooter`: the bottom row, usually for `plan_action`."""
    # shadcn's CardFooter has no divider or fill; Prefab's has both, so they are turned off here.
    base = "border-t-0 bg-transparent"
    return CardFooter(css_class=f"{base} {css_class}" if css_class else base)


def plan_trigger(*, state_key: str = DEFAULT_STATE_KEY, css_class: str | None = None) -> Button:
    """`PlanTrigger`: the icon button that opens and closes the content."""
    base = "size-8"
    return Button(
        "",
        icon="chevrons-up-down",
        variant="ghost",
        size="icon",
        aria_label="Toggle plan",
        css_class=f"{base} {css_class}" if css_class else base,
        on_click=ToggleState(state_key),
    )


__all__ = [
    "DEFAULT_STATE_KEY",
    "plan",
    "plan_action",
    "plan_content",
    "plan_description",
    "plan_footer",
    "plan_header",
    "plan_title",
    "plan_trigger",
]
