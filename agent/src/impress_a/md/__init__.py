"""The MD label protocol: parameters, systems, the replicate ensemble and the analyses.

**This package is impress-a's and not asteer's**, which the re-homing determination settles:
low-level protein workflows live with impress-a, and `md_label`'s `entry` already names
`asteer.app.tools.labels.MDLabelAgent` (which left this package in C3, 2026-12-22). It is also what keeps CON-4 intact --
OpenMM, MDTraj and the force fields never enter a repo that Dragon tasks import.

Nothing heavy is imported here. Each module imports its own stack inside the functions that
need it, so `import impress_a.md` costs nothing and a campaign process that only *mentions*
the MD protocol does not acquire it.
"""
