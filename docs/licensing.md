# openEMC — Licensing

> **Status:** adopted. **MIT** (Dec 2026) — implemented in `LICENSE`,
> `THIRD_PARTY_NOTICES.md`, and `pyproject.toml` (`license = "MIT"`); enforced by
> `tests/test_license_boundary.py`. This document remains the analysis and
> compliance reference behind that decision.
>
> **Verified:** 2026-12-13, against the packages installed in `venv/` (authoritative
> local copy of each dependency's license) and against the upstream project pages
> linked inline. Inline URLs are the sources; local paths are named where the
> evidence is a file in this checkout.
>
> **This is not legal advice.** It is an engineering/compliance analysis of a
> specific architecture. If openEMC ever ships binaries commercially, or if a
> company wants to embed it, have a lawyer review the LGPL/GPL boundary.

---

## 0. Bottom line

**Yes — MIT is achievable for openEMC as currently built, and it is the right
choice.** The architecture (separate-process invocation of openEMS/ngspice) is
what makes this true. The GPL obligations attach to *the GPL programs*, not to
openEMC, because openEMC never links, imports, or embeds them.

Three conditions must hold — they are architectural invariants, not paperwork:

1. **Never import openEMS (GPL-3.0-or-later) in-process.** It lives in its own
   venv and is executed as a subprocess. Keep it that way — and keep the CSXCAD
   bindings (LGPL-3.0-or-later) on that side of the boundary too.
2. **Never copy GPL code** into `openemc/` — including "just this one function"
   from openEMS, KiCad, or a GPL ODB++ parser.
3. **Ship the notices.** MIT itself needs only the copyright/license text; the
   permissive dependencies (BSD/MIT/PSF) need their notices *when we convey them*
   (i.e. in a bundled app, not in a normal `pip install`), and PySide6/Qt
   (LGPL-3.0) needs the LGPL checklist in §6 the moment we ship Qt with the app.

| Question | Answer |
|---|---|
| Can openEMC be MIT? | **Yes.** |
| Does openEMS's GPLv3 "infect" openEMC? | **No**, given the process boundary (FSF: exec/pipes + coarse-grained data = separate programs). |
| Is CSXCAD GPL? | **No — it is LGPL-3.0-or-later.** Only openEMS itself is GPL-3.0-or-later. |
| Is ngspice's license "BSD-3 + acknowledgment"? | **No acknowledgment clause.** Current upstream license is plain 3-clause BSD ("Modified BSD"). |
| Biggest real risk | Accidental in-process import of `openEMS`/`CSXCAD`, or bundling openEMS into an installer. |
| Recommended license | **MIT** (not dual, not BSD-3, not Apache-2.0) — with the patent caveat in §7. |

---

## 1. What is actually being distributed

The license analysis depends entirely on *how* each third-party component
reaches the user. openEMC has three distinct boundaries, and they have three
different answers.

### 1.1 Direct Python dependencies (pip, same interpreter)

Declared in `pyproject.toml`: `numpy`, `scipy`, `scikit-rf`, `pyvista`,
`pyvistaqt`, `pyqtgraph`, `PySide6`, `matplotlib`; dev extras `pytest`,
`pytest-cov`, `ruff`, `mypy`. These are imported in-process and are part of the
combined Python program. All of them are permissive or LGPL — see §3.

A normal `pip install openemc` **does not convey** these packages: pip resolves
them from PyPI on the user's machine. That matters: most notice obligations only
activate when *we* ship the dependency (§6).

### 1.2 Subprocess-only tools (separate process, separate interpreter)

| Tool | How openEMC uses it | Evidence in repo |
|---|---|---|
| **openEMS** (+ CSXCAD bindings) | own venv (`<openems_dir>/venv/bin/python`), generated script executed via `subprocess`, JSON spec in, `.npz`/`result.json`/stdout out | `openemc/em/runner.py` (`_SCRIPT_TEMPLATE`, `from CSXCAD import ContinuousStructure`, `from openEMS import openEMS`) |
| **ngspice** | system binary, `ngspice -b deck -o log`, netlist file + output files | `openemc/spice/runner.py:405` |
| **KiCad** (`kicad-cli`) | external CLI, used to author/export test boards (`kicad-cli pcb export odb`) | `tests/board/*`, `tests/odb/*` |

There is no FFI, no shared memory, no `ctypes`, no `import openEMS`/`import CSXCAD`
in the openEMC package, and no linking of openEMS/CSXCAD libraries. The
interchange is coarse-grained: a declarative JSON spec, generated script files,
`.npz` arrays, log lines. That is the classic "separate programs" case (§2.2).

Note the nuance in `openemc/em/runner.py`: the *generated script* does import
`CSXCAD` and `openEMS`, but only inside the openEMS venv at run time. It is
runtime output, not part of the openEMC distribution; see §2.3.

### 1.3 Reference-only / downloaded material (not distributed)

| Item | Status |
|---|---|
| ODB++ format spec (Siemens PDF) | read as a specification; not committed, not redistributed |
| ODB++ sample archives (`downloads/`, e.g. `designodb_rigidflex.tgz`) | fetched on demand by `scripts/fetch_sample_odbpp.sh`; `downloads/` is gitignored |
| GPL ODB++ parser (`sjgallagher2/ODBplusplus-Parser`) | read as a *format* reference only; no code copied (documented in `docs/INITIAL_PLAN.md`) |
| KiCad test board (`examples/testboard/*.kicad_pcb`) | authored in this project; no third-party board content |

These are the "no copied code" claims that the MIT decision relies on. They are
worth keeping true and worth documenting per-commit (see §7.2, rule 3).

---

## 2. Is MIT achievable? The GPL boundary

### 2.1 Exact licenses of openEMS and CSXCAD (verified, and one correction)

**openEMS is GPL-3.0-or-later**, not plain "GPLv3". Every source header says:

> "This program is free software: you can redistribute it and/or modify it under
> the terms of the GNU General Public License as published by the Free Software
> Foundation, **either version 3 of the License, or (at your option) any later
> version**."
> — <https://raw.githubusercontent.com/thliebig/openEMS/master/openems.cpp>

GitHub's license detection agrees: `GPL-3.0`
(<https://api.github.com/repos/thliebig/openEMS>). The PyPI placeholder for
`openEMS` declares `GPL-3.0-or-later`
(<https://pypi.org/pypi/openEMS/json>).

**CSXCAD is LGPL-3.0-or-later — not GPL.** This is a correction to a common
assumption (CSXCAD is often described loosely as "part of the GPL openEMS
stack"):

> "This program is free software: you can redistribute it and/or modify it under
> the terms of the GNU **Lesser** General Public License as published by the Free
> Software Foundation, either version 3 of the License, or (at your option) any
> later version."
> — <https://raw.githubusercontent.com/thliebig/CSXCAD/master/src/ContinuousStructure.cpp>

GitHub: `LGPL-3.0` (<https://api.github.com/repos/thliebig/CSXCAD>). The PyPI
wheel `CSXCAD 0.8.0a1` declares `LGPL-3.0-or-later`
(<https://pypi.org/pypi/CSXCAD/json>).

Why the distinction matters: importing **openEMS** in-process drags GPLv3 into
the combined work; importing **CSXCAD** in-process "only" triggers LGPLv3
obligations. Neither is fatal to an MIT *project*, but both change what a
*downstream distributor* may do. See §2.4.

### 2.2 The FSF's test: mechanism + semantics

The GPL FAQ is the canonical statement of where the line is:

> "If the modules are included in the same executable file, they are definitely
> combined in one program. If modules are designed to run linked together in a
> shared address space, that almost surely means combining them into one program.
> By contrast, **pipes, sockets and command-line arguments are communication
> mechanisms normally used between two separate programs.** So when they are used
> for communication, the modules normally are separate programs. But if the
> semantics of the communication are intimate enough, exchanging complex internal
> data structures, that too could be a basis to consider the two parts as
> combined into a larger program."
> — <https://www.gnu.org/licenses/gpl-faq.html#MereAggregation>

And on shipping GPL software next to other software:

> "in many cases you can distribute the GPL-covered software alongside your
> proprietary system. To do this validly, you must make sure that the free and
> nonfree programs communicate **at arms length**, that they are not combined in
> a way that would make them effectively a single program."
> — <https://www.gnu.org/licenses/gpl-faq.html#GPLInProprietarySystem>

GPLv3 itself permits this: §5's final paragraph defines an "aggregate" as a
compilation of a covered work with "other separate and independent works, which
are not by their nature extensions of the covered work", and says that including
the GPL work in the aggregate "does not cause this License to apply to the other
parts of the aggregate"
(<https://www.gnu.org/licenses/gpl-3.0.txt>).

Applying the two-part test to openEMC:

| Criterion | openEMC ↔ openEMS | Verdict |
|---|---|---|
| Mechanism | separate executable, separate Python interpreter, separate venv, `subprocess` + files/stdout | separate programs |
| Semantics | declarative JSON spec and numeric arrays; no live object graph, no callbacks into openEMS, no shared memory | coarse-grained, not "intimate" |
| Direction of knowledge | openEMC knows openEMS's *API and file formats* (ideas/interfaces), not its source | no copied expression |
| Linking | none | no combined work |

Knowledge of an API is not the same as copying code; the FSF is explicit that
using a GPL tool does not restrict the license of what you write:

> "Yes, because the copyright on the editors and tools does not cover the code
> you write. Using them does not place any restrictions, legally, on the license
> you use for your code."
> — <https://www.gnu.org/licenses/gpl-faq.html#CanIUseGPLToolsForNF>

Likewise, program **output** is not automatically GPL: output inherits the
copyright status of the *input*, not the tool
(<https://www.gnu.org/licenses/gpl-faq.html#GPLOutput>). openEMS results (`.npz`
fields, logs) are generated from the user's own board data, not copied from
openEMS's source.

### 2.3 The generated script: an honest edge case

`openemc/em/runner.py` emits a Python script that does
`from CSXCAD import ContinuousStructure` / `from openEMS import openEMS` and runs
inside the openEMS venv. Inside that process, **the script is combined with
GPLv3+ openEMS** — in-process import is exactly the case the FSF calls a combined
work. Three reasons this is still fine:

1. **It is generated at run time, on the user's machine.** The GPL triggers on
   *conveying* copies, not on private use. `pip install openemc` conveys no
   openEMS code and no generated script.
2. **If it is ever conveyed, MIT is GPLv3-compatible.** MIT/Expat is on the FSF's
   list of GPL-compatible licenses ("a lax, permissive non-copyleft free software
   license, compatible with the GNU GPL",
   <https://www.gnu.org/licenses/license-list.html#Expat>). Our MIT script can be
   part of a work distributed under GPLv3, with our copyright notices intact.
3. **The script is a thin adapter**, generated from data, not a copy of openEMS
   code; the expressive content is ours.

Rule of thumb: a generated script that a user runs locally is fine; a **committed
example** script that imports openEMS is also fine as MIT source (MIT→GPLv3 is
allowed), but do not present a bundle of "openEMC + openEMS + script" as MIT-only
— that bundle is a GPLv3 distribution.

### 2.4 The hard boundary: in-process use

This is the line that must not be crossed if MIT is to mean anything downstream.

**Importing `openEMS` (GPL-3.0-or-later) into the openEMC interpreter** makes the
whole distributed program a combined work based on openEMS. The FSF is explicit
that static *and* dynamic linking create a combined work
(<https://www.gnu.org/licenses/gpl-faq.html#GPLStaticVsDynamic>). Consequences:

- The combined distribution must be conveyed as a whole under GPLv3 (GPLv3 §5(c):
  "You must license the entire work, as a whole, under this License"). Our files
  can stay MIT-licensed — MIT is compatible — but the shipped app as a whole is
  governed by GPLv3, and proprietary downstream use is over.
- Distributing the same code under MIT-only terms while it imports openEMS would
  be a GPL violation. That is the scenario to avoid.

**Importing `CSXCAD` (LGPL-3.0-or-later) only** is softer but still not free.
LGPLv3 §4 lets you convey a "Combined Work" "under terms of your choice" (e.g.
MIT) if you meet the conditions: prominent notice that the library is used, a
copy of the GPL and LGPL texts, the library's copyright notice, and a
"shared library mechanism" or relinkable application code — plus no restriction
on modification/reverse engineering
(<https://www.gnu.org/licenses/lgpl-3.0.html>). In Python, "dynamic linking" is
an import into the same address space; it is defensible, but satisfying §4 from a
pure-Python package is awkward, and openEMS itself is built against a *system*
CSXCAD (see the warning in
<https://raw.githubusercontent.com/thliebig/openEMS/master/python/openEMS/__init__.py>).

**Extra trap:** there is now a self-contained `CSXCAD` wheel on PyPI
(LGPL-3.0-or-later, <https://pypi.org/pypi/CSXCAD/json>) and an `openEMS`
placeholder package (GPL-3.0-or-later). Adding either to `dependencies` would
collapse the boundary silently. They must stay out.

### 2.5 Practical precedent

- The FSF's own analogy is "the compiler and the kernel, or an editor and a
  shell" — tools invoked at arm's length are separate programs
  (<https://www.gnu.org/licenses/gpl-faq.html#GPLInProprietarySystem>).
- Every proprietary IDE that shells out to `gcc`, and every Python tool that runs
  `git`, `ffmpeg`, or `latex` as a subprocess, relies on this reading.
- The one cautionary data point is *Artifex Software v. Hancom* (N.D. Cal. 2016,
  about GPL Ghostscript used from a proprietary office suite). It **settled
  confidentially in December 2017**, so there is no judicial ruling on where the
  process boundary sits; treat it as a reminder that "subprocess = automatically
  safe" is received wisdom, not litigated precedent
  (<https://artifex.com/blog/artifex-and-hancom-reach-settlement-over-ghostscript-open-source-dispute>).
  Two things distinguish openEMC: the GPL program is a general-purpose solver
  invoked through files, and openEMC is itself open source, so there is no
  secrecy motive and no proprietary-license exposure.

### 2.6 Verdict on Question 1

MIT is achievable. The subprocess model is not a loophole; it is the intended,
documented use of GPL tools, and the FSF's mechanism/semantics test points to
"separate programs". The only way to lose MIT is to (a) import GPL code
in-process, (b) copy GPL code into the tree, or (c) distribute a bundle
containing openEMS under MIT-only terms. All three are controllable by policy and
CI (§7.2).

---

## 3. Dependency inventory (verified from the local venv)

The table below is read from `venv/lib/python3.14/site-packages/*.dist-info/METADATA`
(`License-Expression`, falling back to `License`/classifiers) and the packaged
`LICENSE*` files. Versions are the ones actually installed on 2026-12-13; use
`pip-licenses` to refresh (§6.4).

### 3.1 Direct runtime dependencies (`pyproject.toml`)

| Package | Version | License (SPDX) | MIT-compatible? | Notes / obligations |
|---|---|---|---|---|
| numpy | 2.5.5 | `BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0` | Yes | wheel metadata lists bundled components; all permissive. Keep copyright + license text if bundled. |
| scipy | 1.18.1 | BSD-3-Clause | Yes | `LICENSE.txt` is 3-clause BSD (Enthought + SciPy Developers). |
| scikit-rf | 2.3.0 | BSD-3-Clause | Yes | `LICENSE.txt`, Alexander Arsenovic + scikit-rf Developers; PyPI classifier "BSD License". |
| pyvista | 0.49.3 | MIT | Yes | <https://raw.githubusercontent.com/pyvista/pyvista/main/LICENSE> |
| pyvistaqt | 0.14.1 | MIT | Yes | same MIT text (PyVista Developers). |
| pyqtgraph | 0.14.0 | MIT | Yes | UNC Chapel Hill copyright. |
| PySide6 (metapackage) | 6.12.1 | `LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only` | Yes, **with LGPL duties** | see §3.2 and §6. |
| PySide6-Essentials / Addons | 6.12.1 | same triple | Yes, with LGPL duties | only `QtCore`, `QtGui`, `QtWidgets` are imported by openEMC. |
| shiboken6 | 6.12.1 | same triple | Yes, with LGPL duties | runtime binding library; include in notices. |
| matplotlib | 3.11.2 | PSF-based matplotlib license | Yes | matplotlib states "only uses BSD compatible code, and its license is based on the PSF license" (<https://matplotlib.org/stable/project/license.html>). If you *modify* matplotlib, add a brief summary of changes. |
| vtk (via pyvista) | 9.7.2 | BSD-3-Clause | Yes | metadata `License: BSD`; Kitware BSD-3. |
| QtPy (via pyvistaqt) | 2.4.3 | MIT | Yes | thin Qt shim; resolves to PySide6 here. |

### 3.2 PySide6 / Qt: LGPL-3.0, and why it is the right Qt binding

- PySide6 6.12.1's own metadata says
  `License-Expression: LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only`
  (read from `pyside6-6.12.1.dist-info/METADATA`; same on
  <https://pypi.org/pypi/PySide6/json>). Note **`-only`**: it is LGPL *v3*, not
  "v3 or later", so rely on v3 terms exactly.
- Qt's own licensing page confirms LGPLv3 is the open-source option, and that a
  minority of modules are GPLv3-only (as of Qt 6.12 the overview lists: Qt Canvas
  Painter, Qt CoAP, Qt Graphs, Qt GRPC, Qt HTTP Server, Qt Lottie Animation,
  Qt MQTT, Qt Network Authorization, Qt Qml Compiler, Qt Quick 3D, Qt Quick 3D
  Physics, Qt Quick Timeline, Qt Virtual Keyboard, Qt Wayland Compositor)
  (<https://doc.qt.io/qt-6/licensing.html>). The overview is not exhaustive:
  **Qt Charts, for example, is GPLv3-only on its own module page**
  ("available under the GNU General Public License, version 3",
  <https://doc.qt.io/qt-6/qtcharts-index.html>). Check the module page before
  importing anything outside `QtCore`/`QtGui`/`QtWidgets`. openEMC imports only
  those three — none of them GPL-only. **Do not import a GPL-only Qt module**;
  that would force GPLv3 on the app or require a commercial Qt license.
- **PyQt6 is not an option for an MIT project.** Riverbank's FAQ: "If your license
  is incompatible with the GPL then you need a commercial PyQt license"
  (<https://www.riverbankcomputing.com/commercial/license-faq>). PyQt is
  GPLv3/commercial; PySide6's LGPLv3 is strictly more permissive for us. Staying
  on PySide6 is correct.
- The wheels ship Qt as **separate shared libraries** (`PySide6/Qt/lib/libQt6Core.so.6`,
  …), i.e. dynamically linked and replaceable. That is what makes LGPLv3
  compliance tractable (§6.2).
- Optional cleanup (not required): depend on `PySide6-Essentials` instead of the
  `PySide6` umbrella, which drags in `PySide6-Addons`, `PySide6-WebEngine`, and
  `PySide6-Pdf`. Fewer binaries, smaller audit surface.

### 3.3 Notable transitive runtime dependencies

| Package | Version | License | Note |
|---|---|---|---|
| pandas | 3.1.2 | BSD-3-Clause | required by scikit-rf (`Requires-Dist: pandas>=1.1`) |
| pillow | 13.0.0 | MIT-CMU (HPND) | matplotlib image I/O |
| contourpy | 1.4.0 | BSD-3-Clause | matplotlib |
| cycler | 0.12.1 | BSD-3-Clause | matplotlib |
| fonttools | 4.69.1 | MIT | matplotlib |
| kiwisolver | 1.5.1 | BSD-3-Clause | matplotlib |
| packaging | 26.4 | `Apache-2.0 OR BSD-2-Clause` | pick either when complying |
| pyparsing | 3.3.3 | MIT | matplotlib |
| python-dateutil | 4.0.0 | BSD-3-Clause | pandas |
| pooch | 1.9.0 | BSD-3-Clause | pyvista sample-data downloader |
| scooby | 0.12.1 | MIT | pyvista reporting |
| pyvista-validation | 0.2.2 | MIT | pyvista |
| tzdata | 2026.6 | Apache-2.0 | pandas |
| typing_extensions | 4.16.0 | PSF-2.0 | permissive |
| certifi | 2026.11.20 | **MPL-2.0** | CA bundle; file-level copyleft only. We neither modify nor vendor it → no effect on MIT. If bundled, ship its license text and leave the file intact. |
| requests | 2.34.2 | Apache-2.0 | pooch |
| urllib3 | 2.8.0 | MIT | requests |
| charset-normalizer | 3.5.3 | MIT | requests |
| idna | 3.22 | BSD-3-Clause | requests |
| Pygments | 2.21.0 | BSD-2-Clause | rich |
| rich / markdown-it-py / mdurl | 15.0.0 / 4.3.0 / 0.1.2 | MIT | console output |
| platformdirs | 4.14.10 | MIT | tooling |

MPL-2.0 and Apache-2.0 are both fine for an MIT project: they are
GPLv3-compatible and only impose obligations on *their own files*, none of which
we modify. Apache-2.0's patent grant is a benefit we inherit, not a burden.

### 3.4 Dev-only dependencies (not distributed)

`pytest` 9.2.0 (MIT), `pytest-cov` 7.1.0 (MIT), `coverage` 7.18.0 (Apache-2.0),
`ruff` 0.17.7 (MIT), `mypy` 2.4.1 (MIT), plus support packages (`pluggy` MIT,
`iniconfig` MIT, `attrs` MIT, `pathspec` MPL-2.0, `mypy_extensions` MIT,
`ast_serialize` MIT, `librt` MIT, `colorama` BSD-3, `docstring_parser` MIT,
`cyclopts` Apache-2.0). None of these ship with openEMC, so they need no notices.
They do need to stay license-scan-clean, because a dev tool that becomes a runtime
import is how GPL code usually sneaks in.

### 3.5 External system tools (never conveyed)

| Tool | License | Evidence |
|---|---|---|
| openEMS | **GPL-3.0-or-later** | source headers + GitHub API (see §2.1) |
| CSXCAD | **LGPL-3.0-or-later** | source headers + GitHub API + PyPI |
| ngspice | **Modified BSD (3-clause)** with mixed sub-components | §4 |
| KiCad | **GPL-3.0-or-later** | Debian `copyright`: "License: GPL-3+" (`/usr/share/doc/kicad/copyright`) |

---

## 4. ngspice license specifics

**Short answer: ngspice is 3-clause BSD ("Modified BSD"), and the current upstream
license has no acknowledgment clause.** If you have seen ngspice described as
"BSD with an acknowledgment clause", that does not match the current upstream
text: the `COPYING` file contains the plain three-clause form (no advertising or
acknowledgment requirement).

Verified against upstream `COPYING`
(<https://raw.githubusercontent.com/ngspice/ngspice/master/COPYING>):

> "The ngspice license is the `Modified BSD' license. This is adopted for all of
> its source code, test and example files except for the files listed below."

The text that follows is the standard 3 clauses: retain the copyright notice and
disclaimer in source redistributions; reproduce them in binary redistributions;
do not use the names of the copyright holder/contributors to endorse or promote
products without permission. Followed by the standard "AS IS" disclaimer. A
search of the current file finds **no** "acknowledgment", "advertising", or
"endorse"-beyond-clause-3 text. Debian's copyright file agrees: `License:
BSD-3-clause` (`/usr/share/doc/ngspice/copyright`).

Two caveats, both only relevant if you ever **bundle the ngspice binary** (we do
not — it is a system dependency invoked via `ngspice -b`):

1. The ngspice source tree contains files under other licenses, listed in
   `COPYING`: `src/frontend/numparam` (LGPLv2+), `src/maths/KLU` (LGPLv2),
   `src/osdi` (MPLv2.0), `src/xspice/icm/table` (GPLv2+), plus public-domain
   parts. If XSPICE (and therefore `xspice/icm/table`) is compiled into a
   distributed ngspice binary, the combined binary must be treated as GPLv2+;
   do not put such a binary inside an MIT-only installer. (The Debian build we
   test against is BSD-3-clause-labelled at the package level, but upstream is the
   safer guide.)
2. The ngspice manual is CC-BY-SA-4.0; don't paste manual text into the repo.

Because openEMC only executes `ngspice -b`, **none of this constrains openEMC's
license**. If you ever bundle ngspice, ship its copyright notice + BSD text, the
LGPL/MPL texts for the sub-components, and mark the bundle accordingly.

---

## 5. KiCad, ODB++, sample data, trademarks

- **KiCad** is GPL-3.0-or-later and is used only as an external CLI to author and
  export test boards. Its *output* (ODB++/Gerber/excellon) is generated from our
  input data and is not covered by KiCad's GPL: "the copyright status of the
  output inherits that of the input it was generated from"
  (<https://www.gnu.org/licenses/gpl-faq.html#GPLOutput>). No KiCad code is
  linked or imported.
- **ODB++** is a format owned by Siemens. The format itself is publicly specified
  (ODB++ Design Format Specification, v8.1 update 4, downloadable from
  <https://odbplusplus.com/>), and implementing a file format from a specification
  is not copying the specification's expression. Rules:
  - read the public spec; **do not commit the PDF** or paste large quoted
    passages into the repo;
  - **do not redistribute** Siemens sample archives — `downloads/` is gitignored
    and `scripts/fetch_sample_odbpp.sh` fetches them on demand; keep it that way
    and document the step in `docs/setup.md`;
  - do not copy code from GPL ODB++ parsers (see §7.2, rule 3).
- **Trademark:** "ODB++" is a registered trademark of Siemens. If openEMC is ever
  distributed publicly, add the disclaimer in §10 to the README (and to
  `THIRD_PARTY_NOTICES.md`). This is about names, not code: describing
  compatibility ("reads ODB++ archives") is fine; using the name as if it were
  ours is not.
- **KiCad test board** (`examples/testboard/testboard.kicad_pcb`): authored here;
  no third-party license attaches. If a board is ever imported from an external
  project, record its source and license in `examples/README` or a per-file
  `PROVENANCE` note.

---

## 6. LGPL-3.0 compliance checklist (as currently built)

### 6.1 What applies today (source/PyPI distribution)

openEMC's sdist/wheel contains only our code. `pip install openemc` resolves
PySide6/Qt from PyPI on the user's machine, so **we are not conveying Qt** and
LGPLv3 §4's combined-work duties are not triggered. What is still worth doing:

- [ ] Keep `PySide6` as an ordinary dependency; do not vendor or patch Qt.
- [ ] Keep `THIRD_PARTY_NOTICES.md` in the repo (§9) and link it from README.
      Not legally required for a pure-Python sdist, but it is what downstream
      packagers (Debian, conda-forge, Homebrew) will look for.
- [ ] Keep the Qt import surface to `QtCore`/`QtGui`/`QtWidgets` (already true).
      A CI grep for `PySide6.QtGraphs|QtQuick3D|QtHttpServer|QtCharts` is cheap
      insurance against importing a GPL-only Qt module by accident.
- [ ] Keep the MIT license text in `LICENSE` and the SPDX field in
      `pyproject.toml` in sync (see §7.3).

### 6.2 If you ever ship a frozen/bundled app (PyInstaller, AppImage, installer)

This is when LGPLv3 §4 actually bites. Checklist:

- [ ] **Notice:** state prominently that the app uses Qt/PySide6 and that Qt is
      covered by LGPLv3 (§4(a)).
- [ ] **License texts:** bundle the full LGPLv3 *and* GPLv3 texts plus Qt's and
      PySide6's copyright notices (§4(b)–(c)). Qt's own summary of the obligations:
      <https://www.qt.io/licensing/open-source-lgpl-obligations>.
- [ ] **Relinkability:** keep Qt as separate shared libraries (do not static-link,
      do not strip, do not fuse into one binary). That satisfies the "suitable
      shared library mechanism" option (§4(d)(1)) without shipping object files.
      If you ever static-link, you must instead ship the application in relinkable
      object form plus the library's source (§4(d)(0)).
- [ ] **Source of the library:** if you convey the Qt libraries, also convey their
      source, or a written offer valid for three years, or a pointer to the
      corresponding Qt/PySide6 source release (§4(d) + GPLv3 §6). Unmodified Qt
      from the official wheel is the easy case — record the exact versions.
- [ ] **No additional restrictions:** your EULA/README must not forbid modifying
      or reverse-engineering the Qt parts for debugging relinked versions (§4
      opening sentence, §4(e)).
- [ ] **Changes:** if you patch PySide6/Qt, carry prominent change notices and
      publish the modified library source. ("State changes" — currently none.)
- [ ] **Anti-tivoization:** only relevant for locked-down devices; a desktop app
      needs no Installation Information beyond what §4(e) requires.
- [ ] **Permissive notices:** include the MIT/BSD/PSF/MPL/Apache notices for every
      bundled Python library and for CPython itself (PSF-2.0). Generate from
      `*.dist-info` rather than typing them.
- [ ] **Do not bundle openEMS, ngspice, or KiCad** in an MIT-only installer. If a
      bundle must contain openEMS, the bundle is a GPLv3 distribution (openEMS is
      GPLv3+; a bundled ngspice binary with XSPICE compiled in is GPLv2+ because of
      `xspice/icm/table`). The clean pattern is an *aggregate*: separate downloads,
      separate installers, clear "openEMC is MIT; openEMS is GPLv3+" labelling.

### 6.3 What LGPLv3 does *not* require

- It does not require openEMC's own source to be LGPL or GPL. §4 explicitly allows
  the Combined Work to be "under terms of your choice" (here MIT) as long as the
  library conditions are met.
- It does not require shipping Qt source in a pure `pip install` scenario.
- It does not forbid commercial use or sale.

### 6.4 Tooling

- `pip-licenses --format=markdown --with-urls` → regenerate the notices table.
- `cyclonedx-py environment` or `syft` → SBOM for a release artifact.
- A CI allowlist (`MIT, BSD-2-Clause, BSD-3-Clause, Apache-2.0, PSF-2.0,
  LGPL-3.0-only, MPL-2.0, MIT-CMU, Zlib, CC0-1.0, 0BSD, Apache-2.0 OR BSD-2-Clause`)
  that fails on `GPL-`, `AGPL-`, `SSPL-`, or unknown licenses in *runtime* deps.

---

## 7. Recommendation

### 7.1 Decision: MIT

**Adopt MIT for openEMC.** It is legally safe with the current architecture, it
matches the scientific-Python ecosystem openEMC lives in (numpy/scipy are BSD,
pyvista/pyqtgraph are MIT), it is GPLv3-compatible in the one direction that
matters, and it is the maintainer's stated preference so contributions and
downstream reuse stay frictionless.

Why not the alternatives:

| Option | Pros | Cons for openEMC |
|---|---|---|
| **MIT** (recommended) | shortest, best understood, maximum reuse, GPLv3-compatible, matches ecosystem | no express patent grant; no trademark clause (add a disclaimer separately) |
| BSD-3-Clause | adds a non-endorsement clause; still permissive | marginally more text for no practical gain here; MIT's lack of an endorsement clause is covered by the trademark disclaimer in §10 |
| Apache-2.0 | express patent grant + patent retaliation; corporate-friendly | NOTICE-file bookkeeping, longer text, GPLv2-incompatible (irrelevant today, openEMS is GPLv3+), and some users treat it as heavier than MIT |
| MIT OR Apache-2.0 (dual) | patent grant available to those who want it, MIT for everyone else | contribution/reuse bookkeeping doubles; only worth it if a corporate contributor asks |
| GPLv3 | would allow direct in-process reuse of openEMS code | defeats the entire purpose of a permissive orchestrator |

**On patents:** MIT grants copyright permissions but is silent on patents. For
openEMC — an orchestrator, not a novel algorithm — the practical patent exposure
is low. If that changes (e.g. a company wants to adopt it and asks for patent
comfort), the cheapest upgrade is to add `Apache-2.0` as an *alternative* for
future releases (`MIT OR Apache-2.0`); existing MIT releases stay MIT forever.
Apache-2.0 §3 grants a perpetual, royalty-free patent license and terminates it
for anyone who sues over the work
(<https://www.apache.org/licenses/LICENSE-2.0.txt>). Note that adding a license
option later does not revoke anyone's MIT rights — that is a feature, not a bug.

### 7.2 Keep-MIT rules (put these in CONTRIBUTING.md)

1. **No in-process GPL.** `openemc/` must never `import openEMS` or `import CSXCAD`
   (or `ctypes`-load their libraries). They are executed as subprocesses in their
   own venv. Enforce with a test/lint: grep the package for
   `^\s*(from|import)\s+(openEMS|CSXCAD)` and for `ctypes.*(openEMS|CSXCAD)`.
   The one allowed occurrence is inside the generated-script string in
   `openemc/em/runner.py`, which runs in the *other* interpreter.
2. **Keep the IPC coarse.** JSON/XML/npz files, CLI arguments, stdout/log lines.
   No shared memory, no live object passing, no embedding an interpreter that
   imports GPL modules. If a future feature needs "intimate" data exchange,
   reconsider the license, not the plumbing.
3. **No copied GPL code.** Not from openEMS/CSXCAD, not from KiCad, not from the
   GPL ODB++ parser. Clean-room from the public spec. Record provenance in the
   commit message or a `PROVENANCE` note when a format/spec was consulted.
4. **If a GPL snippet ever becomes necessary:** isolate it behind a separate
   process/optional plugin, or relicense the project GPLv3, or rewrite it. Do not
   paste it into `openemc/` and hope.
5. **Do not bundle GPL binaries** (openEMS, ngspice, KiCad) into an MIT-only
   installer. Ship them as separate downloads/aggregate and label them.
6. **Watch Qt modules.** Only LGPLv3 Qt modules (`QtCore`, `QtGui`, `QtWidgets`,
   `QtSvg`, `QtOpenGLWidgets`, …). A GPL-only module (list in §3.2) means GPLv3
   for the app or a commercial Qt license.
7. **Refresh notices** when a dependency is added/upgraded (§6.4).

### 7.3 How to adopt it (do this when the decision is final)

- Add `LICENSE` with the text in §8.
- In `pyproject.toml`, replace the "license intentionally undecided" note with
  PEP 639 metadata:

  ```toml
  license = "MIT"
  license-files = ["LICENSE"]
  ```

  (PEP 639 / setuptools ≥ 77; the build backend is already `setuptools>=77`.)
  Optionally add `"License :: OSI Approved :: MIT License"` to `classifiers` for
  older indexers — PEP 639 deprecates the classifier in favour of the field.
- Add `THIRD_PARTY_NOTICES.md` from §9 and link it from `README.md`.
- Add a short "License" section to `README.md` and the trademark line from §10.
- Add a DCO line to `CONTRIBUTING.md`: contributions are accepted under
  `Signed-off-by` (`git commit -s`), inbound = outbound MIT. This keeps the
  provenance story clean without a CLA.
- Optional: SPDX headers in new files (`# SPDX-License-Identifier: MIT`).
- Adopting the license is a separate, deliberate commit; this document only
  recommends the change.

---

## 8. Ready-to-paste MIT license text

Replace `<year>` with the year of first publication (2026 if the repo goes public
this year) and keep the copyright line as-is unless Somesh wants a different
form. This is the standard OSI/SPDX "MIT" text
(<https://opensource.org/license/mit>), also called the "Expat" license by the FSF
(<https://www.gnu.org/licenses/license-list.html#Expat>).

```text
MIT License

Copyright (c) <year> Somesh Chakrabortty and openEMC contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

SPDX identifier: `MIT`.

---

## 9. `THIRD_PARTY_NOTICES.md` skeleton

Draft content below. It is deliberately explicit about the *aggregate* model so
that a reader cannot mistake openEMS/ngspice/KiCad for bundled code. Refresh
versions with `pip-licenses` before each release. Keep the section headings; add
rows as dependencies change.

```markdown
# Third-party notices

openEMC itself is licensed under the MIT License (see `LICENSE`).
It depends on the third-party software listed below. This file records their
licenses and notices. It does not change the license of openEMC or of any
third-party component.

Nothing in this file is legal advice; see each project's own LICENSE for the
authoritative terms.

## Bundled / required Python dependencies

openEMC imports the following packages. When openEMC is installed with pip they
are installed separately from PyPI; when openEMC is redistributed as a bundled
application, their notices below must be included with it.

### numpy (BSD-3-Clause; bundled components under 0BSD, MIT, Zlib, CC0-1.0)
Copyright (c) 2005-2026, NumPy Developers. All rights reserved.
License: https://github.com/numpy/numpy/blob/main/LICENSE.txt

### scipy (BSD-3-Clause)
Copyright (c) 2001-2002 Enthought, Inc.; 2003, SciPy Developers. All rights reserved.
License: https://github.com/scipy/scipy/blob/main/LICENSE.txt

### scikit-rf (BSD-3-Clause)
Copyright (c) 2010, Alexander Arsenovic; 2020, scikit-rf Developers.
License: https://github.com/scikit-rf/scikit-rf/blob/master/LICENSE.txt

### PyVista (MIT) and PyVistaQt (MIT)
Copyright (c) 2017-2026 The PyVista Developers.
License: https://github.com/pyvista/pyvista/blob/main/LICENSE

### VTK (BSD-3-Clause)
Copyright (c) Kitware, Inc. and contributors.
License: https://raw.githubusercontent.com/Kitware/VTK/master/Copyright.txt

### QtPy (MIT)
License: https://github.com/spyder-ide/qtpy/blob/master/LICENSE.txt

### pyqtgraph (MIT)
Copyright (c) 2012 University of North Carolina at Chapel Hill; Luke Campagnola.
License: https://github.com/pyqtgraph/pyqtgraph/blob/master/LICENSE.txt

### matplotlib (PSF-based, BSD-compatible)
Copyright (c) 2012- Matplotlib Development Team. All Rights Reserved.
License: https://matplotlib.org/stable/project/license.html

### Qt for Python (PySide6, PySide6-Essentials, PySide6-Addons, shiboken6) — LGPL-3.0-only
Copyright (C) The Qt Company Ltd. and contributors.
openEMC uses Qt/PySide6 under the LGPL v3 option. Qt is also available under the
GPL v2/v3 and under a commercial license from The Qt Company.

Qt/PySide6 is dynamically linked as separate shared libraries. You may replace
those libraries with modified, interface-compatible versions and re-run openEMC
with them. openEMC does not modify Qt or PySide6.

License texts: GNU LGPL v3 (https://www.gnu.org/licenses/lgpl-3.0.txt) and
GNU GPL v3 (https://www.gnu.org/licenses/gpl-3.0.txt).
Qt source: https://code.qt.io/cgit/pyside/pyside-setup.git/ and
https://download.qt.io/official_releases/qt/ .
Qt licensing overview: https://doc.qt.io/qt-6/licensing.html
Qt LGPL obligations: https://www.qt.io/licensing/open-source-lgpl-obligations

## Other Python dependencies (transitive)

| Package | License |
|---|---|
| pandas | BSD-3-Clause |
| pillow | MIT-CMU (HPND) |
| contourpy | BSD-3-Clause |
| cycler | BSD-3-Clause |
| fonttools | MIT |
| kiwisolver | BSD-3-Clause |
| packaging | Apache-2.0 OR BSD-2-Clause |
| pyparsing | MIT |
| python-dateutil | BSD-3-Clause |
| pooch | BSD-3-Clause |
| scooby | MIT |
| pyvista-validation | MIT |
| tzdata | Apache-2.0 |
| typing_extensions | PSF-2.0 |
| certifi | MPL-2.0 |
| requests | Apache-2.0 |
| urllib3 | MIT |
| charset-normalizer | MIT |
| idna | BSD-3-Clause |
| Pygments | BSD-2-Clause |
| rich | MIT |
| markdown-it-py | MIT |
| mdurl | MIT |
| platformdirs | MIT |

The full text of each license is distributed with the corresponding package in
your Python environment (`.dist-info/licenses/`). If openEMC is redistributed as
a bundled application, those texts are included in the bundle's `licenses/`
directory.

## External tools (NOT bundled, NOT part of openEMC)

These are separate programs that openEMC invokes as subprocesses. They are not
included in openEMC and are installed by the user. Their licenses do not apply
to openEMC's source code.

| Tool | License | How it is used |
|---|---|---|
| openEMS | GPL-3.0-or-later | separate venv/interpreter, executed as a subprocess |
| CSXCAD | LGPL-3.0-or-later | Python bindings used inside the openEMS venv only |
| ngspice | Modified BSD (3-clause); some bundled components LGPL-2/GPL-2+/MPL-2.0 | system binary, `ngspice -b` subprocess |
| KiCad (`kicad-cli`) | GPL-3.0-or-later | external CLI, test-board export only |

If you redistribute openEMC together with any of these tools, that distribution
is an aggregate: openEMC remains MIT, while each tool remains under its own
license (openEMS GPLv3+, ngspice BSD with GPLv2+ components, KiCad GPLv3+).
Comply with those licenses for the tools themselves.

## Data and formats

ODB++ is a format owned by Siemens. ODB++ is a registered trademark of Siemens.
openEMC contains an independent parser written from the public ODB++ Design
Format Specification; it contains no code from Siemens or from any GPL ODB++
parser. Sample ODB++ archives used in testing are fetched on demand with
`scripts/fetch_sample_odbpp.sh` and are not redistributed with openEMC.

## Trademarks

ODB++ is a registered trademark of Siemens. Qt and PySide are trademarks of
The Qt Company. KiCad is a trademark of the KiCad project. All other trademarks
are the property of their respective owners. openEMC is not affiliated with,
endorsed by, or sponsored by Siemens, The Qt Company, or the KiCad project.
```

---

## 10. Trademark / format disclaimer (for README)

Add a line like this once the project is public:

> ODB++ is a registered trademark of Siemens. Qt and PySide are trademarks of
> The Qt Company. KiCad is a trademark of the KiCad project. openEMC is an
> independent project and is not affiliated with, endorsed by, or sponsored by
> Siemens, The Qt Company, or the KiCad project. openEMS and ngspice are separate
> programs invoked by openEMC; they are not part of openEMC and remain under
> their own licenses.

Why it matters: MIT grants no trademark rights, and the ODB++ spec carries a
trademark notice ("The trademarks, logos, and service marks used herein are the
property of Siemens or other parties",
<https://odbplusplus.com/wp-content/uploads/sites/2/2021/02/odb_spec_user.pdf>).
Naming compatibility is fine; implying endorsement is not.

---

## 11. Evidence log

| Claim | Source |
|---|---|
| FSF: pipes/sockets/argv are separate-program mechanisms; aggregate allowed | <https://www.gnu.org/licenses/gpl-faq.html#MereAggregation>, <https://www.gnu.org/licenses/gpl-3.0.txt> §5 |
| FSF: arm's-length coexistence with GPL software is allowed | <https://www.gnu.org/licenses/gpl-faq.html#GPLInProprietarySystem> |
| FSF: using GPL tools (gcc/emacs) does not restrict your code's license | <https://www.gnu.org/licenses/gpl-faq.html#CanIUseGPLToolsForNF> |
| FSF: dynamic *and* static linking create a combined work (GPL) | <https://www.gnu.org/licenses/gpl-faq.html#GPLStaticVsDynamic> |
| FSF: program output inherits the input's copyright, not the tool's | <https://www.gnu.org/licenses/gpl-faq.html#GPLOutput> |
| MIT/Expat is GPL-compatible | <https://www.gnu.org/licenses/license-list.html#Expat> |
| openEMS is GPL-3.0-or-later | <https://raw.githubusercontent.com/thliebig/openEMS/master/openems.cpp>; <https://api.github.com/repos/thliebig/openEMS>; <https://pypi.org/pypi/openEMS/json> |
| CSXCAD is LGPL-3.0-or-later | <https://raw.githubusercontent.com/thliebig/CSXCAD/master/src/ContinuousStructure.cpp>; <https://api.github.com/repos/thliebig/CSXCAD>; <https://pypi.org/pypi/CSXCAD/json> |
| openEMC invokes openEMS via subprocess in its own venv | `openemc/em/runner.py`, `_SCRIPT_TEMPLATE` + `subprocess` |
| openEMC invokes ngspice via `ngspice -b` | `openemc/spice/runner.py:405` |
| ngspice = Modified BSD, no acknowledgment clause; mixed sub-components | <https://raw.githubusercontent.com/ngspice/ngspice/master/COPYING>; `/usr/share/doc/ngspice/copyright` |
| KiCad = GPL-3+ | `/usr/share/doc/kicad/copyright` |
| PySide6 = LGPL-3.0-only / GPL-2.0-only / GPL-3.0-only | `venv/.../pyside6-6.12.1.dist-info/METADATA`; <https://pypi.org/pypi/PySide6/json> |
| Qt LGPLv3 obligations (notice, texts, relink, no extra restrictions) | <https://www.qt.io/licensing/open-source-lgpl-obligations>; <https://www.gnu.org/licenses/lgpl-3.0.html> §4 |
| Some Qt modules are GPLv3-only | <https://doc.qt.io/qt-6/licensing.html>; e.g. Qt Charts: <https://doc.qt.io/qt-6/qtcharts-index.html> |
| PyQt is GPL/commercial, not LGPL | <https://www.riverbankcomputing.com/commercial/license-faq> |
| numpy/scipy/scikit-rf/vtk = BSD-3; pyvista/pyvistaqt/pyqtgraph/QtPy = MIT | `venv/.../*.dist-info/METADATA` + `LICENSE*`; PyPI JSON |
| matplotlib = PSF-based, BSD-compatible | <https://matplotlib.org/stable/project/license.html> |
| Apache-2.0 patent grant + termination | <https://www.apache.org/licenses/LICENSE-2.0.txt> §3 |
| ODB++ owned by Siemens; registered trademark | <https://odbplusplus.com/>; ODB++ spec PDF; <https://www.siemens.com/en-us/products/pcb/odb-plus-plus/resources/> |
| Artifex v. Hancom settled (no precedent on process boundary) | <https://artifex.com/blog/artifex-and-hancom-reach-settlement-over-ghostscript-open-source-dispute> |

## 12. Open items for the maintainer

1. Add `LICENSE` with the §8 text (year + copyright line), and set
   `license = "MIT"` / `license-files = ["LICENSE"]` in `pyproject.toml`
   (PEP 639), then delete the "undecided" note.
2. Add `THIRD_PARTY_NOTICES.md` (§9) and link it from `README.md`.
3. Add the keep-MIT rules (§7.2) to `CONTRIBUTING.md`, with DCO sign-off.
4. Add the CI checks: banned in-process `openEMS`/`CSXCAD` imports; runtime-license
   allowlist; Qt GPL-only-module grep.
5. Decide whether a future release should be dual `MIT OR Apache-2.0` for the
   patent grant. Not needed now; easy to add later without losing MIT rights.
6. If a frozen app is ever shipped: implement §6.2 before the first release, not
   after.
