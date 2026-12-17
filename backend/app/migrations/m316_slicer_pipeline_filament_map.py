"""A saved slice set keeps each filament's side (G01·П1 §10).

- ``slicer_pipelines.filament_map_json`` -- one entry per filament of the set: 0 lets BamDude decide (the nozzle
  plan), 1 the left extruder, 2 the right one -- the values a slice request's ``filament_map`` takes. NULL is
  "BamDude decides every filament"; a map of zeros is stored as NULL (upstream). NULL for every set that exists,
  so nothing changes on upgrade.
"""

from backend.app.migrations.helpers import add_column

version = 316
name = "slicer_pipeline_filament_map"


async def upgrade(conn):
    await add_column(conn, "slicer_pipelines", "filament_map_json TEXT")
