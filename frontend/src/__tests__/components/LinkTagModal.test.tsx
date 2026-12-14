/**
 * Linking a slot's RFID tag to a spool, or moving it from the spool it went
 * to by mistake (upstream #3658). One link-tag call does it.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';
import { render, screen, fireEvent, waitFor } from '../utils';
import { api } from '../../api/client';
import type { InventorySpool, SpoolAssignment } from '../../api/client';
import { LinkTagModal } from '../../components/LinkTagModal';

const TAG_UID = 'AABBCCDD11223344';
const TRAY_UUID = 'AABBCCDDEEFF4011AABBCCDDEEFF0011';
const base = {
  material: 'PETG',
  subtype: 'HF',
  brand: 'Bambu Lab',
  color_name: 'Teal',
  rgba: '179CB0FF',
  label_weight: 1000,
  weight_used: 0,
  note: null,
  tag_uid: null,
  tray_uuid: null,
  tag_type: null,
  data_origin: null,
  archived_at: null,
};
const WRONG = { ...base, id: 61, tag_uid: TAG_UID, tray_uuid: TRAY_UUID, tag_type: 'bambulab', data_origin: 'rfid_linked', weight_used: 61 };
const SPOOLS = [WRONG, { ...base, id: 64 }, { ...base, id: 73, weight_used: 175 }];

afterEach(() => vi.restoreAllMocks());

function serve() {
  const asked: URLSearchParams[] = [];
  server.use(
    http.get('/api/v1/inventory/spools', ({ request }) => {
      asked.push(new URL(request.url).searchParams);
      return HttpResponse.json({ items: SPOOLS, meta: { total: SPOOLS.length, current_page: 1, per_page: SPOOLS.length, last_page: 1 } });
    }),
  );
  const link = vi.spyOn(api, 'linkTagToSpool').mockResolvedValue({} as InventorySpool);
  return { link, asked };
}

describe('LinkTagModal', () => {
  it('moves the tag and the slot, and says the usage stays with the old spool', async () => {
    const { link, asked } = serve();
    const onClose = vi.fn();
    render(
      <LinkTagModal
        target={{
          tag: { tag_uid: TAG_UID, tray_uuid: TRAY_UUID },
          holder: WRONG as unknown as InventorySpool,
          slot: { printerId: 1, amsId: 0, trayId: 2 },
          location: 'X1C • AMS A Slot 3',
          material: 'PETG',
          colorHex: '179CB0FF',
        }}
        onClose={onClose}
      />,
    );

    expect(screen.getByText('Move tag to another spool')).toBeInTheDocument();
    expect(screen.getByText(/already booked to #61 stays with #61/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getAllByRole('radio')).toHaveLength(2));
    // The active spools, every one, through the paged list – not the legacy flat one.
    expect(asked[0].get('archived')).toBe('active');
    expect(asked[0].get('all')).toBe('true');
    // The spool that has the tag is no choice.
    expect(screen.getAllByRole('radio').map((r) => (r as HTMLInputElement).value)).toEqual(['64', '73']);

    fireEvent.click(screen.getAllByRole('radio')[1]);
    fireEvent.click(screen.getByRole('button', { name: 'Move to #73' }));

    await waitFor(() =>
      expect(link).toHaveBeenCalledWith(73, {
        tag_uid: TAG_UID,
        tray_uuid: TRAY_UUID,
        tag_type: 'bambulab',
        data_origin: 'rfid_linked',
        move: true,
        source_spool_id: 61,
        printer_id: 1,
        ams_id: 0,
        tray_id: 2,
      }),
    );
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });

  it('requires a slot choice when the source holds more than one slot', async () => {
    const { link } = serve();
    const assignments = [1, 2].map((id) => ({
      id, printer_id: id, printer_name: 'Printer ' + id, ams_id: 0, tray_id: 0,
    })) as SpoolAssignment[];
    render(<LinkTagModal target={{ holder: WRONG as unknown as InventorySpool, assignments }} onClose={vi.fn()} />);
    fireEvent.click((await screen.findAllByRole('radio'))[0]);
    const confirm = screen.getByRole('button', { name: /Move to #/ });
    expect(confirm).toBeDisabled();
    fireEvent.change(screen.getByRole('combobox'), { target: { value: '2' } });
    fireEvent.click(confirm);
    await waitFor(() => expect(link).toHaveBeenCalledWith(64, expect.objectContaining({ source_spool_id: 61, printer_id: 2 })));
  });

  it("moves a spool's own tag from the spool dialog, without a slot", async () => {
    const { link } = serve();
    const onLinked = vi.fn();
    render(
      <LinkTagModal
        target={{ holder: WRONG as unknown as InventorySpool, material: 'PETG', colorHex: '179CB0FF' }}
        onClose={vi.fn()}
        onLinked={onLinked}
      />,
    );

    await waitFor(() => expect(screen.getAllByRole('radio')).toHaveLength(2));
    fireEvent.click(screen.getAllByRole('radio')[0]);
    fireEvent.click(screen.getByRole('button', { name: 'Move to #64' }));

    await waitFor(() =>
      expect(link).toHaveBeenCalledWith(64, {
        tag_uid: TAG_UID,
        tray_uuid: TRAY_UUID,
        tag_type: 'bambulab',
        data_origin: 'rfid_linked',
        move: true,
        source_spool_id: 61,
      }),
    );
    await waitFor(() => expect(onLinked).toHaveBeenCalled());
  });

  it('links the tag of an unassigned RFID slot without moving anything', async () => {
    const { link } = serve();
    render(
      <LinkTagModal
        target={{
          tag: { tag_uid: TAG_UID, tray_uuid: '0'.repeat(32) },
          slot: { printerId: 1, amsId: 0, trayId: 0 },
          location: 'X1C • AMS A Slot 1',
          material: 'PETG',
          colorHex: '179CB0FF',
        }}
        onClose={vi.fn()}
      />,
    );

    expect(screen.getByText('Link tag to a spool')).toBeInTheDocument();
    expect(screen.queryByText(/stays with/)).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getAllByRole('radio')).toHaveLength(2));
    fireEvent.click(screen.getAllByRole('radio')[0]);
    fireEvent.click(screen.getByRole('button', { name: 'Link to #64' }));

    await waitFor(() =>
      expect(link).toHaveBeenCalledWith(64, {
        tag_uid: TAG_UID,
        tray_uuid: undefined,
        tag_type: 'generic',
        data_origin: 'nfc_link',
        move: undefined,
        source_spool_id: undefined,
        printer_id: 1,
        ams_id: 0,
        tray_id: 0,
      }),
    );
  });

  it('closes on Esc but not on a click outside', async () => {
    serve();
    const onClose = vi.fn();
    render(<LinkTagModal target={{ holder: WRONG as unknown as InventorySpool }} onClose={onClose} />);
    await screen.findAllByRole('radio');

    fireEvent.mouseDown(document.body);
    fireEvent.click(document.body);
    expect(onClose).not.toHaveBeenCalled();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(onClose).toHaveBeenCalled();
  });
});
