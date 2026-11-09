# Prefab Design System — Copy-Ready Recipes (`house.css`)

Always pass `css=[house_css]` to `PrefabApp(...)` where `house_css` is read from `skill://prefab-design-system/assets/house.css`.

## 1. Section Header with Eyebrow, Title & Subtitle

```python
from prefab_ui.components import Column, Heading, Muted, Text

with Column(gap=1, css_class="sx-header"):
    Text("OVERVIEW", css_class="sx-eyebrow")
    Heading("Regional Operations Summary", level=2, css_class="sx-title")
    Muted("Live metrics synchronized with your workspace theme.", css_class="sx-sub")
```

## 2. Elevated Card with Media Tile, Rating & Action Footer

```python
from prefab_ui.actions.mcp import SendMessage
from prefab_ui.actions.navigation import OpenLink
from prefab_ui.components import (
    Badge, Button, Card, CardContent, CardFooter, Column, Div, Heading, Icon, Muted, Row, Text
)

with Card(css_class="sx-card"):
    with Div(css_class="sx-media"):
        with Div(css_class="sx-monogram"):
            Icon("building-2", size="lg")
            Text("Healthcare Facility", css_class="sx-eyebrow")
        with Div(css_class="sx-media-top"):
            Badge("Open now", variant="success", css_class="sx-glass-pill")
    with CardContent():
        with Column(gap=2):
            Heading("Austin Heart & Vascular Center", level=3)
            with Row(gap=2, align="center"):
                with Row(gap=1, align="center", css_class="sx-rating"):
                    Icon("star", size="sm", css_class="sx-star")
                    Text("4.9")
                Muted("(312 reviews) · Cardiology · 1.4 mi", css_class="sx-meta")
            Text(
                "Comprehensive preventive and interventional cardiology with same-week consults.",
                css_class="sx-summary",
            )
    with CardFooter():
        with Row(justify="between", align="center", css_class="sx-actions"):
            with Row(gap=1):
                Button(icon="navigation", variant="outline", size="icon-sm", on_click=OpenLink("https://www.google.com/maps"))
                Button(icon="globe", variant="outline", size="icon-sm", on_click=OpenLink("https://example.com"))
            Button(
                "Book",
                icon="calendar",
                variant="default",
                size="sm",
                css_class="sx-cta",
                on_click=SendMessage("Help me book an appointment at Austin Heart & Vascular Center."),
            )
```

## 3. Metric Row & Fit Ring

```python
from prefab_ui.components import Column, Div, Grid, Muted, Ring, Row, Text

with Grid(columns={"default": 1, "md": 3}, gap=3):
    with Div(css_class="sx-wx-metric"):
        with Row(justify="between", align="center"):
            with Column(gap=1):
                Muted("Overall Fit")
                Text("94 / 100", css_class="sx-fit")
            Ring(value=94, min=0, max=100, size="md", variant="success")
```

## 4. Comparison Table with Highlighted Best Cell (`.sx-best`)

```python
from prefab_ui.components import Badge, Table, TableBody, TableCell, TableHead, TableHeader, TableRow, Text

with Table():
    with TableHeader():
        with TableRow():
            TableHead("Criterion", css_class="sx-sticky-col")
            TableHead("Option A")
            TableHead("Option B")
    with TableBody():
        with TableRow():
            TableCell("Wait Time", css_class="sx-sticky-col")
            with TableCell(css_class="sx-best"):
                Text("2 days")
                Badge("Best", variant="success")
            TableCell("11 days")
```

## 5. Empty State (`.sx-empty`)

```python
from prefab_ui.components import Column, Div, Heading, Icon, Muted

with Div(css_class="sx-empty"):
    with Column(gap=2, align="center"):
        Icon("search-x", size="lg")
        Heading("No matching locations found", level=3)
        Muted("Try broadening your search radius or adjusting filters.")
```
