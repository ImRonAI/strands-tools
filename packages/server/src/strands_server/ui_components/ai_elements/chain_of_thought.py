# pyright: strict
"""Prefab copy of the AI Elements `chain-of-thought` component.

Original: `vercel/ai-elements` at commit `ca8be600bfd01b3131f9bf6134b51602a71f4374`,
`packages/elements/src/chain-of-thought.tsx`. Docs:
https://elements.ai-sdk.dev/components/chain-of-thought

The original has seven parts. Each has one function here, with the original's class
strings, icons, default text and step states:

| Original                      | Here                              |
| :---------------------------- | :-------------------------------- |
| `ChainOfThought`              | `chain_of_thought`                |
| `ChainOfThoughtHeader`        | `chain_of_thought_header`         |
| `ChainOfThoughtContent`       | `chain_of_thought_content`        |
| `ChainOfThoughtStep`          | `chain_of_thought_step`           |
| `ChainOfThoughtSearchResults` | `chain_of_thought_search_results` |
| `ChainOfThoughtSearchResult`  | `chain_of_thought_search_result`  |
| `ChainOfThoughtImage`         | `chain_of_thought_image`          |

The original keeps its open state in React context and toggles it from the header. Here
the open state is a Prefab state key. The header is a Prefab `Button` with the brain icon
whose click runs `ToggleState`, and the content is shown with `If`
(https://prefab.prefect.io/docs/components/button.md,
https://prefab.prefect.io/docs/actions/update-state.md). Give each Chain of Thought on a
page its own `state_key`.

Functions that take children return the Prefab component that holds them, so parts nest
with `with`, the same way Prefab's own components do.
"""

from __future__ import annotations

from typing import Literal

from prefab_ui.actions import SetState, ToggleState
from prefab_ui.components import Badge, Button, Div, Else, Icon, If, Span, Text

ChainOfThoughtStepStatus = Literal["complete", "active", "pending"]

_STEP_STATUS_STYLES: dict[ChainOfThoughtStepStatus, str] = {
    "active": "text-foreground",
    "complete": "text-muted-foreground",
    "pending": "text-muted-foreground/50",
}


DEFAULT_STATE_KEY = "chain_of_thought_open"

_CHEVRON = "pointer-events-none absolute top-1/2 right-0 -translate-y-1/2 text-muted-foreground transition-transform"


def chain_of_thought(
    *,
    default_open: bool = False,
    state_key: str = DEFAULT_STATE_KEY,
    css_class: str | None = None,
) -> Div:
    """`ChainOfThought`: the root. `state_key` names the open and closed state its parts share."""
    base = "not-prose w-full space-y-4"
    return Div(
        css_class=f"{base} {css_class}" if css_class else base,
        on_mount=SetState(state_key, True) if default_open else None,
    )


def chain_of_thought_header(
    title: str = "Chain of Thought",
    *,
    state_key: str = DEFAULT_STATE_KEY,
    css_class: str | None = None,
) -> None:
    """`ChainOfThoughtHeader`: the brain icon, the title and the chevron. A click opens or closes the content."""
    base = (
        "flex h-auto w-full items-center justify-start gap-2 p-0 font-normal text-muted-foreground text-sm "
        "transition-colors hover:bg-transparent hover:text-foreground"
    )
    with Div(css_class="relative"):
        Button(
            title,
            icon="brain",
            variant="ghost",
            css_class=f"{base} {css_class}" if css_class else base,
            on_click=ToggleState(state_key),
        )
        with If(state_key):
            Icon("chevron-down", size="sm", css_class=f"{_CHEVRON} rotate-180")
        with Else():
            Icon("chevron-down", size="sm", css_class=f"{_CHEVRON} rotate-0")


def chain_of_thought_content(*, state_key: str = DEFAULT_STATE_KEY, css_class: str | None = None) -> Div:
    """`ChainOfThoughtContent`: the body, shown while the Chain of Thought is open."""
    base = "mt-2 space-y-3 text-popover-foreground outline-none"
    with If(state_key):
        content = Div(css_class=f"{base} {css_class}" if css_class else base)
    return content


def chain_of_thought_step(
    label: str,
    *,
    icon: str = "dot",
    description: str | None = None,
    status: ChainOfThoughtStepStatus = "complete",
    css_class: str | None = None,
) -> Div:
    """`ChainOfThoughtStep`: one step with its icon, connector line, label and optional description.

    A step with children holds search results, an image, or more text. A step without
    children is plain reasoning text.
    """
    base = f"flex gap-2 text-sm {_STEP_STATUS_STYLES[status]} fade-in-0 slide-in-from-top-2 animate-in"
    with Div(css_class=f"{base} {css_class}" if css_class else base):
        with Div(css_class="relative mt-0.5"):
            Icon(icon, size="sm")
            Div(css_class="absolute top-7 bottom-0 left-1/2 -mx-px w-px bg-border")
        with Div(css_class="flex-1 space-y-2 overflow-hidden") as body:
            with Div():
                Span(label)
            if description:
                with Div(css_class="text-muted-foreground text-xs"):
                    Span(description)
    return body


def chain_of_thought_search_results(*, css_class: str | None = None) -> Div:
    """`ChainOfThoughtSearchResults`: the row that holds search result badges."""
    base = "flex flex-wrap items-center gap-2"
    return Div(css_class=f"{base} {css_class}" if css_class else base)


def chain_of_thought_search_result(label: str, *, css_class: str | None = None) -> Badge:
    """`ChainOfThoughtSearchResult`: one search result badge."""
    base = "gap-1 px-2 py-0.5 font-normal text-xs"
    return Badge(label, variant="secondary", css_class=f"{base} {css_class}" if css_class else base)


def chain_of_thought_image(*, caption: str | None = None, css_class: str | None = None) -> Div:
    """`ChainOfThoughtImage`: the framed image area with an optional caption."""
    base = "mt-2 space-y-2"
    with Div(css_class=f"{base} {css_class}" if css_class else base):
        frame = Div(
            css_class="relative flex max-h-[22rem] items-center justify-center overflow-hidden rounded-lg bg-muted p-3"
        )
        if caption:
            Text(caption, css_class="text-muted-foreground text-xs")
    return frame


__all__ = [
    "DEFAULT_STATE_KEY",
    "ChainOfThoughtStepStatus",
    "chain_of_thought",
    "chain_of_thought_content",
    "chain_of_thought_header",
    "chain_of_thought_image",
    "chain_of_thought_search_result",
    "chain_of_thought_search_results",
    "chain_of_thought_step",
]
