# openEMC

openEMC is an open-source tool for cross-simulating ESD and EMC on printed circuit
boards: load a PCB in ODB++ format, optionally supply component values, pick an
injection region and an observation region in a 3D view, and simulate — using
openEMS (FDTD) for full-wave board coupling and ngspice for transient circuit
simulation, entirely on free and open-source software. See `docs/` for the plan,
architecture, and setup.

## License

openEMC is released under the [MIT License](LICENSE). Third-party components and
their notices are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
The GPL-licensed simulators (notably openEMS) are never imported in-process:
openEMC runs them as separate subprocesses, so they remain independent programs
under their own licenses.
