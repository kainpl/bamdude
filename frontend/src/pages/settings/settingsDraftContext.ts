import { createContext, useContext } from 'react';
import type { AppSettings } from '../../api/client';
import type { useSettingsDraftController } from './useSettingsDraftController';

type Controller = ReturnType<typeof useSettingsDraftController>;

/**
 * The page's copy of the settings, which every page of the tree edits and the
 * Settings page saves (debounced, against the last server snapshot). A page is
 * drawn only once the settings have arrived, so here the copy is never null.
 */
export type SettingsDraft = Omit<Controller, 'isLoading' | 'localSettings'> & { localSettings: AppSettings };

export const SettingsDraftContext = createContext<SettingsDraft | null>(null);

export function useSettingsDraft(): SettingsDraft {
  const draft = useContext(SettingsDraftContext);
  if (!draft) throw new Error('useSettingsDraft is used outside the Settings page');
  return draft;
}
