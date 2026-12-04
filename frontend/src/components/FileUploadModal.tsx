import { useState, useRef, useEffect, type DragEvent } from 'react';
import { useTranslation } from 'react-i18next';
import {
  Upload,
  X,
  File,
  Loader2,
  CheckCircle,
  XCircle,
  Archive as ArchiveIcon,
  Printer,
  Image,
} from 'lucide-react';
import { Link } from 'react-router';
import { api, ApiError } from '../api/client';
import { useToast } from '../contexts/ToastContext';
import type { LibraryFileUploadResponse, LibraryNameMatch, ThumbnailJobTicket, VersionComparison } from '../api/client';
import { isThumbnailUploadName } from '../utils/meshPreviewTypes';
import { countByReason, thumbnailReasonKey } from '../utils/stepThumbnailReasons';
import { Button } from './Button';
import { Modal } from './Modal';
import { VersionPairingStep } from './library/VersionPairingStep';

interface UploadFile {
  file: File;
  status: 'pending' | 'uploading' | 'success' | 'error';
  error?: string;
  isZip?: boolean;
  is3mf?: boolean;
  extractedCount?: number;
  // What the backend did with these bytes. A substitution the user cannot see
  // reads as an upload that did nothing, so the row says which of the three it
  // was: a new row, the row that already held this content, or a row whose file
  // had gone missing and was put back from what was just sent.
  dedupOutcome?: 'deduped' | 'restored';
  dedupName?: string;
  skippedDuplicates?: number;
  // «Is this a new version of X?» (spec library-file-new-version §1): the rows of the target folder under this
  // name, the operator's answer (a row id, or 'separate' for today's upload) and what came of it.
  nameChecked?: boolean;
  versionMatches?: LibraryNameMatch[];
  versionTarget?: number | 'separate';
  versionNote?: 'same' | 'written' | 'duplicate' | 'source_changed';
  duplicateOf?: number;
}

interface Pairing {
  file: File;
  fileId: number;
  comparison: VersionComparison;
}

interface FileUploadModalProps {
  folderId: number | null;
  onClose: () => void;
  onUploadComplete: () => void;
  /** Called after each file is successfully uploaded with its response data. Return a string to show an error and prevent modal from closing. */
  onFileUploaded?: (file: LibraryFileUploadResponse) => string | void;
  /** When true, automatically uploads the file as soon as it's added and closes the modal */
  autoUpload?: boolean;
  /** Validate files before adding. Return a string to reject with an error message. */
  validateFile?: (file: File) => string | undefined;
  /** Restrict file picker to specific file types (e.g. ".gcode,.gcode.3mf") */
  accept?: string;
  /** Files to preload on mount (e.g. from a page-level drop zone). Each file
   * is fed through the same validate-and-add pipeline as picker / in-modal
   * drop, so ZIP options stay visible and the operator can still cancel
   * before upload. The prop is consumed once on mount; subsequent changes
   * don't re-trigger ingestion. */
  initialFiles?: File[];
  /** Receipts of new STEP files' background pictures, for the page's one polling owner. */
  onThumbnailJobs?: (epoch: string, items: Array<{ receipt_id: string; file_id: number }>) => void;
  /** The library's own upload: a file named like one in the folder asks whether it is that file's new version. */
  askNewVersion?: boolean;
}

/** «Is this a new version of X?» — one row of the target folder, or a choice among several. */
function VersionQuestion({
  matches,
  answer,
  onAnswer,
}: {
  matches: LibraryNameMatch[];
  answer: number | 'separate' | undefined;
  onAnswer: (answer: number | 'separate') => void;
}) {
  const { t } = useTranslation();
  const [picked, setPicked] = useState<number>(typeof answer === 'number' ? answer : matches[0].id);
  const chosen = (value: number | 'separate') => answer === value;
  return (
    <div className="mt-1 space-y-1">
      <p className="text-xs text-white">
        {matches.length === 1
          ? t('fileManager.version.question', { name: matches[0].filename })
          : t('fileManager.version.questionMany')}
      </p>
      <div className="flex items-center gap-2 flex-wrap">
        {matches.length > 1 && (
          <select
            aria-label={t('fileManager.version.pickTarget')}
            value={picked}
            onChange={(e) => {
              setPicked(Number(e.target.value));
              if (typeof answer === 'number') onAnswer(Number(e.target.value));
            }}
            className="bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded px-2 py-0.5 text-xs text-white"
          >
            {matches.map((match) => (
              <option key={match.id} value={match.id}>
                {match.filename} (#{match.id})
              </option>
            ))}
          </select>
        )}
        <button
          type="button"
          aria-pressed={typeof answer === 'number'}
          onClick={() => onAnswer(picked)}
          className={`px-2 py-0.5 rounded text-xs border ${typeof answer === 'number' ? 'border-bambu-green text-bambu-green' : 'border-bambu-dark-tertiary text-white'}`}
        >
          {t('fileManager.version.newVersion')}
        </button>
        <button
          type="button"
          aria-pressed={chosen('separate')}
          onClick={() => onAnswer('separate')}
          className={`px-2 py-0.5 rounded text-xs border ${chosen('separate') ? 'border-bambu-green text-bambu-green' : 'border-bambu-dark-tertiary text-white'}`}
        >
          {t('fileManager.version.separateFile')}
        </button>
      </div>
    </div>
  );
}

export function FileUploadModal({ folderId, onClose, onUploadComplete, onFileUploaded, autoUpload, validateFile, accept, initialFiles, onThumbnailJobs, askNewVersion }: FileUploadModalProps) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const [files, setFiles] = useState<UploadFile[]>([]);
  const [isDragging, setIsDragging] = useState(false);
  const [isUploading, setIsUploading] = useState(false);
  const [preserveZipStructure, setPreserveZipStructure] = useState(true);
  const [createFolderFromZip, setCreateFolderFromZip] = useState(false);
  const [generateStlThumbnails, setGenerateStlThumbnails] = useState(true);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [pairing, setPairing] = useState<Pairing | null>(null);
  const [committing, setCommitting] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  // The rows as they are now: a pass resumed after the pairing step reads them, not the closure's copy.
  const filesRef = useRef<UploadFile[]>([]);
  filesRef.current = files;

  const handleDragOver = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setIsDragging(true);
  };

  const handleDragLeave = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setIsDragging(false);
  };

  const handleDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setIsDragging(false);
    addFiles(Array.from(e.dataTransfer.files));
  };

  const handleFileSelect = (e: React.ChangeEvent<HTMLInputElement>) => {
    if (e.target.files) {
      addFiles(Array.from(e.target.files));
    }
  };

  const updateFileStatus = (file: File, update: Partial<UploadFile>) => {
    filesRef.current = filesRef.current.map((f) => (f.file === file ? { ...f, ...update } : f));
    setFiles((prev) => prev.map((f) => (f.file === file ? { ...f, ...update } : f)));
  };

  /** Ask the server which pending names already name a file the operator may give a new version. Returns whether
   *  any did — then the pass stops until each is answered. A failed check asks nothing: today's upload stands. */
  const askVersions = async (pending: UploadFile[]): Promise<boolean> => {
    const unchecked = pending.filter((f) => !f.isZip && !f.nameChecked);
    if (!askNewVersion || unchecked.length === 0) return false;
    let matches: Record<string, LibraryNameMatch[]> = {};
    try {
      matches = (await api.libraryNameCheck(folderId, unchecked.map((f) => f.file.name))).matches;
    } catch {
      matches = {};
    }
    let asked = false;
    for (const uf of unchecked) {
      const found = matches[uf.file.name] ?? [];
      if (found.length > 0) asked = true;
      updateFileStatus(uf.file, { nameChecked: true, versionMatches: found.length > 0 ? found : undefined });
    }
    return asked;
  };

  /** Stage the bytes as the chosen file's new version. True when the pass may go on (nothing to pair). */
  const stageVersion = async (uf: UploadFile, fileId: number): Promise<boolean> => {
    updateFileStatus(uf.file, { status: 'uploading', versionNote: undefined });
    const comparison = await api.stageLibraryVersion(fileId, uf.file);
    if (comparison.same_bytes) {
      updateFileStatus(uf.file, { status: 'success', versionNote: 'same' });
      showToast(t('fileManager.version.sameVersion'), 'info');
      return true;
    }
    if (comparison.duplicate_of !== null) {
      updateFileStatus(uf.file, { status: 'error', versionNote: 'duplicate', duplicateOf: comparison.duplicate_of });
      return true;
    }
    updateFileStatus(uf.file, { status: 'pending' });
    setPairing({ file: uf.file, fileId, comparison });
    return false;
  };

  const reviewAgain = async (uf: UploadFile) => {
    if (typeof uf.versionTarget !== 'number') return;
    setIsUploading(true);
    try {
      await stageVersion(uf, uf.versionTarget);
    } catch (err) {
      updateFileStatus(uf.file, { status: 'error', error: err instanceof Error ? err.message : t('fileManager.uploadFailed') });
    } finally {
      setIsUploading(false);
    }
  };

  const commitPairing = async (platePairs: Record<number, number | null>, acceptedRenames: Array<[string, string]>) => {
    if (!pairing) return;
    const { file, fileId, comparison } = pairing;
    setCommitting(true);
    try {
      const written = await api.commitLibraryVersion(fileId, {
        stage_id: comparison.stage_id,
        identity: comparison.identity,
        plate_pairs: platePairs,
        accepted_renames: acceptedRenames,
      });
      updateFileStatus(file, { status: 'success', versionNote: written.outcome === 'same_bytes' ? 'same' : 'written', dedupName: written.filename });
      showToast(
        written.outcome === 'same_bytes' ? t('fileManager.version.sameVersion') : t('fileManager.version.written', { name: written.filename }),
        'success',
      );
    } catch (err) {
      if (err instanceof ApiError && err.code === 'source_changed') {
        updateFileStatus(file, { status: 'error', versionNote: 'source_changed', error: undefined });
      } else {
        updateFileStatus(file, { status: 'error', error: err instanceof Error ? err.message : t('fileManager.uploadFailed') });
      }
    } finally {
      setCommitting(false);
      setPairing(null);
    }
    // The other files of the pass go on.
    await uploadFiles(filesRef.current);
  };

  const uploadFiles = async (filesToUpload: UploadFile[]) => {
    setIsUploading(true);
    if (await askVersions(filesToUpload.filter((f) => f.status === 'pending'))) {
      setIsUploading(false);
      return;
    }
    // Collected across the whole batch and announced once at the end. A toast
    // per file would stack five deep on a five-file drop, and the modal already
    // says which file was which on its own rows — the toast is for the case the
    // modal is about to close on.
    const reused: string[] = [];
    let restoredCount = 0;
    // A STEP picture is made in the background: every receipt goes to the page's polling owner, and a refusal
    // is announced once at the end, in the closed vocabulary.
    const refusedThumbnails: string[] = [];
    const handOver = (tickets: Array<{ ticket: ThumbnailJobTicket | null | undefined; fileId: number }>) => {
      const byEpoch = new Map<string, Array<{ receipt_id: string; file_id: number }>>();
      for (const { ticket, fileId } of tickets) {
        if (!ticket) continue;
        if (ticket.receipt_id && ticket.jobs_epoch) {
          byEpoch.set(ticket.jobs_epoch, [...(byEpoch.get(ticket.jobs_epoch) ?? []), { receipt_id: ticket.receipt_id, file_id: fileId }]);
        } else if (ticket.error_code) {
          refusedThumbnails.push(ticket.error_code);
        }
      }
      for (const [epoch, items] of byEpoch) onThumbnailJobs?.(epoch, items);
    };

    for (const listed of filesToUpload) {
      const uf = filesRef.current.find((f) => f.file === listed.file) ?? listed;
      if (uf.status !== 'pending') continue;

      try {
        if (typeof uf.versionTarget === 'number') {
          if (!(await stageVersion(uf, uf.versionTarget))) {
            // The pairing step is open: the pass resumes when the operator has answered it.
            setIsUploading(false);
            return;
          }
          continue;
        }
        updateFileStatus(uf.file, { status: 'uploading' });
        if (uf.isZip) {
          const result = await api.extractZipFile(uf.file, folderId, preserveZipStructure, createFolderFromZip, generateStlThumbnails);
          handOver((result.files ?? []).map((entry) => ({ ticket: entry.thumbnail_job, fileId: entry.file_id })));
          updateFileStatus(uf.file, {
            status: result.errors.length > 0 && result.extracted === 0 ? 'error' : 'success',
            extractedCount: result.extracted,
            skippedDuplicates: result.skipped_duplicates,
            error: result.errors.length > 0 ? t('fileManager.zipFilesFailed', '{{count}} files failed', { count: result.errors.length }) : undefined,
          });
        } else {
          const result = await api.uploadLibraryFile(uf.file, folderId, generateStlThumbnails);
          handOver([{ ticket: result.thumbnail_job, fileId: result.id }]);
          updateFileStatus(uf.file, {
            status: 'success',
            dedupOutcome: result.outcome === 'created' ? undefined : result.outcome,
            dedupName: result.filename,
          });
          if (result.outcome === 'deduped') reused.push(result.filename);
          if (result.outcome === 'restored') restoredCount += 1;
          const error = onFileUploaded?.(result);
          if (error) {
            setUploadError(error);
            setFiles([]);
            setIsUploading(false);
            return;
          }
        }
      } catch (err) {
        updateFileStatus(uf.file, {
          status: 'error',
          error: err instanceof Error ? err.message : t('fileManager.uploadFailed', 'Upload failed'),
        });
      }
    }

    setIsUploading(false);
    // ⚠️ Before onUploadComplete / onClose: the modal closes itself when nothing
    // failed, taking its per-row messages with it, and a substitution the user
    // never saw reads as an upload that did nothing.
    if (reused.length === 1) {
      showToast(t('fileManager.dedupUsedExisting', { name: reused[0] }), 'info');
    } else if (reused.length > 1) {
      showToast(t('fileManager.dedupUsedExistingMany', { count: reused.length }), 'info');
    }
    if (restoredCount > 0) {
      showToast(t('fileManager.dedupRestoredToast', { count: restoredCount }), 'info');
    }
    for (const [code, count] of countByReason(refusedThumbnails)) {
      const reason = t(thumbnailReasonKey(code));
      showToast(
        count === 1
          ? t('fileManager.stepThumbnail.notQueued', { reason })
          : t('fileManager.stepThumbnail.notQueuedMany', { count, reason }),
        'info',
      );
    }
    onUploadComplete();
    // #1401: don't auto-close if any file ended with an error — the
    // user needs to see the rejection message (e.g. "raw .gcode
    // upload"), not have the modal vanish before they can read it.
    // Closing happens via the X / Close button instead, after the
    // user has seen what failed.
    setFiles((prev) => {
      const anyFailed = prev.some((f) => f.status === 'error');
      if (!anyFailed) {
        onClose();
      }
      return prev;
    });
  };

  const addFiles = (newFiles: File[]) => {
    setUploadError(null);
    if (validateFile) {
      for (const file of newFiles) {
        const error = validateFile(file);
        if (error) {
          setUploadError(error);
          return;
        }
      }
    }
    const toUpload: UploadFile[] = newFiles.map((file) => ({
      file,
      status: 'pending' as const,
      isZip: file.name.toLowerCase().endsWith('.zip'),
      is3mf: file.name.toLowerCase().endsWith('.3mf'),
    }));
    setFiles((prev) => [...prev, ...toUpload]);

    if (autoUpload && newFiles.length > 0) {
      uploadFiles(toUpload);
    }
  };

  const removeFile = (index: number) => {
    setFiles((prev) => prev.filter((_, i) => i !== index));
  };

  // Ref-guarded so React.StrictMode's intentional double-invocation of
  // mount effects in dev doesn't add the dropped files twice.
  const initialFilesConsumedRef = useRef(false);
  useEffect(() => {
    if (initialFilesConsumedRef.current) return;
    if (initialFiles && initialFiles.length > 0) {
      initialFilesConsumedRef.current = true;
      addFiles(initialFiles);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const hasZipFiles = files.some((f) => f.isZip && f.status === 'pending');
  // STL, OBJ, STEP and PDF all get a picture; STEP's is made in the background after the upload.
  const hasStlFiles = files.some((f) => isThumbnailUploadName(f.file.name) && f.status === 'pending');
  const has3mfFiles = files.some((f) => f.is3mf && f.status === 'pending');
  const pendingCount = files.filter((f) => f.status === 'pending').length;
  const allDone = files.length > 0 && pendingCount === 0 && !isUploading;
  const unanswered = files.some((f) => f.status === 'pending' && f.versionMatches && f.versionTarget === undefined);

  return (
    <Modal onClose={onClose} title={t('fileManager.uploadFiles')} size="lg">
      <div className="p-4 space-y-4">
        {/* Drop Zone */}
        <div
          onDragOver={handleDragOver}
          onDragLeave={handleDragLeave}
          onDrop={handleDrop}
          onClick={() => fileInputRef.current?.click()}
          className={`border-2 border-dashed rounded-lg p-8 text-center cursor-pointer transition-colors ${
            isDragging
              ? 'border-bambu-green bg-bambu-green/10'
              : 'border-bambu-dark-tertiary hover:border-bambu-green/50'
          }`}
        >
          <Upload className={`w-10 h-10 mx-auto mb-3 ${isDragging ? 'text-bambu-green' : 'text-bambu-gray'}`} />
          <p className="text-white font-medium">
            {isDragging ? t('fileManager.dropFilesHere') : t('fileManager.dragDropFiles')}
          </p>
          <p className="text-sm text-bambu-gray mt-1">{t('fileManager.orClickToBrowse')}</p>
          <p className="text-xs text-bambu-gray/70 mt-2">{t('fileManager.allFileTypesSupported')}</p>
        </div>

        <input
          ref={fileInputRef}
          type="file"
          multiple
          accept={accept}
          className="hidden"
          onChange={handleFileSelect}
        />

        {/* ZIP Options */}
        {hasZipFiles && (
          <div className="p-3 bg-blue-50 dark:bg-blue-500/10 border border-blue-300 dark:border-blue-500/30 rounded-lg">
            <div className="flex items-start gap-3">
              <ArchiveIcon className="w-5 h-5 text-blue-600 dark:text-blue-400 mt-0.5 flex-shrink-0" />
              <div className="flex-1">
                <p className="text-sm text-blue-700 dark:text-blue-300 font-medium">{t('fileManager.zipFilesDetected')}</p>
                <p className="text-xs text-blue-700/80 dark:text-blue-300/70 mt-1">
                  {t('fileManager.zipExtractOptions')}
                </p>
                <label className="flex items-center gap-2 mt-2 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={preserveZipStructure}
                    onChange={(e) => setPreserveZipStructure(e.target.checked)}
                    className="accent-bambu-green w-4 h-4 rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green"
                  />
                  <span className="text-sm text-white">{t('fileManager.preserveZipStructure')}</span>
                </label>
                <label className="flex items-center gap-2 mt-2 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={createFolderFromZip}
                    onChange={(e) => setCreateFolderFromZip(e.target.checked)}
                    className="accent-bambu-green w-4 h-4 rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green"
                  />
                  <span className="text-sm text-white">{t('fileManager.createFolderFromZip')}</span>
                </label>
              </div>
            </div>
          </div>
        )}

        {/* 3MF File Info */}
        {has3mfFiles && (
          <div className="p-3 bg-purple-50 dark:bg-purple-500/10 border border-purple-300 dark:border-purple-500/30 rounded-lg">
            <div className="flex items-start gap-3">
              <Printer className="w-5 h-5 text-purple-600 dark:text-purple-400 mt-0.5 flex-shrink-0" />
              <div className="flex-1">
                <p className="text-sm text-purple-700 dark:text-purple-300 font-medium">{t('fileManager.threemfDetected')}</p>
                <p className="text-xs text-purple-700/80 dark:text-purple-300/70 mt-1">
                  {t('fileManager.threemfExtractionInfo')}
                </p>
              </div>
            </div>
          </div>
        )}

        {/* STL Thumbnail Options */}
        {(hasStlFiles || hasZipFiles) && (
          <div className="p-3 bg-bambu-green/10 border border-bambu-green/30 rounded-lg">
            <div className="flex items-start gap-3">
              <Image className="w-5 h-5 text-bambu-green mt-0.5 flex-shrink-0" />
              <div className="flex-1">
                <p className="text-sm text-bambu-green font-medium">{t('fileManager.stlThumbnailGeneration')}</p>
                <p className="text-xs text-bambu-green/70 mt-1">
                  {hasZipFiles && !hasStlFiles
                    ? t('fileManager.zipMayContainStl')
                    : t('fileManager.thumbnailsCanBeGenerated')}
                </p>
                <label className="flex items-center gap-2 mt-2 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={generateStlThumbnails}
                    onChange={(e) => setGenerateStlThumbnails(e.target.checked)}
                    className="accent-bambu-green w-4 h-4 rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green"
                  />
                  <span className="text-sm text-white">{t('fileManager.generateThumbnailsForStl')}</span>
                </label>
              </div>
            </div>
          </div>
        )}

        {/* File List */}
        {files.length > 0 && (
          <div className="max-h-48 overflow-y-auto space-y-2">
            {files.map((uploadFile, index) => (
              <div
                key={index}
                className="flex items-center gap-3 p-2 bg-bambu-dark rounded-lg"
              >
                {uploadFile.isZip ? (
                  <ArchiveIcon className="w-4 h-4 text-blue-600 dark:text-blue-400 flex-shrink-0" />
                ) : (
                  <File className="w-4 h-4 text-bambu-gray flex-shrink-0" />
                )}
                <div className="flex-1 min-w-0">
                  <p className="text-sm text-white truncate">{uploadFile.file.name}</p>
                  <p className="text-xs text-bambu-gray">
                    {(uploadFile.file.size / 1024 / 1024).toFixed(2)} MB
                    {uploadFile.isZip && uploadFile.status === 'pending' && (
                      <span className="text-blue-700 dark:text-blue-400 ml-2">• {t('fileManager.willBeExtracted')}</span>
                    )}
                    {uploadFile.extractedCount !== undefined && (
                      <span className="text-green-700 dark:text-green-400 ml-2">• {t('fileManager.filesExtracted', { count: uploadFile.extractedCount })}</span>
                    )}
                    {uploadFile.skippedDuplicates ? (
                      <span className="text-blue-700 dark:text-blue-400 ml-2">• {t('fileManager.dedupSkippedInZip', { count: uploadFile.skippedDuplicates })}</span>
                    ) : null}
                  </p>
                  {uploadFile.dedupOutcome === 'deduped' && (
                    <p className="text-xs text-blue-700 dark:text-blue-400 mt-1 break-words">
                      {t('fileManager.dedupUsedExisting', { name: uploadFile.dedupName })}
                    </p>
                  )}
                  {uploadFile.dedupOutcome === 'restored' && (
                    <p className="text-xs text-blue-700 dark:text-blue-400 mt-1 break-words">
                      {t('fileManager.dedupRestored')}
                    </p>
                  )}
                  {/* #1401: errors render inline rather than as a
                      hover-only title. The backend's rejection
                      messages explain the actual fix (re-export as
                      .gcode.3mf) — useless if the user can't read
                      them. */}
                  {uploadFile.status === 'error' && uploadFile.error && (
                    <p className="text-xs text-red-700 dark:text-red-400 mt-1 break-words">{uploadFile.error}</p>
                  )}
                  {uploadFile.status === 'pending' && uploadFile.versionMatches && (
                    <VersionQuestion
                      matches={uploadFile.versionMatches}
                      answer={uploadFile.versionTarget}
                      onAnswer={(answer) => updateFileStatus(uploadFile.file, { versionTarget: answer })}
                    />
                  )}
                  {uploadFile.versionNote === 'same' && (
                    <p className="text-xs text-blue-700 dark:text-blue-400 mt-1">{t('fileManager.version.sameVersion')}</p>
                  )}
                  {uploadFile.versionNote === 'written' && (
                    <p className="text-xs text-green-700 dark:text-green-400 mt-1">
                      {t('fileManager.version.written', { name: uploadFile.dedupName })}
                    </p>
                  )}
                  {uploadFile.versionNote === 'duplicate' && uploadFile.duplicateOf !== undefined && (
                    <div className="text-xs text-amber-700 dark:text-amber-400 mt-1 space-y-0.5">
                      <p>{t('fileManager.version.duplicateOf')}</p>
                      <Link to={`/files?selected=${uploadFile.duplicateOf}`} className="underline">
                        {t('fileManager.version.openDuplicate')}
                      </Link>
                      <p>{t('fileManager.version.duplicateHint')}</p>
                    </div>
                  )}
                  {uploadFile.versionNote === 'source_changed' && (
                    <div className="text-xs text-amber-700 dark:text-amber-400 mt-1 flex items-center gap-2 flex-wrap">
                      <span>{t('fileManager.version.sourceChanged')}</span>
                      <button type="button" className="underline" onClick={() => reviewAgain(uploadFile)}>
                        {t('fileManager.version.reviewAgain')}
                      </button>
                    </div>
                  )}
                </div>
                {uploadFile.status === 'pending' && (
                  <button
                    onClick={() => removeFile(index)}
                    className="p-1 hover:bg-bambu-dark-tertiary rounded"
                  >
                    <X className="w-4 h-4 text-bambu-gray" />
                  </button>
                )}
                {uploadFile.status === 'uploading' && (
                  <Loader2 className="w-4 h-4 text-bambu-green animate-spin" />
                )}
                {uploadFile.status === 'success' && (
                  <CheckCircle className="w-4 h-4 text-green-500" />
                )}
                {uploadFile.status === 'error' && (
                  <span title={uploadFile.error}>
                    <XCircle className="w-4 h-4 text-red-500" />
                  </span>
                )}
              </div>
            ))}
          </div>
        )}

        {pairing && (
          <VersionPairingStep comparison={pairing.comparison} onDecide={commitPairing} busy={committing} />
        )}

        {/* Compatibility Error */}
        {uploadError && (
          <div className="p-3 bg-red-50 dark:bg-red-500/10 border border-red-300 dark:border-red-500/30 rounded-lg">
            <div className="flex items-start gap-3">
              <XCircle className="w-5 h-5 text-red-600 dark:text-red-400 mt-0.5 flex-shrink-0" />
              <p className="text-sm text-red-700 dark:text-red-300">{uploadError}</p>
            </div>
          </div>
        )}
      </div>

      <div className="p-4 border-t border-bambu-dark-tertiary flex justify-end gap-2">
        <Button variant="secondary" onClick={onClose}>
          {t('common.cancel')}
        </Button>
        {!allDone && (
          <Button
            onClick={() => uploadFiles(files)}
            disabled={pendingCount === 0 || isUploading || unanswered || pairing !== null}
          >
            {isUploading ? (
              <>
                <Loader2 className="w-4 h-4 mr-2 animate-spin" />
                {t('fileManager.uploading')}
              </>
            ) : (
              <>
                <Upload className="w-4 h-4 mr-2" />
                {t('common.upload')} {pendingCount > 0 ? `(${pendingCount})` : ''}
              </>
            )}
          </Button>
        )}
      </div>
    </Modal>
  );
}
