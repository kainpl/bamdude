/**
 * A file dropped on a queue section that the library refuses says the server's own sentence – a stopped file
 * service tells the person what to do – and the generic «Upload failed» only when there is no sentence.
 */
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, screen } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { useFileDrop } from '../../components/QueueNew/useFileDrop';

const SENTENCE =
  'The background file service is not running. Try again in a minute; if it still fails, restart BamDude – the Information page shows why.';

function Zone({ onQueued }: { onQueued: () => void }) {
  const { handlers } = useFileDrop({ enabled: true, onQueued });
  return <div {...handlers}>drop here</div>;
}

const drop = () => {
  const dataTransfer = { files: [new File(['PK'], 'part.gcode.3mf')], types: ['Files'] };
  fireEvent.drop(screen.getByText('drop here'), { dataTransfer });
};

describe('useFileDrop – a refused upload', () => {
  it('shows the sentence the server answered with', async () => {
    server.use(
      http.post('/api/v1/library/files', () =>
        HttpResponse.json({ detail: { error: 'library_file_service_unavailable', message: SENTENCE } }, { status: 503 })),
    );
    const onQueued = vi.fn();
    render(<Zone onQueued={onQueued} />);
    drop();
    expect(await screen.findByText(SENTENCE)).toBeInTheDocument();
    expect(screen.queryByText('Upload failed')).toBeNull();
    expect(onQueued).not.toHaveBeenCalled();
  });

  it('says «Upload failed» when the server never answered', async () => {
    server.use(http.post('/api/v1/library/files', () => HttpResponse.error()));
    render(<Zone onQueued={vi.fn()} />);
    drop();
    expect(await screen.findByText('Upload failed')).toBeInTheDocument();
  });
});
