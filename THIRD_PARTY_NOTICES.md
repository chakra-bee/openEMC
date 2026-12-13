# Third-party notices

openEMC itself is licensed under the MIT License (see [`LICENSE`](LICENSE)).
It depends on the third-party software listed below. This file records the
licenses and notices for those components. **Third-party components keep their
own licenses**; nothing in this file changes the license of openEMC or of any
third-party component.

Nothing here is legal advice; see each project's own LICENSE for the
authoritative terms. Versions recorded below were verified on 2026-12-13 from
the packages installed in the local `venv/`; refresh the table with
`pip-licenses` before a release (see `docs/licensing.md` §6.4).

## Python dependencies

These packages are imported in-process by openEMC. A normal `pip install openemc`
resolves them from PyPI on the user's machine; their notice obligations are
triggered when *we* convey them, i.e. when openEMC is redistributed as a bundled
application.

| Package | Version | License (SPDX) |
|---|---|---|
| numpy | 2.5.5 | BSD-3-Clause (wheel bundles other permissive components: 0BSD, MIT, Zlib, CC0-1.0) |
| scipy | 1.18.1 | BSD-3-Clause |
| scikit-rf | 2.3.0 | BSD-3-Clause |
| pyvista | 0.49.3 | MIT |
| pyvistaqt | 0.14.1 | MIT |
| pyqtgraph | 0.14.0 | MIT |
| PySide6 (PySide6-Essentials/Addons, shiboken6) | 6.12.1 | LGPL-3.0-only (also offered under GPL-2.0-only or GPL-3.0-only) |
| matplotlib | 3.11.2 | PSF-based matplotlib license (BSD-compatible) |

Notice lines:

- This project uses numpy, licensed under BSD-3-Clause. The numpy wheel also
  bundles components under 0BSD, MIT, Zlib and CC0-1.0; all are permissive.
  Copyright (c) 2005-2026, NumPy Developers. All rights reserved.
  License: <https://github.com/numpy/numpy/blob/main/LICENSE.txt>
- This project uses scipy, licensed under BSD-3-Clause.
  Copyright (c) 2001-2002 Enthought, Inc.; 2003, SciPy Developers. All rights
  reserved. License: <https://github.com/scipy/scipy/blob/main/LICENSE.txt>
- This project uses scikit-rf, licensed under BSD-3-Clause.
  Copyright (c) 2010, Alexander Arsenovic; 2020, scikit-rf Developers.
  License: <https://github.com/scikit-rf/scikit-rf/blob/master/LICENSE.txt>
- This project uses PyVista, licensed under MIT.
  Copyright (c) 2017-2026 The PyVista Developers.
  License: <https://github.com/pyvista/pyvista/blob/main/LICENSE>
- This project uses PyVistaQt, licensed under MIT.
  Copyright (c) 2017-2026 The PyVista Developers.
  License: <https://github.com/pyvista/pyvistaqt/blob/main/LICENSE>
- This project uses pyqtgraph, licensed under MIT.
  Copyright (c) 2012 University of North Carolina at Chapel Hill; Luke
  Campagnola. License: <https://github.com/pyqtgraph/pyqtgraph/blob/master/LICENSE.txt>
- This project uses Qt for Python (PySide6, PySide6-Essentials,
  PySide6-Addons, shiboken6), licensed under LGPL-3.0-only, used here under the
  LGPL v3 option. Qt is also available under GPL-2.0-only/GPL-3.0-only and under
  a commercial license from The Qt Company. Copyright (C) The Qt Company Ltd.
  and contributors. License texts:
  <https://www.gnu.org/licenses/lgpl-3.0.txt> and
  <https://www.gnu.org/licenses/gpl-3.0.txt>.
- This project uses matplotlib, licensed under the PSF-based matplotlib license
  (BSD-compatible). Copyright (c) 2012- Matplotlib Development Team. All Rights
  Reserved. License: <https://matplotlib.org/stable/project/license.html>

Notable transitive runtime dependencies (installed automatically, not imported
directly by openEMC): VTK (BSD-3-Clause), QtPy (MIT), pandas (BSD-3-Clause),
pillow (MIT-CMU/HPND), contourpy/cycler/kiwisolver/python-dateutil/idna/pooch
(BSD-3-Clause), fonttools/pyparsing/urllib3/charset-normalizer/rich/
markdown-it-py/mdurl/scooby/pyvista-validation/platformdirs (MIT), packaging
(Apache-2.0 OR BSD-2-Clause), tzdata/requests (Apache-2.0), typing_extensions
(PSF-2.0), Pygments (BSD-2-Clause), certifi (MPL-2.0, unmodified).
The full license text of each package is distributed with it in
`.dist-info/licenses/`.

## External tools (invoked as separate processes, NOT distributed)

openEMS, CSXCAD, ngspice and KiCad are **separate programs orchestrated via
subprocess and file IPC**. They are never imported in-process, linked, or
bundled with openEMC. They are installed by the user, remain under their own
licenses, and must never be bundled into an MIT-only distribution.

| Tool | License | How it is used |
|---|---|---|
| openEMS | GPL-3.0-or-later | separate venv/interpreter, generated script executed as a subprocess |
| CSXCAD | LGPL-3.0-or-later | Python bindings used only inside the openEMS venv |
| ngspice | BSD-3-Clause ("Modified BSD"); some upstream components are LGPL-2/GPL-2+/MPL-2.0 | system binary, `ngspice -b` subprocess |
| KiCad (`kicad-cli`) | GPL-3.0-or-later | external CLI used to author/export test boards |

This separation is what keeps openEMC's MIT license viable: the FSF treats
pipes, files, command-line arguments and coarse-grained data exchange as
communication between separate programs (see `docs/licensing.md` §2). If you
redistribute openEMC together with any of these tools, that distribution is an
*aggregate*: openEMC stays MIT, while each tool stays under its own license
(openEMS GPLv3+, ngspice BSD with GPLv2+ components, KiCad GPLv3+). Comply with
those licenses for the tools themselves. Do not present such a bundle as
MIT-only.

## Qt / LGPL note

openEMC uses only `QtCore`, `QtGui` and `QtWidgets` from PySide6, and does not
modify Qt. In a pure `pip install` scenario openEMC does not convey Qt, so the
LGPLv3 combined-work duties are not triggered. **If a bundled distribution ever
ships PySide6/Qt** (PyInstaller, AppImage, installer), the LGPL-3.0 obligations
apply: prominent notice, full LGPLv3 + GPLv3 texts and copyright notices,
relinkable shared libraries, library source or a written offer, and no
additional restrictions on modifying the Qt parts. See the checklist in
`docs/licensing.md` §6.2 and the Qt obligations summary at
<https://www.qt.io/licensing/open-source-lgpl-obligations>.

## Data and formats

ODB++ is a format owned by Siemens. ODB++ is a registered trademark of Siemens.
openEMC contains an independent parser written from the public ODB++ Design
Format Specification; it contains no code from Siemens or from any GPL ODB++
parser. Sample ODB++ archives used in testing are fetched on demand with
`scripts/fetch_sample_odbpp.sh` and are not redistributed with openEMC.

## Trademarks

ODB++ is a registered trademark of Siemens. Qt and PySide are trademarks of
The Qt Company. KiCad is a trademark of the KiCad project. All other trademarks
are the property of their respective owners. openEMC is an independent project
and is not affiliated with, endorsed by, or sponsored by Siemens, The Qt
Company, or the KiCad project.
