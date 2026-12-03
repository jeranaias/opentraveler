# Third-party notices

OpenTraveler is Apache-2.0. It uses the packages below, unmodified, as installed
dependencies. Versions are the minimums in `pyproject.toml`; check each package's
own license file for the exact terms of the version you install.

## Python runtime dependencies

| Package | License | Notes |
|---|---|---|
| pydantic | MIT | |
| build123d | Apache-2.0 | CAD kernel API |
| cadquery-ocp (OCP) | Apache-2.0 (bindings) | pulled in by build123d; wraps OCCT |
| Open CASCADE Technology (OCCT) | LGPL-2.1 with Open CASCADE exception | shipped inside the OCP wheel, loaded dynamically, not modified |
| ezdxf | MIT | DXF output |
| numpy | BSD-3-Clause | |
| scikit-learn | BSD-3-Clause | |
| mapie | BSD-3-Clause | conformal prediction intervals |
| fastapi | MIT | |
| uvicorn | BSD-3-Clause | |
| httpx | BSD-3-Clause | |
| python-multipart | Apache-2.0 | |
| pg8000 | BSD-3-Clause | PostgreSQL driver for the Carbon database backend |
| reportlab | BSD-3-Clause | PDF output |
| openpyxl | MIT | AS9102 .xlsx output |
| mcp | MIT | Model Context Protocol server |

## Development dependencies

| Package | License |
|---|---|
| pytest | MIT |
| pytest-timeout | MIT |
| ruff | MIT |

## Drawing review tools (`scripts/review_drawings.py`, run with `uv run --with`; not installed by default)

| Package | License |
|---|---|
| pypdfium2 | Apache-2.0 or BSD-3-Clause (bindings); PDFium BSD-3-Clause |
| Pillow | MIT-CMU (HPND) |

## Review UI (`web/`)

| Package | License |
|---|---|
| React, React DOM | MIT |
| @tanstack/react-table | MIT |
| three.js | MIT |
| Vite, @vitejs/plugin-react (build only) | MIT |
| TypeScript (build only) | Apache-2.0 |
| @playwright/test (tests only) | Apache-2.0 |
| @axe-core/playwright, axe-core (tests only: the contrast audit, `npm run a11y`; not distributed) | MPL-2.0 |

## Site (`site/`)

| Package | License | Notes |
|---|---|---|
| Astro | MIT | |
| Starlight (@astrojs/starlight) | MIT | |
| IBM Plex Sans / Plex Mono (via @fontsource) | SIL Open Font License 1.1 | font files served with the site |
| three.js | MIT | |
| sharp | Apache-2.0 | optional, build time only (image resizing); its prebuilt libvips binaries are LGPL-3.0-or-later and are not distributed with the site |
| @resvg/resvg-js | MPL-2.0 | optional, build time only (social preview images); not distributed |

## LGPL components

OCCT is the only LGPL component that OpenTraveler itself uses at run time. It ships inside the OCP wheel that users install
from PyPI; OpenTraveler imports it and does not copy, modify or statically link its
code. You can replace it with a compatible build of your own. (The site build's optional image tool, sharp, also loads an LGPL library at build time; nothing from it is shipped.)
