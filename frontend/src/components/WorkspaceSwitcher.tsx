import { useEffect, useState } from 'react';
import { ensureSession } from '../api';

type Board = { id: string; path: string };
type Boards = { active_id: string; workspaces: Board[] };

export default function WorkspaceSwitcher({ onNewProject }: { onNewProject?: () => void } = {}) {
  const [boards, setBoards] = useState<Boards>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    const controller = new AbortController();
    ensureSession().then(() => fetch('/api/workspaces', { signal: controller.signal }))
      .then(async response => {
        if (response.status === 404) return; // Single-project server.
        if (!response.ok) throw new Error('Could not load workspaces');
        const data: Boards = await response.json();
        const selected = new URLSearchParams(location.search).get('workspace');
        setBoards({ ...data, active_id: selected ?? data.active_id });
      })
      .catch(reason => { if (!controller.signal.aborted) setError(String(reason)); });
    return () => controller.abort();
  }, []);

  async function switchBoard(id: string) {
    setError('');
    setBusy(true);
    try {
      await ensureSession();
      if (id === 'add') {
        const path = window.prompt('Local project directory')?.trim();
        if (!path) return;
        const added = await fetch('/api/workspaces', {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path }),
        });
        if (!added.ok) throw new Error('Could not add workspace. Check the directory path.');
        id = (await added.json() as Board).id;
      }
      const response = await fetch(`/api/workspaces/${encodeURIComponent(id)}/switch`, { method: 'POST' });
      if (!response.ok) throw new Error('Could not open workspace');
      // Discard prior board state, in-flight requests and the old graph connection.
      const url = new URL(window.location.href);
      url.searchParams.set('workspace', id);
      window.location.assign(url);
    } catch (reason) {
      setError(String(reason));
    } finally {
      setBusy(false);
    }
  }

  if (!boards) {
    return (
      <>
        {error ? <span role="alert">{error}</span> : <>Workspace</>}
        {onNewProject && (
          <button
            type="button"
            className="secondary-button"
            style={{ marginLeft: 8, padding: '3px 8px', fontSize: 11 }}
            onClick={onNewProject}
          >
            + New Project
          </button>
        )}
      </>
    );
  }
  return <>
    <select aria-label="Workspace" value={boards.active_id} disabled={busy}
      style={{ maxWidth: '32vw', color: 'inherit', background: 'inherit' }}
      onChange={event => void switchBoard(event.target.value)}>
      {boards.workspaces.map(board => <option key={board.id} value={board.id}>{board.path}</option>)}
      <option value="add">+ Add workspace…</option>
    </select>
    {onNewProject && (
      <button
        type="button"
        className="secondary-button"
        style={{ marginLeft: 8, padding: '3px 8px', fontSize: 11 }}
        onClick={onNewProject}
      >
        + New Project
      </button>
    )}
    {error && <span role="alert">{error}</span>}
  </>;
}
