# Nexo design baseline

Open **[index.html](index.html)** in a browser to review the baseline without installing anything.
Open **[nexo.pen](nexo.pen)** with the pen.dev (Pencil) VS Code extension to edit its layers.

This is the first **source-based draft**, captured from commit `c30a887` on 2026-12-11.
It documents the current Tasks workspace, its objective board, and reusable elements.
It is not an approved redesign or a screenshot of a live session. Sample tasks, usage and
counts illustrate states; they are not live account information.

## What is established

- The horizontal application navigation and separate agent-card row.
- Current / History, urgency groups, project queue, objectives and backlog on the left.
- Task breadcrumb, title, six-step progress, people and decision above the detail tabs.
- The existing detail tab order: **Spec, Trail, Diff, Review, Checks, Logs**.
- Objective view: criteria and task board, with a selected task's detail in the resizable pane alongside the board.
- Slate surfaces, Indigo accent, objective identity colors, spacing and typography
  mapped to existing application tokens in [tokens.json](tokens.json).

The document includes light and dark Diff, Trail, an objective board, a narrower desktop
workspace, and a component sheet. Read [layout-rules.md](layout-rules.md) before UI work.
Draft geometry is representative. Compare with the running app before declaring pixel fidelity.

## Setup on Windows

From the repository in a normal PowerShell terminal:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/design/setup.ps1
```

This installs the official VS Code extension and pinned pen.dev CLI, checks the installed
commands, and opens `design/nexo.pen`. Add `-Desktop` to also download and launch the
official Windows desktop installer. It preserves existing agent configuration.

**Setup status, 2026-12-11:** installation was attempted in the agent environment.
VS Code extension download failed with `EACCES`; npm registry access and the desktop
installer download were also blocked. The editor and CLI are **not installed or verified**.
The script above completes those steps from a terminal with normal network access.
No account has been created and no paid plan has been selected.

The current CLI requires a pen.dev login for editing and exports. Run `pen login`
interactively if prompted; do not put login credentials in this repository.
For external-agent editing, open the document in the editor, enable the desired client in
**Settings > MCP**, and restart that client if needed. Confirm `pencil` is connected before
claiming the integration works. MCP connection remains unverified here.

Official references:
[installation](https://docs.pencil.dev/getting-started/installation),
[CLI](https://docs.pencil.dev/for-developers/pen-cli),
[document schema](https://docs.pencil.dev/for-developers/the-pen-format).

## Review and change workflow

1. Select the matching screen in `nexo.pen`; preserve its shell and component placement.
2. Add a feature using existing components. Put alternative structural layouts on a
   clearly named proposal page, keeping the current baseline available.
3. Review structural layout changes with Carlos before implementing that new structure.
   An explicit request to implement an agreed design already supplies that authorization.
4. Keep design changes and implementation on the same Nexo work branch. Record which
   artboard the implementation follows. Update the rules only for intentional decisions.
5. Regenerate review previews, inspect them, commit and submit through Nexo.

Routine feature changes should not require a new design approval when they fit the
established structure. New features do not authorize moving objectives, changing tab order,
or replacing the application shell.

## Offline review previews

```powershell
python scripts/design/preview.py --check
python scripts/design/preview.py
```

The standard-library previewer renders the limited editable node types used in this
baseline to SVG and a browser index. It reads `nexo.pen`; it never rewrites it. Unsupported
types fail clearly. It is an offline review aid, **not Pencil's rendering engine**. After
installing Pencil, use its own export for the final fidelity check. Files exported by a
newer editor may require updating the previewer to support new node types.

`scripts/design/bootstrap.py` created the first draft from named, editable geometry. It
requires `--out` pointing to a **new file** and refuses to overwrite a design. Future edits
belong in Pencil; do not regenerate over reviewed work.
