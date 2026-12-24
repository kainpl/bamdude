import { useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Loader2, RotateCcw } from 'lucide-react';
import { api, type SliceRequest } from '../api/client';
import { useTheme } from '../contexts/ThemeContext';
import type { EditableModelObject } from '../utils/editableModel';
import {
  hasPosition,
  hasRotation,
  normalizeAngle,
  ZERO_POSITION,
  ZERO_ROTATION,
  type ObjectPosition,
  type ObjectPositionMap,
  type ObjectRotationMap,
  type RotationAngles,
} from '../utils/objectRotation';
import type { BedVolume } from '../utils/printerBed';
import { Button } from './Button';
import { ModelViewer } from './ModelViewer';
import { NumberInput } from './NumberInput';

/** A pause in the changes before the slicer is asked: a preview is a whole slice. */
const PREVIEW_DELAY_MS = 750;

const NUMBER_CLASS =
  'w-full px-2 py-1.5 rounded bg-bambu-dark border border-bambu-dark-tertiary text-white text-sm disabled:opacity-50';
const QUARTER_TURN_CLASS =
  'px-2 py-1 rounded border border-bambu-dark-tertiary text-xs text-bambu-gray hover:text-white disabled:opacity-50';

interface SliceObjectOrientationProps {
  source: { kind: 'libraryFile' | 'archive'; id: number };
  /** The file the slice takes: its objects are numbered as the slice's body names them. */
  modelUrl: string;
  fileType: '3mf' | 'stl';
  /** The bed the 3MF was laid out on, and the picked printer's, where its profile says. */
  sourceBed?: BedVolume | null;
  previewBed?: BedVolume | null;
  selectedPlateId: number | null;
  sliceAllPlates: boolean;
  rotations: ObjectRotationMap;
  positions: ObjectPositionMap;
  autoOrient: boolean;
  autoArrange: boolean;
  /** The moves are locked by copies of the plate, which the slicer lays out when it slices and the preview
   *  does not show (upstream #3865). */
  copiesPlacement?: boolean;
  /** The moves are locked because the file is no project of the slicer, which places its objects itself. */
  placedBySlicer?: boolean;
  disabled?: boolean;
  onRotationsChange: (rotations: ObjectRotationMap) => void;
  onPositionsChange: (positions: ObjectPositionMap) => void;
  /** The slice's body, for the slicer's own preview of an automatic option; null while it cannot be asked. */
  previewRequest: SliceRequest | null;
}

/**
 * The Slice dialog's editor of single objects (upstream #3971, #3978): turn and move each one for this slice
 * by numbers or by the handles in 3D. Where the slicer turns or places the objects itself, its own result is
 * shown instead – a slice whose output nobody keeps.
 */
export default function SliceObjectOrientation({
  source,
  modelUrl,
  fileType,
  sourceBed,
  previewBed,
  selectedPlateId,
  sliceAllPlates,
  rotations,
  positions,
  autoOrient,
  autoArrange,
  copiesPlacement = false,
  placedBySlicer = false,
  disabled = false,
  onRotationsChange,
  onPositionsChange,
  previewRequest,
}: SliceObjectOrientationProps) {
  const { t } = useTranslation();
  const { resolvedMode } = useTheme();
  const [objects, setObjects] = useState<EditableModelObject[]>([]);
  const [selectedIndex, setSelectedIndex] = useState<number | null>(null);
  const [mode, setMode] = useState<'rotate' | 'move'>('rotate');
  const [sliced, setSliced] = useState<Blob | null>(null);
  const [previewPending, setPreviewPending] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);

  // One preview per body: the source model is back in view as soon as anything changes, so the slicer's
  // geometry is never shown for a body it was not made from, nor with the manual edits applied over it.
  const previewSignature = previewRequest ? JSON.stringify(previewRequest) : null;
  useEffect(() => {
    if (previewSignature === null) return;
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      setPreviewPending(true);
      try {
        const body = JSON.parse(previewSignature) as SliceRequest;
        const blob =
          source.kind === 'libraryFile'
            ? await api.previewLibraryGeometry(source.id, body, controller.signal)
            : await api.previewArchiveGeometry(source.id, body, controller.signal);
        if (!controller.signal.aborted) setSliced(blob);
      } catch (error) {
        if (!controller.signal.aborted) setPreviewError(error instanceof Error ? error.message : String(error));
      } finally {
        if (!controller.signal.aborted) setPreviewPending(false);
      }
    }, PREVIEW_DELAY_MS);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
      setSliced(null);
      setPreviewPending(false);
      setPreviewError(null);
    };
  }, [previewSignature, source.kind, source.id]);

  const shownObjects = useMemo(() => {
    if (sliceAllPlates || selectedPlateId == null) return objects;
    const onPlate = objects.filter((object) => object.plateId === selectedPlateId);
    return onPlate.length > 0 ? onPlate : objects;
  }, [objects, selectedPlateId, sliceAllPlates]);

  useEffect(() => {
    if (selectedIndex != null && shownObjects.some((object) => object.instanceIndex === selectedIndex)) return;
    setSelectedIndex(shownObjects[0]?.instanceIndex ?? null);
  }, [shownObjects, selectedIndex]);

  const changeRotation = (index: number, rotation: RotationAngles) => {
    const next = { ...rotations };
    if (hasRotation(rotation)) next[index] = rotation;
    else delete next[index];
    onRotationsChange(next);
  };
  const changePosition = (index: number, position: ObjectPosition) => {
    const next = { ...positions };
    if (hasPosition(position)) next[index] = position;
    else delete next[index];
    onPositionsChange(next);
  };

  const rotationLocked = disabled || autoOrient;
  // What room an object needs is not known before the slicer has turned it: no place can be picked for it.
  const movementLocked = disabled || autoArrange || autoOrient;
  // The handles do what is still a person's; the choice made is back when the option goes.
  const canMove = !movementLocked || rotationLocked;
  const canRotate = !rotationLocked || movementLocked;
  const handles = mode === 'move' ? (canMove ? 'move' : 'rotate') : canRotate ? 'rotate' : 'move';
  const edited = Object.keys(rotations).length > 0 || Object.keys(positions).length > 0;
  const selected = shownObjects.find((object) => object.instanceIndex === selectedIndex);
  const rotation = (selected && rotations[selected.instanceIndex]) ?? ZERO_ROTATION;
  const position = (selected && positions[selected.instanceIndex]) ?? ZERO_POSITION;
  const objectLabel = (object: EditableModelObject) =>
    object.name || t('slice.orientation.objectFallback', { index: object.instanceIndex + 1 });

  const layoutBed = fileType === 'stl' ? previewBed : (sourceBed ?? previewBed);
  const otherBed =
    fileType === '3mf' && sourceBed && previewBed && (sourceBed.x !== previewBed.x || sourceBed.y !== previewBed.y);
  const bedSize = (bed: BedVolume) => `${bed.x} × ${bed.y}`;

  return (
    <section aria-label={t('slice.orientation.title')} className="space-y-3">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <p className="min-w-0 flex-1 basis-64 text-xs text-bambu-gray">
          {t('slice.orientation.hint')}
          {otherBed && (
            <span className="mt-1 block">
              {t('slice.orientation.otherBed', { source: bedSize(sourceBed), target: bedSize(previewBed) })}
            </span>
          )}
        </p>
        {edited && (
          <Button
            variant="secondary"
            size="sm"
            disabled={disabled}
            onClick={() => {
              onRotationsChange({});
              onPositionsChange({});
            }}
          >
            <RotateCcw className="w-3.5 h-3.5" aria-hidden="true" />
            {t('slice.orientation.resetAll')}
          </Button>
        )}
      </div>
      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_20rem]">
        <div className="relative min-h-[400px] overflow-hidden rounded-md border border-bambu-dark-tertiary bg-bambu-dark">
          <div className="absolute inset-0">
            <ModelViewer
              url={modelUrl}
              content={sliced}
              fileType={sliced ? '3mf' : fileType}
              buildVolume={(sliced ? previewBed : layoutBed) ?? undefined}
              theme={resolvedMode}
              selectedPlateId={sliceAllPlates ? null : selectedPlateId}
              geometryEditing={!sliced}
              rotationEditing={!sliced && !rotationLocked && handles === 'rotate'}
              positionEditing={!sliced && !movementLocked && handles === 'move'}
              objectRotations={sliced || autoOrient ? undefined : rotations}
              objectPositions={sliced || autoArrange || autoOrient ? undefined : positions}
              selectedInstanceIndex={selectedIndex}
              onSelectInstance={setSelectedIndex}
              onObjectRotationChange={changeRotation}
              onObjectPositionChange={changePosition}
              onEditableObjectsChange={setObjects}
              className="h-full"
            />
          </div>
          {previewPending && (
            <div
              role="status"
              className="absolute left-3 top-3 flex items-center gap-2 rounded bg-bambu-dark/85 px-2 py-1 text-xs text-bambu-gray"
            >
              <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" />
              {t('slice.orientation.previewUpdating')}
            </div>
          )}
          {previewError && (
            <div
              role="alert"
              className="absolute inset-x-3 top-3 max-h-40 overflow-y-auto rounded bg-bambu-dark/90 px-3 py-2 text-xs text-red-700 dark:text-red-400"
            >
              {t('slice.orientation.previewFailed', { error: previewError })}
            </div>
          )}
        </div>
        <div className="min-w-0 space-y-3">
          <div
            role="group"
            aria-label={t('slice.orientation.objects')}
            className="flex max-h-40 flex-wrap gap-1.5 overflow-y-auto"
          >
            {shownObjects.map((object) => (
              <button
                key={object.instanceIndex}
                type="button"
                disabled={disabled}
                onClick={() => setSelectedIndex(object.instanceIndex)}
                aria-pressed={selectedIndex === object.instanceIndex}
                className={`max-w-full truncate rounded border px-2 py-1 text-xs transition-colors disabled:opacity-50 ${
                  selectedIndex === object.instanceIndex
                    ? 'border-bambu-green bg-bambu-green/20 text-white'
                    : 'border-bambu-dark-tertiary text-bambu-gray hover:text-white'
                }`}
              >
                {objectLabel(object)}
                {object.name && <span className="text-bambu-gray"> #{object.instanceIndex + 1}</span>}
                {(hasRotation(rotations[object.instanceIndex]) || hasPosition(positions[object.instanceIndex])) && (
                  <span className="ml-1 text-bambu-green" role="img" aria-label={t('slice.orientation.edited')}>
                    ●
                  </span>
                )}
              </button>
            ))}
            {objects.length === 0 && (
              <p className="text-xs text-bambu-gray" role="status">
                {t('slice.orientation.empty')}
              </p>
            )}
          </div>
          {selected && (
            <div className="space-y-3 rounded-md border border-bambu-dark-tertiary p-3">
              <div className="flex items-center justify-between gap-2">
                <div className="flex gap-2" role="group" aria-label={t('slice.orientation.interactionMode')}>
                  {(['rotate', 'move'] as const).map((choice) => (
                    <Button
                      key={choice}
                      variant={handles === choice ? 'primary' : 'secondary'}
                      size="sm"
                      disabled={choice === 'rotate' ? rotationLocked : movementLocked}
                      aria-pressed={handles === choice}
                      onClick={() => setMode(choice)}
                    >
                      {t(choice === 'rotate' ? 'slice.orientation.modeRotate' : 'slice.orientation.modeMove')}
                    </Button>
                  ))}
                </div>
                <button
                  type="button"
                  disabled={disabled || (!hasRotation(rotation) && !hasPosition(position))}
                  onClick={() => {
                    changeRotation(selected.instanceIndex, ZERO_ROTATION);
                    changePosition(selected.instanceIndex, ZERO_POSITION);
                  }}
                  className="text-xs text-bambu-gray hover:text-white disabled:opacity-40"
                >
                  {t('slice.orientation.resetObject')}
                </button>
              </div>
              <div className="space-y-1.5">
                <p className="text-xs text-bambu-gray">{t('slice.orientation.rotation')}</p>
                {autoOrient && <p className="text-xs text-bambu-gray">{t('slice.orientation.autoOrientLocked')}</p>}
                {(['x', 'y', 'z'] as const).map((axis) => {
                  const name = axis.toUpperCase();
                  const turnBy = (degrees: number) =>
                    changeRotation(selected.instanceIndex, { ...rotation, [axis]: normalizeAngle(rotation[axis] + degrees) });
                  return (
                    <div key={axis} className="grid grid-cols-[1.25rem_minmax(4rem,1fr)_auto_auto] items-center gap-1.5">
                      <span className="text-xs font-medium text-bambu-gray" aria-hidden="true">
                        {name}
                      </span>
                      <NumberInput
                        key={selected.instanceIndex}
                        aria-label={t('slice.orientation.axisLabel', { axis: name })}
                        value={rotation[axis]}
                        fallback={0}
                        disabled={rotationLocked}
                        onChange={(value) =>
                          changeRotation(selected.instanceIndex, { ...rotation, [axis]: normalizeAngle(value) })
                        }
                        className={NUMBER_CLASS}
                      />
                      <button
                        type="button"
                        disabled={rotationLocked}
                        aria-label={t('slice.orientation.rotateMinus', { axis: name, degrees: 90 })}
                        onClick={() => turnBy(-90)}
                        className={QUARTER_TURN_CLASS}
                      >
                        −90°
                      </button>
                      <button
                        type="button"
                        disabled={rotationLocked}
                        aria-label={t('slice.orientation.rotatePlus', { axis: name, degrees: 90 })}
                        onClick={() => turnBy(90)}
                        className={QUARTER_TURN_CLASS}
                      >
                        +90°
                      </button>
                    </div>
                  );
                })}
              </div>
              <div className="space-y-1.5">
                <p className="text-xs text-bambu-gray">{t('slice.orientation.position')}</p>
                {autoArrange ? (
                  <p className="text-xs text-bambu-gray">
                    {t(
                      copiesPlacement
                        ? 'slice.orientation.copiesLocked'
                        : placedBySlicer
                          ? 'slice.orientation.notItsProjectLocked'
                          : 'slice.orientation.autoArrangeLocked',
                    )}
                  </p>
                ) : autoOrient ? (
                  <p className="text-xs text-bambu-gray">{t('slice.orientation.autoOrientMoveLocked')}</p>
                ) : (
                  <div className="grid grid-cols-2 gap-1.5">
                    {(['x', 'y'] as const).map((axis) => (
                      <div key={axis} className="grid grid-cols-[1.25rem_minmax(0,1fr)] items-center gap-1.5">
                        <span className="text-xs font-medium text-bambu-gray" aria-hidden="true">
                          {axis.toUpperCase()}
                        </span>
                        <NumberInput
                          key={selected.instanceIndex}
                          aria-label={t('slice.orientation.positionAxisLabel', { axis: axis.toUpperCase() })}
                          value={position[axis]}
                          fallback={0}
                          disabled={movementLocked}
                          onChange={(value) => changePosition(selected.instanceIndex, { ...position, [axis]: value })}
                          className={NUMBER_CLASS}
                        />
                      </div>
                    ))}
                  </div>
                )}
              </div>
              <p className="text-xs text-bambu-gray">{t('slice.orientation.axesHint')}</p>
            </div>
          )}
        </div>
      </div>
    </section>
  );
}
