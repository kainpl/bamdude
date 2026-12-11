import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { X, Tag, Plus, Loader2 } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { api } from '../api/client';
import { Button } from './Button';
import { Modal } from './Modal';
import { useToast } from '../contexts/ToastContext';

interface BatchTagModalProps {
  selectedIds: number[];
  existingTags: string[];
  onClose: () => void;
}

export function BatchTagModal({ selectedIds, existingTags, onClose }: BatchTagModalProps) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const [newTag, setNewTag] = useState('');
  const [selectedTags, setSelectedTags] = useState<Set<string>>(new Set());
  const [mode, setMode] = useState<'add' | 'remove'>('add');

  const batchTagMutation = useMutation({
    mutationFn: async () => {
      const tagsArray = Array.from(selectedTags);
      let successCount = 0;

      // Process sequentially to avoid SQLite database locks
      for (const id of selectedIds) {
        try {
          const archive = await api.getArchive(id);
          const currentTags = archive.tags ? archive.tags.split(',').map((tag) => tag.trim()).filter(Boolean) : [];

          let newTags: string[];
          if (mode === 'add') {
            // Add tags that aren't already present
            newTags = [...new Set([...currentTags, ...tagsArray])];
          } else {
            // Remove selected tags
            newTags = currentTags.filter((tag) => !selectedTags.has(tag));
          }

          await api.updateArchive(id, { tags: newTags.join(', ') });
          successCount++;
        } catch (err) {
          console.error(`Failed to update archive ${id}:`, err);
          throw new Error(t('archives.batchTag.failedOnArchive', { id, error: err instanceof Error ? err.message : t('common.unknownError') }));
        }
      }
      return { count: successCount, mode, tags: tagsArray };
    },
    onSuccess: ({ count, mode, tags }) => {
      queryClient.invalidateQueries({ queryKey: ['archives'] });
      const tagsText = t('archives.batchTag.tagCount', { count: tags.length });
      showToast(mode === 'add'
        ? t('archives.batchTag.addedToast', { count, tags: tagsText })
        : t('archives.batchTag.removedToast', { count, tags: tagsText }));
      onClose();
    },
    onError: (error: Error) => {
      showToast(error.message || t('archives.batchTag.updateFailed'), 'error');
    },
  });

  const toggleTag = (tag: string) => {
    setSelectedTags((prev) => {
      const next = new Set(prev);
      if (next.has(tag)) {
        next.delete(tag);
      } else {
        next.add(tag);
      }
      return next;
    });
  };

  const addNewTag = () => {
    if (newTag.trim() && !selectedTags.has(newTag.trim())) {
      setSelectedTags((prev) => new Set([...prev, newTag.trim()]));
      setNewTag('');
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      addNewTag();
    }
  };

  return (
    <Modal
      onClose={onClose}
      title={mode === 'add' ? t('archives.batchTag.addTags') : t('archives.batchTag.removeTags')}
      icon={<Tag className="w-5 h-5 text-bambu-green" />}
      size="md"
    >
      {/* Content */}
      <div className="p-4 space-y-4">
        <p className="text-sm text-bambu-gray">
          {mode === 'add'
            ? t('archives.batchTag.addDescription', { count: selectedIds.length })
            : t('archives.batchTag.removeDescription', { count: selectedIds.length })}
        </p>

        {/* Mode toggle */}
        <div className="flex gap-2">
          <Button
            size="sm"
            variant={mode === 'add' ? 'primary' : 'secondary'}
            onClick={() => setMode('add')}
          >
            {t('archives.batchTag.addTags')}
          </Button>
          <Button
            size="sm"
            variant={mode === 'remove' ? 'primary' : 'secondary'}
            onClick={() => setMode('remove')}
          >
            {t('archives.batchTag.removeTags')}
          </Button>
        </div>

        {/* New tag input (only for add mode) */}
        {mode === 'add' && (
          <div className="flex gap-2">
            <input
              type="text"
              placeholder={t('archives.batchTag.newTagPlaceholder')}
              className="flex-1 px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:border-bambu-green focus:outline-none"
              value={newTag}
              onChange={(e) => setNewTag(e.target.value)}
              onKeyDown={handleKeyDown}
            />
            <Button size="sm" variant="secondary" onClick={addNewTag} disabled={!newTag.trim()} aria-label={t('archives.batchTag.addTag')} data-hint={t('archives.batchTag.addTag')}>
              <Plus className="w-4 h-4" />
            </Button>
          </div>
        )}

        {/* Existing tags */}
        {existingTags.length > 0 && (
          <div>
            <p className="text-xs text-bambu-gray mb-2">{t('archives.batchTag.existingTags')}</p>
            <div className="flex flex-wrap gap-2">
              {existingTags.map((tag) => (
                <button
                  key={tag}
                  onClick={() => toggleTag(tag)}
                  className={`px-2 py-1 rounded text-sm transition-colors ${
                    selectedTags.has(tag)
                      ? 'bg-bambu-green text-white'
                      : 'bg-bambu-dark-tertiary text-bambu-gray-light hover:bg-bambu-dark'
                  }`}
                >
                  {tag}
                </button>
              ))}
            </div>
          </div>
        )}

        {/* Selected tags preview */}
        {selectedTags.size > 0 && (
          <div>
            <p className="text-xs text-bambu-gray mb-2">
              {mode === 'add' ? t('archives.batchTag.tagsToAdd') : t('archives.batchTag.tagsToRemove')}
            </p>
            <div className="flex flex-wrap gap-2">
              {Array.from(selectedTags).map((tag) => (
                <span
                  key={tag}
                  className={`px-2 py-1 rounded text-sm flex items-center gap-1 ${
                    mode === 'add' ? 'bg-green-100 dark:bg-green-500/20 text-green-700 dark:text-green-400' : 'bg-red-100 dark:bg-red-500/20 text-red-700 dark:text-red-400'
                  }`}
                >
                  {tag}
                  <button onClick={() => toggleTag(tag)} className="hover:opacity-70" aria-label={t('archives.batchTag.unselectTag')} data-hint={t('archives.batchTag.unselectTag')}>
                    <X className="w-3 h-3" />
                  </button>
                </span>
              ))}
            </div>
          </div>
        )}
      </div>

      {/* Footer */}
      <div className="flex gap-3 p-4 border-t border-bambu-dark-tertiary">
        <Button variant="secondary" onClick={onClose} className="flex-1">
          {t('common.cancel')}
        </Button>
        <Button
          onClick={() => batchTagMutation.mutate()}
          disabled={selectedTags.size === 0 || batchTagMutation.isPending}
          className="flex-1"
        >
          {batchTagMutation.isPending ? (
            <>
              <Loader2 className="w-4 h-4 animate-spin" />
              {t('archives.batchTag.processing')}
            </>
          ) : (
            <>
              <Tag className="w-4 h-4" />
              {mode === 'add' ? t('archives.batchTag.addTags') : t('archives.batchTag.removeTags')}
            </>
          )}
        </Button>
      </div>
    </Modal>
  );
}
