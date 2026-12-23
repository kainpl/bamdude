import type { ServiceId } from './attention';

/** Where each service's texts live under `system.` in the locales. */
export const SERVICE_KEYS: Record<ServiceId, string> = {
  preview: 'preview',
  camera: 'cameraWorker',
  broker: 'workerBroker',
  analysis: 'analysisWorker',
  assembly: 'assemblyWorker',
  libraryFile: 'libraryFileWorker',
  partRender: 'partRenderWorker',
};
