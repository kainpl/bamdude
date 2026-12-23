import type { TFunction } from 'i18next';

/**
 * What a background dispatch is doing, in the reader's language: the server names each step by its code
 * (`MESSAGE_*` in services/background_dispatch.py). A code this build does not know, and a failure – which
 * has none and comes translated from the server – show the server's own sentence.
 */
export function dispatchMessage(code: string | null | undefined, message: string | undefined, t: TFunction) {
  switch (code) {
    case 'handed_over':
      return t('backgroundDispatch.messages.handedOver');
    case 'preparing_dispatch':
      return t('backgroundDispatch.messages.preparingDispatch');
    case 'creating_archive':
      return t('backgroundDispatch.messages.creatingArchive');
    case 'preparing_print':
      return t('backgroundDispatch.messages.preparingPrint');
    case 'file_on_printer':
      return t('backgroundDispatch.messages.fileOnPrinter');
    case 'uploading':
      return t('backgroundDispatch.messages.uploading');
    case 'preheating':
      return t('backgroundDispatch.messages.preheating');
    case 'swap_start_macro':
      return t('backgroundDispatch.messages.swapStartMacro');
    case 'waiting_filament_slot':
      return t('backgroundDispatch.messages.waitingFilamentSlot');
    case 'starting_print':
      return t('backgroundDispatch.messages.startingPrint');
    case 'start_sent':
      return t('backgroundDispatch.messages.startSent');
    case 'awaiting_acknowledgement':
      return t('backgroundDispatch.messages.awaitingAcknowledgement');
    case 'cancelling':
      return t('backgroundDispatch.messages.cancelling');
    case 'cancelled':
      return t('backgroundDispatch.messages.cancelled');
    case 'complete':
      return t('backgroundDispatch.messages.complete');
    case 'outcome_unknown':
      return t('backgroundDispatch.messages.outcomeUnknown');
    case 'plate_not_cleared':
      return t('backgroundDispatch.messages.plateNotCleared');
    default:
      return message;
  }
}
