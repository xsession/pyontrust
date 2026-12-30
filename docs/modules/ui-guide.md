# Finding your way: tools, tabs and settings

pyontrust has many tools, and each has tabs and settings. One layer, the same on every page, says what each of them
is for and helps to find the one that is needed. It is added by the gateway to every page it serves, so a tool does not
have to do anything to have it.

## Tools

| I want to… | Do this |
|---|---|
| see every tool with what it is for | **▦ All tools** in the header: cards by kind of work, the recently used first |
| go straight to a tool, a tab or a setting | **Search**, or ++ctrl+k++, and type a few words: *warm up*, *bitrate*, *export* |
| have more room for the tool | **Collapse** at the top of the tool list makes it a strip of icons; its right edge can be dragged to any width |

Choosing a setting in the search opens its tool and its tab, unfolds the advanced settings if it is one of them, and
marks the field.

## Tabs

Under a tab bar a line says what the open tab is for; pointing at another tab says what that one is for. A dot on a
tab means that it holds settings that differ from their default. A page opens on the tab that was open last time.

## Settings

- **What it does.** Under a field, a line says what the setting decides and how to choose it, with the range it
  accepts. It is two lines at most until the field is in use. In a toolbar, where there is no room, the same text is
  the tooltip.
- **Changed from the default.** A changed field has a mark at its side and a **↺** next to its label, which sets it
  back and says what the default is. A group's heading counts its changed settings.
- **Out of range.** A value outside the range is said in words under the field, in place of the explanation.
- **Advanced settings.** Values most people leave alone (thresholds, filter constants, the simulated camera's noise)
  are folded behind **Advanced settings (n)**, which names what is inside. A changed one is never folded away.
- **Groups.** A group of settings has a line under its heading that says what the group decides.

**⚙ Settings**, in the header of the application, or at the lower right of a page that is open alone (or the key ++slash++), is the page's finder: search its settings by
name or explanation, show only the **changed** ones with their values, **reset all**, and switch the explanations and
the advanced settings on or off for every page.

## Where the texts come from

`gateway/web/shell/help/<page>.json` holds, per page, what the page, its tabs, its groups and its fields are for:

```json
{ "page": "thermal",
  "about": "…",
  "tabs": { "live": "…" },
  "sections": { "Timing": "…" },
  "fields": { "cfg-duration": { "help": "…", "advanced": false } } }
```

A tab is named by its `data-tab` value, a group by its heading, a field by its `id`. A field without a text still gets
its range, its changed mark and its place in the finder. A new page needs no code for this: only its help file.
`PYONTRUST_GUIDE=0` starts the gateway without the layer.

## Why it is built this way

The patterns are taken from tools that face the same problem, not invented here:

| Pattern | Used or recommended by |
|---|---|
| Tool list in named groups that narrows to icons | [Fluent navigation view](https://learn.microsoft.com/en-us/windows/apps/design/controls/navigationview) |
| A launcher with a line per tool | [KiCad's project manager](https://docs.kicad.org/9.0/en/kicad/kicad.html), [NI InstrumentStudio](https://www.ni.com/docs/en-US/bundle/instrumentstudio/page/creating-layout.html) |
| One search over pages and commands | [Grafana](https://grafana.com/docs/grafana/latest/search/), [Home Assistant](https://www.home-assistant.io/docs/tools/quick-bar/), [VS Code](https://code.visualstudio.com/api/ux-guidelines/command-palette) |
| Few tabs in one row, each a distinct group | [Nielsen Norman Group](https://www.nngroup.com/articles/tabs-used-right/), [JetBrains](https://plugins.jetbrains.com/docs/intellij/tabs.html), [Carbon](https://carbondesignsystem.com/components/tabs/usage/) |
| Settings in titled groups, a description each | [Windows settings guidelines](https://learn.microsoft.com/en-us/windows/apps/design/app-settings/guidelines-for-app-settings) |
| Search in settings, with a "modified" filter | [VS Code settings editor](https://code.visualstudio.com/docs/configure/settings) |
| A mark on a changed value, and a reset | VS Code, [Qt Designer](https://doc.qt.io/qt-6/designer-widget-mode.html) |
| Rarely used options one level down, never deeper | [Nielsen Norman Group on progressive disclosure](https://www.nngroup.com/articles/progressive-disclosure/) |
| Helper text that stays visible; the error takes its place | [Carbon forms](https://carbondesignsystem.com/components/form/usage/) |
| Tabs and fields usable by keyboard and screen reader | [WAI-ARIA tabs pattern](https://www.w3.org/WAI/ARIA/apg/patterns/tabs/), [W3C forms tutorial](https://www.w3.org/WAI/tutorials/forms/) |
