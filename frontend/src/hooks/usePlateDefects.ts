import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api } from '../api/client';
import type { PlateAnswerBody, ShelfByHand, WaitingPrint } from '../api/client';
import { useToast } from '../contexts/ToastContext';
import { useAuth } from '../contexts/AuthContext';
import { keepsOrderOnCopy } from '../utils/workshopRights';
import { invalidateQueueViews, invalidateOrderViews } from '../utils/queryInvalidation';

/**
 * The defects counters that ride with a plate answer — one hook for every
 * place that draws «Clear plate» / «Repeat print»: the queue widget's green
 * pair, the printer card's yellow pair (the one the operator sees once the
 * queue has run dry, and the only one on the compact card) and the Queue
 * page's card. The print the gate is about is fetched only while the pair is
 * on screen; the numbers are a starting point pre-filled from it and travel
 * with whichever button is pressed, and only when a counter was touched. An
 * untouched row still names the displayed run/gate, but sends no defects. The row itself
 * is `components/PlateDefectsRow`.
 */
export interface PlateDefects {
  waiting: WaitingPrint | undefined;
  /** The print on the plate can be graded: it completed and made something. */
  gradable: boolean;
  open: boolean;
  toggle: () => void;
  values: Record<number, number>;
  flat: number;
  touched: boolean;
  /** The total the toggle advertises: the operator's numbers once touched, else the server's. */
  shown: number;
  setPart: (id: number, next: number) => void;
  setFlat: (next: number) => void;
  /** The request names the displayed run even when no defect counter was touched. */
  body: () => PlateAnswerBody | undefined;
  /** «Repeat» goes without the held row's order: the caller may not file work under it, or
   *  it is closed (WS-13 E13 R11). The button says so before anything is sent. */
  repeatWithoutOrder: boolean;
  /** `body()` for «Repeat», carrying `without_order` when the repeat goes without the order. */
  repeatBody: () => PlateAnswerBody | undefined;
  /** The run on the plate has been read (or could not be): until then whether «Repeat» keeps
   *  the order is unknown, and the button waits (WS-13 E13 final review). */
  repeatReady: boolean;
  /** Sends one answer — «Clear» or «Repeat» — unless one is already on its way: decided
   *  synchronously, because a double press lands before the mutation says it is pending
   *  (WS-13 E13 V06). `afterAnswer` / `afterFailedAnswer` free it. */
  answer: (send: () => void) => void;
  /** After a successful answer: refresh everything the defects may have moved, close the row. */
  afterAnswer: (left: ShelfByHand) => void;
  /** After a refused answer: the server rolled the defects back, so stop showing what was typed. */
  afterFailedAnswer: () => void;
  /** The viewer may record this print's result (the archive's update right, own or all). */
  canConfirm: boolean;
  /**
   * Records the result now, without answering the plate — what the bot's «No defects» / «Defects…» do:
   * the counters when touched (every defects write marks the print checked, a zero too), else only the
   * «checked, no defects» mark. The plate keeps waiting for Clear / Repeat.
   */
  confirm: () => void;
  confirming: boolean;
  /**
   * The print's result is recorded – by this row, or anywhere else (the print's own mark, read
   * from the server, so a reload keeps it). The row says so instead of asking and offers no
   * counters: a later change goes through the archive.
   */
  confirmed: boolean;
}

export function usePlateDefects(printerId: number, enabled: boolean): PlateDefects {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const { hasPermission } = useAuth();
  const [open, setOpen] = useState(false);
  // The print this row recorded, until the refetch brings the print's own mark: by its id, so
  // the next print on the plate is asked again while the card stays mounted.
  const [recordedFor, setRecordedFor] = useState<number | null>(null);
  const [values, setValues] = useState<Record<number, number>>({});
  const [flat, setFlatState] = useState(0);
  const [touched, setTouched] = useState(false);

  const { data: waiting, isFetched: waitingRead } = useQuery({
    queryKey: ['waiting-print', printerId],
    queryFn: () => api.getWaitingPrint(printerId),
    enabled,
    retry: false,
  });
  useEffect(() => {
    if (waiting && !touched) {
      setValues(Object.fromEntries(waiting.parts.map((p) => [p.id, p.defective])));
      setFlatState(waiting.defective_count);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [waiting]);

  // A calibration print's run is answered «plate clear» only: no defects form (its row takes none).
  const gradable = !!waiting && !waiting.calibration && waiting.status === 'completed' && waiting.quantity > 0;
  // `=== false`: an older server sends no mark, and that reads as «not recorded yet».
  const confirmed = !!waiting && (recordedFor === waiting.archive_id || waiting.outcome_unchecked === false);
  // ⚠️ Branch on whether the print HAS part rows, exactly as `body()` does —
  // never `sum || flat`: zeroing every counter makes the sum 0, and the `||`
  // then fell through to the server-seeded flat count, so the toggle kept
  // advertising the old total while every field read 0.
  const shown = !waiting
    ? 0
    : !touched
      ? waiting.defective_count
      : waiting.parts.length > 0
        ? Object.values(values).reduce((a, n) => a + n, 0)
        : flat;

  const body = (): PlateAnswerBody | undefined => {
    if (!waiting) return undefined;
    const expected_archive_id = waiting.archive_id;
    const expected_gate_token = waiting.gate_token ?? undefined;
    // A recorded result hides the counters, and what is hidden does not travel with the answer.
    if (!touched || confirmed) return { expected_archive_id, expected_gate_token };
    return waiting.parts.length > 0
      ? {
          expected_archive_id,
          expected_gate_token,
          defects: { parts: waiting.parts.map((p) => ({ id: p.id, defective: values[p.id] ?? 0 })) },
        }
      : { expected_archive_id, expected_gate_token, defects: { defective_count: flat } };
  };

  const repeatWithoutOrder =
    !!waiting?.repeat_order_code && !keepsOrderOnCopy(1, hasPermission, waiting.repeat_order_open !== false);
  const repeatBody = (): PlateAnswerBody | undefined => {
    const answer = body();
    return repeatWithoutOrder ? { ...(answer ?? {}), without_order: true } : answer;
  };

  // One question, one answer: the server takes a duplicate as the first answer, but the card
  // would say «printing again» twice, and a «Clear» behind a «Repeat» is refused as stale.
  const answering = useRef(false);
  const answer = (send: () => void) => {
    if (answering.current) return;
    answering.current = true;
    send();
  };

  const sayAlreadyUsed = (count?: number) => {
    if (count) showToast(t('orders.prints.defects.alreadyUsed', { count }), 'warning');
  };

  const afterAnswer = ({ ledger_refused_parts: refused, defects_already_used: used }: ShelfByHand) => {
    answering.current = false;
    invalidateQueueViews(queryClient);
    queryClient.invalidateQueries({ queryKey: ['printerStatus', printerId] });
    queryClient.invalidateQueries({ queryKey: ['waiting-print', printerId] });
    // The shelf may have moved with the defects.
    invalidateOrderViews(queryClient);
    // And so did the archive's defective count: the Archives page's column and
    // the statistics page's «Defects by printer» both read it.
    queryClient.invalidateQueries({ queryKey: ['archives'] });
    queryClient.invalidateQueries({ queryKey: ['archiveStats'] });
    queryClient.invalidateQueries({ queryKey: ['archiveAggregate'] });
    setTouched(false);
    setOpen(false);
    // Reported here because here it can happen — the print on the plate is
    // usually filed under no order, so its defects correct a free-stock credit,
    // and parts already spent cannot come back off the shelf. After the success
    // toast, so the operator reads "saved" first and then "fix the shelf".
    if (refused) showToast(t('queue.defects.ledgerRefused', { count: refused }), 'error');
    sayAlreadyUsed(used);
  };
  const afterFailedAnswer = () => {
    answering.current = false;
    queryClient.invalidateQueries({ queryKey: ['waiting-print', printerId] });
    // Refused: what the page shows is out of date.
    invalidateQueueViews(queryClient);
    queryClient.invalidateQueries({ queryKey: ['printerStatus', printerId] });
  };

  const record = useMutation({
    mutationFn: async (id: number) => {
      if (!waiting) return 0;
      if (!touched) {
        await api.markArchiveOutcomeChecked(id);
        return 0;
      }
      // The archive editor's write: per part with their sum, else the one count.
      if (waiting.parts.length > 0) {
        const parts = waiting.parts.map((p) => ({ id: p.id, defective: values[p.id] ?? 0 }));
        const saved = await api.updateArchive(id, {
          parts_defective: parts,
          defective_count: parts.reduce((sum, p) => sum + p.defective, 0),
        });
        return saved.defects_already_used ?? 0;
      }
      await api.updateArchive(id, { defective_count: flat });
      return 0;
    },
    onSuccess: (alreadyUsed, id) => {
      sayAlreadyUsed(alreadyUsed);
      setRecordedFor(id);
      setTouched(false);
      setOpen(false);
      queryClient.invalidateQueries({ queryKey: ['waiting-print', printerId] });
      queryClient.invalidateQueries({ queryKey: ['archive', id] });
      queryClient.invalidateQueries({ queryKey: ['archives'] });
      queryClient.invalidateQueries({ queryKey: ['archiveStats'] });
      queryClient.invalidateQueries({ queryKey: ['archiveAggregate'] });
      invalidateOrderViews(queryClient);
    },
    onError: (err: Error) => showToast(err.message, 'error'),
  });
  const confirm = () => {
    if (waiting && !record.isPending) record.mutate(waiting.archive_id);
  };

  return {
    waiting,
    repeatReady: !enabled || waitingRead,
    gradable,
    open,
    toggle: () => setOpen((o) => !o),
    values,
    flat,
    touched,
    shown,
    setPart: (id, next) => {
      setValues((prev) => ({ ...prev, [id]: next }));
      setTouched(true);
    },
    setFlat: (next) => {
      setFlatState(next);
      setTouched(true);
    },
    body,
    repeatWithoutOrder,
    repeatBody,
    answer,
    afterAnswer,
    afterFailedAnswer,
    canConfirm: hasPermission('archives:update_all') || hasPermission('archives:update_own'),
    confirm,
    confirming: record.isPending,
    confirmed,
  };
}
