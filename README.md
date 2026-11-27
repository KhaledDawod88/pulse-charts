# pulse-charts

Data-driven animated chart cards. Give it a small JSON or CSV spec, get back a
seamless-looping animated GIF and MP4: dark chart cards on a black background,
each chart traced by a red glowing dot with a short trail, staggered across
cards. Built for social posts (LinkedIn autoplay friendly) and quick project
visuals.

**Sample output** (generated from `examples/sample.json` - synthetic demo data):

![pulse-charts sample animation](sample.gif)

Regenerate it yourself in one step:

```
python pulse_charts.py examples/sample.json
```

This writes `examples/pulse_charts.gif` and `examples/pulse_charts.mp4`
(800px wide, 12-second seamless loop, 15 chart cards in 4 sections).

## Requirements

- Python 3.8+
- Pillow (`pip install Pillow`)
- ffmpeg on your PATH (for GIF palette encoding and MP4)

No other dependencies.

## Quick start

```
python pulse_charts.py examples/sample.json --out ./out --name teaser
```

CSV shorthand for a single chart:

```
python pulse_charts.py data.csv --type burndown --title "Burndown" --caption "Work left vs time"
```

CSV rows are either `x,y` pairs or one `y` value per line; `#` starts a comment.

## Spec format (JSON)

```json
{
  "title": "Project Charts Overview",
  "subtitle": "What Do You Need To Track?",
  "byline": "Khaled Dawod",
  "note": "Synthetic sample data",
  "width": 800, "fps": 20, "seconds": 12,
  "cards": [
    {"title": "Burndown Chart", "caption": "Work left vs time",
     "label": "Fixed scope", "type": "burndown",
     "series": [40, 34, 30, 22, 18, 9, 3]}
  ]
}
```

- The layout adapts to the number of cards (1-12; grid columns chosen automatically).
- `label` is optional: a small dashed pill above the card with an arrow.
- `byline` renders as a chip in the banner.

## Card types and series

| type      | series                                   | extras drawn                     |
|-----------|------------------------------------------|----------------------------------|
| line      | `[y, ...]` or `[[x, y], ...]`            | -                                |
| burndown  | `[y, ...]` or `[[x, y], ...]`            | dashed ideal diagonal, area fill |
| burnup    | `[y, ...]` or `[[x, y], ...]`            | dashed scope line, area fill     |
| scurve    | `[y, ...]` or empty (pure S-curve)       | dashed planned (PV) curve, fill  |
| bar       | `[y, ...]`                               | value labels, max bar in red     |
| gantt     | `[[start, end], ...]`                    | today line, milestone diamond    |
| scatter   | `[[x, y], ...]`                          | dashed 85% control line          |
| milestone | `[[x, label], ...]`                      | axis diamonds + tick labels      |
| control   | `[y, ...]`                               | UCL / LCL dashed limits          |
| network   | `nodes`, `edges`, `critical` fields      | critical path in red             |
| roadmap   | `[[start, end], ...]`                    | quarter ticks                    |
| kanban    | `[count per column, ...]`                | To Do / Doing / Done columns     |
| cumflow   | `[[band], [band], ...]` stacked          | layered area bands               |
| raci      | `grid` field of R/A/C/I letters          | color-coded cells                |
| histogram | `[y, ...]` + `capacity`                  | dashed capacity line             |
| heatmap   | `risks` cells + `size`                   | severity gradient grid           |
| pigrid    | `stakeholders` points                    | labeled quadrants                |

## Sections

Group cards under banner pills (Schedule / Progress / ...) with dashed
connectors, like a poster:

```json
{"sections": [{"name": "Schedule", "cards": [...]}, {"name": "Progress", "cards": [...]}]}
```

A flat `"cards": [...]` spec without sections still works.

## How the animation works

Each chart's marks define a path (polyline, bar tops, gantt bars). A signature
red glow dot with a short fading trail travels each path with smoothstep
easing; cards are phase-staggered so the loop always has motion. Everything is
periodic in the frame count, so the loop is seamless.

## License

MIT - see [LICENSE](LICENSE).
