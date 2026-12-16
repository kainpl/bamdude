/**
 * The process-settings data of each slicer BamDude slices with: its option
 * schema, its own process tab, the rules it greys out or hides options by and
 * the Ukrainian text of them, extracted from that slicer's sources at the
 * release the slicer-api sidecar runs (`src/data/slicer/<slicer>/`, README
 * there). The Slice dialog shows the slicer that slices; two slicers name,
 * bound and translate their options differently, so neither borrows the
 * other's.
 *
 * Every file is a chunk of its own, loaded once per slicer when something asks
 * for it and shared by every reader – the data has no business in the main
 * bundle.
 */
import { useEffect, useState } from 'react';

import type { SlicerKind } from '../hooks/useSlicerHealth';
import type { ProcessSchema, ProcessUiTree } from '../types/slicerSettings';
import type { ToggleRules } from './slicerToggle';

export interface SlicerProcessData {
  schema: ProcessSchema;
  tree: ProcessUiTree;
  toggles: ToggleRules;
}

type JsonModule = { default: unknown };
const json = <T>(module: JsonModule) => module.default as T;

const DATA: Record<SlicerKind, () => Promise<[JsonModule, JsonModule, JsonModule]>> = {
  orcaslicer: () =>
    Promise.all([
      import('../data/slicer/orcaslicer/process-schema.json'),
      import('../data/slicer/orcaslicer/process-ui-tree.json'),
      import('../data/slicer/orcaslicer/process-toggle-rules.json'),
    ]),
  bambu_studio: () =>
    Promise.all([
      import('../data/slicer/bambu_studio/process-schema.json'),
      import('../data/slicer/bambu_studio/process-ui-tree.json'),
      import('../data/slicer/bambu_studio/process-toggle-rules.json'),
    ]),
};

const LABELS: Record<SlicerKind, () => Promise<JsonModule>> = {
  orcaslicer: () => import('../data/slicer/orcaslicer/process-uk.json'),
  bambu_studio: () => import('../data/slicer/bambu_studio/process-uk.json'),
};

const loaded = new Map<SlicerKind, Promise<SlicerProcessData>>();

/** One slicer's data; a load that failed is tried again by the next caller. */
export function loadSlicerProcessData(slicer: SlicerKind): Promise<SlicerProcessData> {
  let data = loaded.get(slicer);
  if (!data) {
    data = DATA[slicer]().then(([schema, tree, toggles]) => ({
      schema: json<ProcessSchema>(schema),
      tree: json<ProcessUiTree>(tree),
      toggles: json<ToggleRules>(toggles),
    }));
    loaded.set(slicer, data);
    data.catch(() => loaded.delete(slicer));
  }
  return data;
}

/** The Ukrainian text of one slicer's options: its own catalogue and the reviewed supplements. */
export function loadSlicerProcessLabels(slicer: SlicerKind): Promise<Record<string, string>> {
  return LABELS[slicer]().then((module) => json<Record<string, string>>(module));
}

/**
 * One slicer's data, `null` while it loads, when it could not be loaded or
 * while no slicer is named. Never another slicer's data: a switch of slicer
 * reads `null` until the new one is in.
 */
export function useSlicerProcessData(slicer: SlicerKind | null): { data: SlicerProcessData | null; failed: boolean } {
  const [state, setState] = useState<{ slicer: SlicerKind; data: SlicerProcessData | null; failed: boolean } | null>(null);
  useEffect(() => {
    if (slicer === null) return;
    let cancelled = false;
    loadSlicerProcessData(slicer).then(
      (data) => {
        if (!cancelled) setState({ slicer, data, failed: false });
      },
      () => {
        if (!cancelled) setState({ slicer, data: null, failed: true });
      },
    );
    return () => {
      cancelled = true;
    };
  }, [slicer]);
  if (state === null || state.slicer !== slicer) return { data: null, failed: false };
  return { data: state.data, failed: state.failed };
}
