/** Minimal printer status used to label a camera-wall tile.
 *
 * Keep this separate from the component so the pure label choice is testable
 * without making the React component a mixed export module.
 */
export interface CameraWallPrintStatus {
  subtask_name?: string | null;
  current_print?: string | null;
  gcode_file?: string | null;
}

/** Pick the first meaningful job label of the status.
 *
 * The server fills these fields from the running print's archive, for a viewer
 * who may read it, and leaves them empty otherwise (``live_projection.job_names``).
 * A file name is shown by its basename only: a camera wall is not a file browser.
 */
export function cameraWallPrintName(status: CameraWallPrintStatus | undefined): string | null {
  for (const candidate of [status?.subtask_name, status?.current_print]) {
    const label = candidate?.trim();
    if (label) return label;
  }
  const gcodeFile = status?.gcode_file?.trim();
  if (gcodeFile) return gcodeFile.split(/[\\/]/).pop() || null;
  return null;
}
