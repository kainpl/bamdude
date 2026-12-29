import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { resolveEngine } from '../../lib/sliceEngines';
import { useTranslation } from 'react-i18next';
import { api } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import type { AppSettings, AppSettingsUpdate, SecretAction } from '../../api/client';
import { useToast } from '../../contexts/ToastContext';
import { useState, useEffect, useRef, useCallback } from 'react';
import { ADMIN_SETTING_FIELDS } from '../../lib/adminSettings';
import { adoptUntouchedServerChanges } from '../../utils/settingsReconcile';
import { dropUntouchedLoads } from '../../components/settings/staggerLoadRules';
import { invalidateOrderViews, invalidateQueueViews } from '../../utils/queryInvalidation';

/** What decides which slicer slices, where it runs and which presets it gives. */
const SLICER_KEYS = [
  'preferred_slicer', 'use_slicer_api', 'slicer_source_orcaslicer', 'slicer_source_bambu_studio',
  'orcaslicer_api_url', 'bambu_studio_api_url',
] as const;

export function useSettingsDraftController() {
  const queryClient = useQueryClient();
  const { t } = useTranslation();
  const { showToast } = useToast();
  const { isAdmin, hasPermission } = useAuth();

  const [localSettings, setLocalSettings] = useState<AppSettings | null>(null);
  // What the reader chose for each stored secret (keep, replace, clear). It travels
  // with the typed values in localSettings, so it outlives a visit to another page
  // of the tree just as they do.
  const [secretActions, setSecretActions] = useState<Record<string, SecretAction>>({});

  const { data: settings, isLoading } = useQuery({
    queryKey: ['settings'],
    queryFn: api.getSettings,
  });

  // Ref for debounce timeout
  const saveTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const isSavingRef = useRef(false);
  const isInitialLoadRef = useRef(true);

  // #2716: the last server snapshot this page reconciled with. It is what makes
  // "did the user edit this field?" a well-defined question — a field where
  // localSettings still equals the baseline has not been touched since that
  // reconcile, so a newer server value can be adopted instead of the page's
  // stale copy being written back over it.
  //
  // Before this, the debounced save diffed against the LIVE ['settings'] cache,
  // which made a value changed on the server — another tab, another admin, a
  // backup restore, our own log-retention writer, a refetch driven by any of the
  // other observers of that key — indistinguishable from a local edit. The page
  // then reverted it a few hundred ms later. No interaction was required: the
  // query carries a 60 s staleTime and refetchOnWindowFocus, so returning to the
  // tab was enough.
  const serverBaselineRef = useRef<typeof settings | null>(null);

  // Sync local state when settings load
  useEffect(() => {
    if (settings && !localSettings) {
      // Auto-detect external_url from browser if not set
      const settingsWithExternalUrl = {
        ...settings,
        external_url: settings.external_url || (isAdmin ? window.location.origin : settings.external_url),
      };
      // The baseline is the RAW server row, not this adjusted copy: a detected
      // external_url has to read as a local change so it still gets persisted.
      serverBaselineRef.current = settings;
      setLocalSettings(settingsWithExternalUrl);
      // Mark initial load complete after a short delay
      setTimeout(() => {
        isInitialLoadRef.current = false;
      }, 100);
    }
  }, [settings, localSettings, isAdmin]);

  // #2716: reconcile a moved server snapshot into the local copy. A field the
  // user has not touched since the last reconcile takes the server's value; a
  // field they have edited keeps theirs and is saved over it by the debounced
  // effect below — so the newer of the two writes wins either way, instead of
  // the page always winning. Declared before that effect so the baseline has
  // already moved by the time it computes its diff in the same commit.
  useEffect(() => {
    const baseline = serverBaselineRef.current;
    if (!settings || !localSettings || !baseline || settings === baseline) {
      return;
    }
    const adopted = adoptUntouchedServerChanges(baseline, localSettings, settings);
    serverBaselineRef.current = settings;
    if (Object.keys(adopted).length > 0) {
      setLocalSettings(prev => (prev ? { ...prev, ...adopted } : prev));
    }
  }, [settings, localSettings]);

  const updateMutation = useMutation({
    mutationFn: api.updateSettings,
    onSuccess: (data) => {
      const previous = serverBaselineRef.current;
      if (previous && (
        previous.forecast_operator_absence_enabled !== data.forecast_operator_absence_enabled ||
        previous.forecast_operator_absence_start !== data.forecast_operator_absence_start ||
        previous.forecast_operator_absence_end !== data.forecast_operator_absence_end ||
        previous.forecast_operator_timezone !== data.forecast_operator_timezone
      )) {
        // The calendar changes both fleet recipe selection and its ETA. Mark
        // inactive order/queue views stale too, so returning needs no reload.
        invalidateOrderViews(queryClient);
        invalidateQueueViews(queryClient);
      }
      // «Extended maintenance» opens or closes the whole downtime API: what was read
      // (or refused) under the other value is stale.
      if (previous && previous.extended_maintenance_enabled !== data.extended_maintenance_enabled) {
        queryClient.invalidateQueries({ queryKey: ['downtime'] });
      }
      // What was read of the slicers, and the presets they gave, is of the ones before.
      if (previous && SLICER_KEYS.some((key) => previous[key] !== data[key])) {
        queryClient.invalidateQueries({ queryKey: ['slicerHealth'] });
        queryClient.invalidateQueries({ queryKey: ['slicerPresets'] });
      }
      // #2716: the row we just saved becomes the snapshot to diff against. The
      // setQueryData below would normally let the reconcile effect do this, but
      // only if react-query hands back a new object — setting it here means the
      // baseline never lags behind a save regardless.
      serverBaselineRef.current = data;
      queryClient.setQueryData(['settings'], data);
      // The curated copy every non-settings page renders with (dates, times, currency).
      queryClient.invalidateQueries({ queryKey: ['ui-preferences'] });
      // Don't call setLocalSettings(data) here - it would overwrite in-progress
      // user input (e.g. typing a hostname) with the stale saved snapshot,
      // causing the text field to reset mid-typing. Instead, let the useEffect
      // re-compare the updated `settings` with current `localSettings` and
      // debounce-save any remaining differences.
      queryClient.invalidateQueries({ queryKey: ['archiveStats'] });
      // Toggling archive_3mf_retention_enabled / changing days flips the
      // server-side next_run_at calculation in /archives/cleanup/status, but
      // that query polls on its own 60s interval — without this nudge the
      // Last/Next run cards stay frozen on the pre-toggle snapshot for up to
      // a minute after the user enables auto-mode.
      queryClient.invalidateQueries({ queryKey: ['archive-cleanup-status'] });
      queryClient.invalidateQueries({ queryKey: ['archive-cleanup-preview'] });
      // The filament rate prices a product's estimate (WS-13 E1 CL4) — every product's.
      queryClient.invalidateQueries({ queryKey: ['product-estimate'] });
      showToast(t('settings.toast.settingsSaved'), 'success');
    },
    onError: (error: Error) => {
      showToast(`Failed to save: ${error.message}`, 'error');
      // Choosing a price sensor makes the server ask Home Assistant before it saves. A save that
      // failed leaves the page's copy different from the server's, and the debounced effect
      // would send it again — and ask Home Assistant again — for as long as it fails. Put the
      // source back to what the server holds; the draft stays in its fields for another try.
      const baseline = serverBaselineRef.current;
      if (baseline) {
        setLocalSettings(prev => prev && (
          (prev.energy_price_source ?? 'fixed') !== (baseline.energy_price_source ?? 'fixed') ||
          (prev.energy_price_ha_entity ?? '') !== (baseline.energy_price_ha_entity ?? '')
        ) ? {
          ...prev,
          energy_price_source: baseline.energy_price_source ?? 'fixed',
          energy_price_ha_entity: baseline.energy_price_ha_entity ?? '',
        } : prev);
      }
    },
    onSettled: () => {
      // Reset saving flag when mutation completes (success or error)
      isSavingRef.current = false;
    },
  });

  // Debounced auto-save when localSettings change
  useEffect(() => {
    // Skip if initial load or no settings
    const baseline = serverBaselineRef.current;
    if (isInitialLoadRef.current || !localSettings || !settings || !baseline) {
      return;
    }

    // Safety net: skip auto-save entirely when the user lacks settings:update.
    // The actual user feedback (toast + revert) lives in updateSetting below,
    // which runs once per click. Doing it here as well would fire on every
    // React render since the debounced-save effect depends on non-stable refs.
    if (!hasPermission('settings:update')) {
      return;
    }

    // Check if there are actual changes
    const hasChanges =
      baseline.capture_finish_photo !== localSettings.capture_finish_photo ||
      (baseline.camera_light_auto ?? false) !== (localSettings.camera_light_auto ?? false) ||
      (baseline.camera_light_auto_obico ?? false) !== (localSettings.camera_light_auto_obico ?? false) ||
      // ⚠️ Every setting must be listed here or it silently never saves: this
      // is a hand-maintained comparison, and a field missing from it leaves the
      // toggle moving on screen while the debounced save is never triggered.
      // Adding a setting means touching THREE places — the schema, the save
      // payload below, and this list.
      (baseline.delete_timelapse_after_attach ?? false) !== (localSettings.delete_timelapse_after_attach ?? false) ||
      (baseline.archive_3mf_retention_enabled ?? false) !== (localSettings.archive_3mf_retention_enabled ?? false) ||
      (baseline.archive_3mf_retention_days ?? 30) !== (localSettings.archive_3mf_retention_days ?? 30) ||
      baseline.default_filament_cost !== localSettings.default_filament_cost ||
      baseline.currency !== localSettings.currency ||
      (baseline.document_supplier_name ?? '') !== (localSettings.document_supplier_name ?? '') ||
      (baseline.document_supplier_address ?? '') !== (localSettings.document_supplier_address ?? '') ||
      (baseline.document_supplier_phone ?? '') !== (localSettings.document_supplier_phone ?? '') ||
      (baseline.document_supplier_code ?? '') !== (localSettings.document_supplier_code ?? '') ||
      (baseline.document_supplier_iban ?? '') !== (localSettings.document_supplier_iban ?? '') ||
      baseline.energy_cost_per_kwh !== localSettings.energy_cost_per_kwh ||
      (baseline.energy_price_source ?? 'fixed') !== (localSettings.energy_price_source ?? 'fixed') ||
      (baseline.energy_price_ha_entity ?? '') !== (localSettings.energy_price_ha_entity ?? '') ||
      baseline.check_updates !== localSettings.check_updates ||
      (baseline.check_printer_firmware ?? true) !== (localSettings.check_printer_firmware ?? true) ||
      (baseline.include_beta_updates ?? false) !== (localSettings.include_beta_updates ?? false) ||
      (baseline.local_login_enabled ?? true) !== (localSettings.local_login_enabled ?? true) ||
      (baseline.telemetry_enabled ?? true) !== (localSettings.telemetry_enabled ?? true) ||
      (baseline.bed_cooled_threshold ?? 35) !== (localSettings.bed_cooled_threshold ?? 35) ||
      (baseline.pause_warning_minutes ?? 5) !== (localSettings.pause_warning_minutes ?? 5) ||
      (baseline.outcome_reminder_after_minutes ?? 60) !== (localSettings.outcome_reminder_after_minutes ?? 60) ||
      (baseline.plug_stall_reminder_hours ?? 24) !== (localSettings.plug_stall_reminder_hours ?? 24) ||
      (baseline.maintenance_confirm_reset ?? true) !== (localSettings.maintenance_confirm_reset ?? true) ||
      (baseline.extended_maintenance_enabled ?? false) !== (localSettings.extended_maintenance_enabled ?? false) ||
      baseline.ams_humidity_good !== localSettings.ams_humidity_good ||
      baseline.ams_humidity_fair !== localSettings.ams_humidity_fair ||
      baseline.ams_temp_good !== localSettings.ams_temp_good ||
      baseline.ams_temp_fair !== localSettings.ams_temp_fair ||
      (baseline.ams_temp_alarm ?? null) !== (localSettings.ams_temp_alarm ?? null) ||
      baseline.ams_history_retention_days !== localSettings.ams_history_retention_days ||
      // Nullish-fallback so a transient ``undefined`` on either side
      // (stale settings query mid-fetch, fresh install before any
      // user write) doesn't trigger an infinite save loop. Mirrors the
      // ``archive_3mf_retention_days`` pattern above.
      (baseline.log_retention_days ?? 7) !== (localSettings.log_retention_days ?? 7) ||
      (baseline.slow_query_ms ?? 0) !== (localSettings.slow_query_ms ?? 0) ||
      (baseline.slow_request_ms ?? 0) !== (localSettings.slow_request_ms ?? 0) ||
      baseline.disable_filament_warnings !== localSettings.disable_filament_warnings ||
      (baseline.prefer_lowest_filament ?? true) !== (localSettings.prefer_lowest_filament ?? true) ||
      (baseline.runout_zero_point_enabled ?? true) !== (localSettings.runout_zero_point_enabled ?? true) ||
      (baseline.runout_archive_spool_enabled ?? false) !== (localSettings.runout_archive_spool_enabled ?? false) ||
      (baseline.ams_sync_bidirectional ?? true) !== (localSettings.ams_sync_bidirectional ?? true) ||
      (baseline.runout_purge_grams ?? 0) !== (localSettings.runout_purge_grams ?? 0) ||
      (baseline.usage_events_retention_hours ?? 72) !== (localSettings.usage_events_retention_hours ?? 72) ||
      (baseline.queue_drying_enabled ?? false) !== (localSettings.queue_drying_enabled ?? false) ||
      (baseline.queue_shortest_first ?? false) !== (localSettings.queue_shortest_first ?? false) ||
      (baseline.queue_loaded_filament_first ?? false) !== (localSettings.queue_loaded_filament_first ?? false) ||
      (baseline.queue_max_wait_hours === undefined ? 48 : baseline.queue_max_wait_hours) !==
        (localSettings.queue_max_wait_hours === undefined ? 48 : localSettings.queue_max_wait_hours) ||
      (baseline.queue_reread_unidentified_spools ?? false) !== (localSettings.queue_reread_unidentified_spools ?? false) ||
      (baseline.filament_override_inventory ?? false) !== (localSettings.filament_override_inventory ?? false) ||
      (baseline.queue_group_batches ?? true) !== (localSettings.queue_group_batches ?? true) ||
      (baseline.auto_queue_rebalance_models ?? false) !== (localSettings.auto_queue_rebalance_models ?? false) ||
      (baseline.auto_queue_compatible_models ?? false) !== (localSettings.auto_queue_compatible_models ?? false) ||
      (baseline.auto_queue_return_failed ?? false) !== (localSettings.auto_queue_return_failed ?? false) ||
      (baseline.model_dispatch_order ?? 'fewest_hours') !== (localSettings.model_dispatch_order ?? 'fewest_hours') ||
      (baseline.auto_order_for_batches ?? false) !== (localSettings.auto_order_for_batches ?? false) ||
      (baseline.default_force_color_match ?? false) !== (localSettings.default_force_color_match ?? false) ||
      (baseline.queue_drying_block ?? false) !== (localSettings.queue_drying_block ?? false) ||
      (baseline.ambient_drying_enabled ?? false) !== (localSettings.ambient_drying_enabled ?? false) ||
      (baseline.print_drying_enabled ?? false) !== (localSettings.print_drying_enabled ?? false) ||
      (baseline.auto_drying_sustained_minutes ?? 15) !== (localSettings.auto_drying_sustained_minutes ?? 15) ||
      (baseline.drying_presets ?? '') !== (localSettings.drying_presets ?? '') ||
      (baseline.ams_humidity_thresholds ?? '') !== (localSettings.ams_humidity_thresholds ?? '') ||
      (baseline.stagger_enabled ?? false) !== (localSettings.stagger_enabled ?? false) ||
      (baseline.stagger_concurrent ?? 2) !== (localSettings.stagger_concurrent ?? 2) ||
      (baseline.stagger_interval_minutes ?? 5) !== (localSettings.stagger_interval_minutes ?? 5) ||
      (baseline.stagger_wait_for_bed ?? true) !== (localSettings.stagger_wait_for_bed ?? true) ||
      (baseline.stagger_strict_for_direct_dispatch ?? false) !== (localSettings.stagger_strict_for_direct_dispatch ?? false) ||
      (baseline.forecast_upload_seconds ?? 120) !== (localSettings.forecast_upload_seconds ?? 120) ||
      (baseline.forecast_plate_clear_minutes ?? 10) !== (localSettings.forecast_plate_clear_minutes ?? 10) ||
      (baseline.forecast_operator_absence_enabled ?? false) !== (localSettings.forecast_operator_absence_enabled ?? false) ||
      (baseline.forecast_operator_absence_start ?? '23:00') !== (localSettings.forecast_operator_absence_start ?? '23:00') ||
      (baseline.forecast_operator_absence_end ?? '08:00') !== (localSettings.forecast_operator_absence_end ?? '08:00') ||
      baseline.forecast_operator_timezone !== localSettings.forecast_operator_timezone ||
      (baseline.stagger_split_by_tags ?? false) !== (localSettings.stagger_split_by_tags ?? false) ||
      (baseline.stagger_group_tag_ids ?? '[]') !== (localSettings.stagger_group_tag_ids ?? '[]') ||
      (baseline.stagger_tag_limits ?? '{}') !== (localSettings.stagger_tag_limits ?? '{}') ||
      (baseline.stagger_split_by_location ?? false) !== (localSettings.stagger_split_by_location ?? false) ||
      (baseline.stagger_group_location_ids ?? '[]') !== (localSettings.stagger_group_location_ids ?? '[]') ||
      (baseline.stagger_location_limits ?? '{}') !== (localSettings.stagger_location_limits ?? '{}') ||
      (baseline.stagger_default_load ?? 1) !== (localSettings.stagger_default_load ?? 1) ||
      (baseline.stagger_model_loads ?? '{}') !== (localSettings.stagger_model_loads ?? '{}') ||
      (baseline.preheat_enabled ?? false) !== (localSettings.preheat_enabled ?? false) ||
      (baseline.preheat_filament_targets ?? '') !== (localSettings.preheat_filament_targets ?? '') ||
      (baseline.preheat_max_wait_seconds ?? 900) !== (localSettings.preheat_max_wait_seconds ?? 900) ||
      (baseline.preheat_soak_seconds ?? 300) !== (localSettings.preheat_soak_seconds ?? 300) ||
      baseline.per_printer_mapping_expanded !== localSettings.per_printer_mapping_expanded ||
      baseline.order_progress_view !== localSettings.order_progress_view ||
      baseline.queue_printer_view !== localSettings.queue_printer_view ||
      baseline.date_format !== localSettings.date_format ||
      baseline.time_format !== localSettings.time_format ||
      baseline.ftp_retry_enabled !== localSettings.ftp_retry_enabled ||
      baseline.ftp_retry_count !== localSettings.ftp_retry_count ||
      baseline.ftp_retry_delay !== localSettings.ftp_retry_delay ||
      baseline.ftp_timeout !== localSettings.ftp_timeout ||
      baseline.external_url !== localSettings.external_url ||
      baseline.ha_enabled !== localSettings.ha_enabled ||
      Number(baseline.library_disk_warning_gb ?? 5) !== Number(localSettings.library_disk_warning_gb ?? 5) ||
      (baseline.library_all_files_recursive ?? false) !== (localSettings.library_all_files_recursive ?? false) ||
      (baseline.camera_view_mode ?? 'window') !== (localSettings.camera_view_mode ?? 'window') ||
      resolveEngine(baseline.slice_engine) !== resolveEngine(localSettings.slice_engine) ||
      (baseline.preferred_slicer ?? 'bambu_studio') !== (localSettings.preferred_slicer ?? 'bambu_studio') ||
      (baseline.open_in_slicer ?? null) !== (localSettings.open_in_slicer ?? null) ||
      (baseline.use_slicer_api ?? false) !== (localSettings.use_slicer_api ?? false) ||
      (baseline.orcaslicer_api_url ?? '') !== (localSettings.orcaslicer_api_url ?? '') ||
      (baseline.bambu_studio_api_url ?? '') !== (localSettings.bambu_studio_api_url ?? '') ||
      (baseline.slicer_source_orcaslicer ?? 'sidecar') !== (localSettings.slicer_source_orcaslicer ?? 'sidecar') ||
      (baseline.slicer_source_bambu_studio ?? 'sidecar') !== (localSettings.slicer_source_bambu_studio ?? 'sidecar') ||
      (baseline.slicer_stall_timeout_minutes ?? 15) !== (localSettings.slicer_stall_timeout_minutes ?? 15) ||
      (baseline.session_max_hours ?? 720) !== (localSettings.session_max_hours ?? 720) ||
      (baseline.user_notifications_enabled ?? true) !== (localSettings.user_notifications_enabled ?? true) ||
      (baseline.notification_submitter_email_enabled ?? false) !== (localSettings.notification_submitter_email_enabled ?? false);

    if (!hasChanges) {
      return;
    }
    // A demotion or server refresh can leave a restricted local draft behind;
    // it must not keep autosaving empty preference patches on every response.
    if (!isAdmin && !Object.entries(localSettings).some(([key, value]) =>
      !ADMIN_SETTING_FIELDS.has(key) && value !== baseline[key as keyof AppSettings])) return;


    // Don't queue more saves while one is in progress
    if (isSavingRef.current) {
      return;
    }

    // Clear existing timeout
    if (saveTimeoutRef.current) {
      clearTimeout(saveTimeoutRef.current);
    }

    // Set new debounced save (500ms delay)
    saveTimeoutRef.current = setTimeout(() => {
      // Skip if a save is already in progress
      if (isSavingRef.current) {
        return;
      }
      isSavingRef.current = true;
      // Only send the fields we manage on this page (exclude virtual_printer_* which are managed separately)
      const settingsToSave: AppSettingsUpdate = {
        capture_finish_photo: localSettings.capture_finish_photo,
        camera_light_auto: localSettings.camera_light_auto,
        camera_light_auto_obico: localSettings.camera_light_auto_obico,
        delete_timelapse_after_attach: localSettings.delete_timelapse_after_attach,
        archive_3mf_retention_enabled: localSettings.archive_3mf_retention_enabled,
        archive_3mf_retention_days: localSettings.archive_3mf_retention_days,
        default_filament_cost: localSettings.default_filament_cost,
        currency: localSettings.currency,
        document_supplier_name: localSettings.document_supplier_name,
        document_supplier_address: localSettings.document_supplier_address,
        document_supplier_phone: localSettings.document_supplier_phone,
        document_supplier_code: localSettings.document_supplier_code,
        document_supplier_iban: localSettings.document_supplier_iban,
        energy_cost_per_kwh: localSettings.energy_cost_per_kwh,
        energy_price_source: localSettings.energy_price_source ?? 'fixed',
        energy_price_ha_entity: localSettings.energy_price_ha_entity ?? '',
        check_updates: localSettings.check_updates,
        check_printer_firmware: localSettings.check_printer_firmware,
        include_beta_updates: localSettings.include_beta_updates,
        local_login_enabled: localSettings.local_login_enabled,
        telemetry_enabled: localSettings.telemetry_enabled,
        bed_cooled_threshold: localSettings.bed_cooled_threshold,
        pause_warning_minutes: localSettings.pause_warning_minutes,
        outcome_reminder_after_minutes: localSettings.outcome_reminder_after_minutes,
        plug_stall_reminder_hours: localSettings.plug_stall_reminder_hours,
        maintenance_confirm_reset: localSettings.maintenance_confirm_reset,
        extended_maintenance_enabled: localSettings.extended_maintenance_enabled,
        ams_humidity_good: localSettings.ams_humidity_good,
        ams_humidity_fair: localSettings.ams_humidity_fair,
        ams_temp_good: localSettings.ams_temp_good,
        ams_temp_fair: localSettings.ams_temp_fair,
        // An explicit null clears it — omitting the key would keep the old value.
        ams_temp_alarm: localSettings.ams_temp_alarm ?? null,
        ams_history_retention_days: localSettings.ams_history_retention_days,
        log_retention_days: localSettings.log_retention_days,
        slow_query_ms: localSettings.slow_query_ms,
        slow_request_ms: localSettings.slow_request_ms,
        disable_filament_warnings: localSettings.disable_filament_warnings,
        prefer_lowest_filament: localSettings.prefer_lowest_filament,
        runout_zero_point_enabled: localSettings.runout_zero_point_enabled,
        runout_archive_spool_enabled: localSettings.runout_archive_spool_enabled,
        ams_sync_bidirectional: localSettings.ams_sync_bidirectional,
        runout_purge_grams: localSettings.runout_purge_grams,
        usage_events_retention_hours: localSettings.usage_events_retention_hours,
        queue_drying_enabled: localSettings.queue_drying_enabled,
        queue_shortest_first: localSettings.queue_shortest_first,
        queue_loaded_filament_first: localSettings.queue_loaded_filament_first,
        queue_max_wait_hours: localSettings.queue_max_wait_hours,
        queue_reread_unidentified_spools: localSettings.queue_reread_unidentified_spools,
        filament_override_inventory: localSettings.filament_override_inventory,
        queue_group_batches: localSettings.queue_group_batches,
        auto_queue_rebalance_models: localSettings.auto_queue_rebalance_models,
        auto_queue_compatible_models: localSettings.auto_queue_compatible_models,
        auto_queue_return_failed: localSettings.auto_queue_return_failed,
        model_dispatch_order: localSettings.model_dispatch_order,
        auto_order_for_batches: localSettings.auto_order_for_batches,
        default_force_color_match: localSettings.default_force_color_match,
        queue_drying_block: localSettings.queue_drying_block,
        ambient_drying_enabled: localSettings.ambient_drying_enabled,
        print_drying_enabled: localSettings.print_drying_enabled,
        auto_drying_sustained_minutes: localSettings.auto_drying_sustained_minutes,
        drying_presets: localSettings.drying_presets,
        ams_humidity_thresholds: localSettings.ams_humidity_thresholds,
        stagger_enabled: localSettings.stagger_enabled,
        stagger_concurrent: localSettings.stagger_concurrent,
        stagger_interval_minutes: localSettings.stagger_interval_minutes,
        stagger_wait_for_bed: localSettings.stagger_wait_for_bed,
        stagger_strict_for_direct_dispatch: localSettings.stagger_strict_for_direct_dispatch,
        stagger_split_by_tags: localSettings.stagger_split_by_tags,
        stagger_group_tag_ids: localSettings.stagger_group_tag_ids,
        stagger_tag_limits: localSettings.stagger_tag_limits,
        stagger_split_by_location: localSettings.stagger_split_by_location,
        stagger_group_location_ids: localSettings.stagger_group_location_ids,
        stagger_location_limits: localSettings.stagger_location_limits,
        stagger_default_load: localSettings.stagger_default_load,
        stagger_model_loads: localSettings.stagger_model_loads,
        forecast_upload_seconds: localSettings.forecast_upload_seconds,
        forecast_plate_clear_minutes: localSettings.forecast_plate_clear_minutes,
        forecast_operator_absence_enabled: localSettings.forecast_operator_absence_enabled,
        forecast_operator_absence_start: localSettings.forecast_operator_absence_start,
        forecast_operator_absence_end: localSettings.forecast_operator_absence_end,
        forecast_operator_timezone: localSettings.forecast_operator_timezone,
        preheat_enabled: localSettings.preheat_enabled,
        preheat_filament_targets: localSettings.preheat_filament_targets,
        preheat_max_wait_seconds: localSettings.preheat_max_wait_seconds,
        preheat_soak_seconds: localSettings.preheat_soak_seconds,
        per_printer_mapping_expanded: localSettings.per_printer_mapping_expanded,
        order_progress_view: localSettings.order_progress_view,
        queue_printer_view: localSettings.queue_printer_view,
        date_format: localSettings.date_format,
        time_format: localSettings.time_format,
        ftp_retry_enabled: localSettings.ftp_retry_enabled,
        ftp_retry_count: localSettings.ftp_retry_count,
        ftp_retry_delay: localSettings.ftp_retry_delay,
        ftp_timeout: localSettings.ftp_timeout,
        external_url: localSettings.external_url,
        ha_enabled: localSettings.ha_enabled,
        ha_url: localSettings.ha_url,
        ha_token: localSettings.ha_token,
        library_disk_warning_gb: localSettings.library_disk_warning_gb,
        library_all_files_recursive: localSettings.library_all_files_recursive,
        camera_view_mode: localSettings.camera_view_mode,
        slice_engine: localSettings.slice_engine,
        preferred_slicer: localSettings.preferred_slicer,
        open_in_slicer: localSettings.open_in_slicer,
        use_slicer_api: localSettings.use_slicer_api,
        orcaslicer_api_url: localSettings.orcaslicer_api_url,
        bambu_studio_api_url: localSettings.bambu_studio_api_url,
        slicer_source_orcaslicer: localSettings.slicer_source_orcaslicer,
        slicer_source_bambu_studio: localSettings.slicer_source_bambu_studio,
        slicer_stall_timeout_minutes: localSettings.slicer_stall_timeout_minutes,
        session_max_hours: localSettings.session_max_hours,
        user_notifications_enabled: localSettings.user_notifications_enabled,
        notification_submitter_email_enabled: localSettings.notification_submitter_email_enabled,
      };
      // A preference edit must not submit stale/restricted configuration from
      // the full form, even if the user's role changed while it was open.
      if (!isAdmin) {
        for (const key of Object.keys(settingsToSave)) {
          if (ADMIN_SETTING_FIELDS.has(key)) delete (settingsToSave as Record<string, unknown>)[key];
        }
      }
      // Read responses contain presence flags, never reusable credentials.
      // Blank inputs keep by omission; explicit clear/replace carry actions.
      delete settingsToSave.ha_url;
      delete settingsToSave.ha_token;
      // With a Home Assistant sensor as its source the price is the server's last reading:
      // sending the page's copy back would be a manual price, which the server refuses.
      if (settingsToSave.energy_price_source === 'homeassistant') delete settingsToSave.energy_cost_per_kwh;
      dropUntouchedLoads(settingsToSave, baseline);
      updateMutation.mutate(settingsToSave);
    }, 500);

    // Cleanup on unmount or when localSettings changes again
    return () => {
      if (saveTimeoutRef.current) {
        clearTimeout(saveTimeoutRef.current);
      }
    };
  }, [localSettings, settings, updateMutation, hasPermission, isAdmin, showToast, t]);

  const updateSetting = useCallback(<K extends keyof AppSettings>(key: K, value: AppSettings[K]) => {
    // Gate at the point of user interaction (not in the debounced-save
    // effect — that runs on every render and would fire the toast
    // repeatedly). One toast per attempt; no local-state divergence for a
    // read-only delegated user.
    if (!hasPermission('settings:update') || (!isAdmin && ADMIN_SETTING_FIELDS.has(key))) {
      showToast(t('settings.toast.noPermissionUpdate'), 'error');
      return;
    }
    setLocalSettings(prev => prev ? { ...prev, [key]: value } : null);
  }, [hasPermission, isAdmin, showToast, t]);

  return {
    settings, isLoading, localSettings, setLocalSettings, updateSetting, updateMutation, serverBaselineRef,
    secretActions, setSecretActions,
  };
}
