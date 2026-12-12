# Manual

The user manual for the Z-scan lab window (stage, oscilloscope and Z-scan program), as LaTeX source.

| File | What it is |
|---|---|
| `zscan-manual.tex` | The manual |
| `figures/` | Its screenshots, taken on the simulated bench (the curves in them are made-up data) |
| `make_figures.py` | Retakes the screenshots on the simulated bench; it uses no hardware |

## Edit it with a live preview (dev container)

The repository has a container with LaTeX in it, so nothing has to be installed for LaTeX itself.

1. Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) and, in VS Code, the
   **Dev Containers** extension.
2. Open the repository folder in VS Code and run **Dev Containers: Reopen in Container** (press F1 and
   type it). The first time, it builds the image, which downloads about 1 GB.
3. VS Code opens this `manual` folder inside the container. Open `zscan-manual.tex`.
4. Save the file. The PDF is built and opens in a tab beside the source. It rebuilds on every save.
5. Ctrl+click in the PDF jumps to that line in the source; **LaTeX Workshop: SyncTeX from cursor** goes
   the other way.

The container is only for the manual. The lab programs can't run in it: they need the PC's own COM port,
NI-VISA and screen. To go back, run **Dev Containers: Reopen Folder Locally**.

The same container works in GitHub Codespaces, with no Docker on your own PC.

## Build the PDF without the container

With pdfLaTeX, twice so the table of contents is filled in:

    pdflatex zscan-manual.tex
    pdflatex zscan-manual.tex

It needs only standard packages (TeX Live or MiKTeX). On Overleaf, upload `zscan-manual.tex` and the
`figures` folder.

## Status

The source has been checked by a script (balanced braces and environments, table widths, figures and
cross-references). It had not been compiled when this was written, and the container had not been built,
because the lab PC has neither LaTeX nor Docker. Expect to fix a small error or two on the first build.

## Retake the screenshots

After a change to a window, on the PC itself (not in the container), from `ZSCANPROG/python`:

    uv run python ../../manual/make_figures.py
