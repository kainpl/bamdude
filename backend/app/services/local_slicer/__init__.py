"""Slicing with the Bambu Studio or OrcaSlicer installed on this computer, instead of a Docker sidecar.

The sidecar's own code runs here, packed into one file (``bundle``), on BamDude's Node, for a program found by
``discovery``. Nothing outside this package starts it or knows its address: callers get a target from
``slicer_routing.resolve_slicer``.
"""
