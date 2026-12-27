import React, { FormEvent, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import './style.css';

type Shipment = {
  awb: string;
  reason: string;
  customer_name: string;
  phone: string;
  address: string;
  city: string;
  landmark: string;
  pincode: string;
  status: string;
  conversation_id: string | null;
  conversation_status: string | null;
  voice_status?: string | null;
  resolution: string | null;
};
type Message = { id: string; role: string; text: string; created_at: string };
type TimelineEvent = { id: string; conversation_id: string; kind: string; details: Record<string, unknown>; created_at: string };
type Detail = {
  chat_origin?: string;
  shipment: Shipment;
  conversation: null | {
    id: string;
    language: string;
    state: string;
    status: string;
    resolution: string;
    human_owned: boolean;
    opted_out: boolean;
    messages: Message[];
  };
  timeline: TimelineEvent[];
};
type Metrics = {
  voice_counts?: Record<string, number>;
  total_ndr_shipments: number;
  customers_contacted: number;
  resolved_shipments: number;
  rescued_percentage: number;
  average_resolution_seconds: number | null;
  pending_conversations: number;
  rto_count: number;
  cost_per_rescue?: number | null;
  rescued_count?: number;
};
type PublicConversation = {
  conversation_id: string;
  language: string;
  status: string;
  human_owned: boolean;
  messages: Message[];
  shipment: { awb: string; ndr_reason: string };
};
type AccessRole = 'operator' | 'reviewer' | 'sandbox';

const emptyMetrics: Metrics = {
  total_ndr_shipments: 0, customers_contacted: 0, resolved_shipments: 0,
  rescued_percentage: 0, average_resolution_seconds: null, pending_conversations: 0, rto_count: 0,
};

// Follow new replies only while the reader is at the end of the chat.
function useChatScroll(messages: Message[], ownRole: string) {
  const container = useRef<HTMLDivElement | null>(null);
  const follow = useRef(true);
  const last = messages[messages.length - 1];

  useLayoutEffect(() => {
    const node = container.current;
    if (!node) return;
    function update() {
      if (node?.clientHeight) follow.current = node.scrollHeight - node.scrollTop - node.clientHeight < 48;
    }
    const observer = new ResizeObserver(() => {
      if (follow.current && node.clientHeight) node.scrollTop = node.scrollHeight;
    });
    observer.observe(node);
    node.addEventListener('scroll', update);
    return () => {
      observer.disconnect();
      node.removeEventListener('scroll', update);
    };
  }, []);

  useLayoutEffect(() => {
    const node = container.current;
    if (last?.role === ownRole) follow.current = true;
    if (node && follow.current) node.scrollTop = node.scrollHeight;
  }, [last?.id, last?.role, ownRole]);
  return container;
}

function App() {
  const [token, setToken] = useState('');
  const [role, setRole] = useState<AccessRole>('operator');
  const [error, setError] = useState('');
  const [checking, setChecking] = useState(false);

  async function signIn(event: FormEvent) {
    event.preventDefault();
    if (checking) return;
    const form = event.currentTarget;
    const value = String(new FormData(form).get('token') || '').trim();
    form.reset();
    if (!value) return setError('Enter an access token.');
    setChecking(true);
    setError('');
    try {
      const response = await fetch('/api/ops/session', {
        headers: { Authorization: 'Bearer ' + value }, cache: 'no-store', redirect: 'error',
      });
      const session = await response.json();
      if (response.ok && session.authorized === true) {
        setRole(session.role === 'reviewer' ? 'reviewer' : 'operator');
        setToken(value);
      } else {
        setError('Sign-in failed. Check your access token.');
      }
    } catch {
      setError('Could not verify access. Check the server connection and try again.');
    } finally {
      setChecking(false);
    }
  }

  // Keep the token and all shipment data in memory only. Unmount on sign-out.
  if (token) return <Operations token={token} role={role} signOut={(expired = false) => {
    setToken('');
    setError(expired ? 'Your access is no longer valid. Sign in again.' : '');
  }} />;
  return <main className="access-page">
    <form className="access-card" onSubmit={signIn} autoComplete="off">
      <div className="access-brand"><span className="brand-mark" aria-hidden="true">◈</span>dellivery</div>
      <h1>Dashboard sign-in</h1>
      <p>Use the access token provided for your operations or reviewer account.</p>
      <label htmlFor="ops-token">Access token</label>
      <input id="ops-token" name="token" type="password" autoComplete="off" autoCapitalize="none"
        spellCheck={false} required disabled={checking} />
      {error && <div role="alert">{error}</div>}
      <button className="primary-button" disabled={checking}>{checking ? 'Verifying…' : 'Sign in'}</button>
      <small>Access ends when you sign out or reload this page.</small>
      {window.location.pathname === '/' && <div className="demo-entry">
        <a className="outline-button" href="/demo">Open reviewer demo</a>
        <small>Try both sides of a delivery chat with sample data. No token needed.</small>
      </div>}
    </form>
  </main>;
}

function ReviewerSandbox() {
  const [token, setToken] = useState('');
  const [error, setError] = useState('');
  const started = useRef(false);
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    void (async () => {
      try {
        const response = await fetch('/api/sandbox/session', {
          method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}', redirect: 'error',
        });
        const result = await response.json();
        if (!response.ok || !result.token) throw new Error(result.error || 'Unable to start the demo.');
        setToken(result.token);
      } catch (e) {
        setError('Could not start the reviewer sandbox. Please try again in a few seconds.');
      }
    })();
  }, []);

  function leave(expired = false) {
    if (expired) {
      setError('Your temporary session has ended. Start again with fresh sample shipments.');
      return;
    }
    void fetch('/api/sandbox/end', {
      method: 'POST', headers: {Authorization: 'Bearer ' + token}, keepalive: true, redirect: 'error',
    }).catch(() => {});
    window.location.replace('/');
  }
  if (error || !token) return <main className="access-page">
    <div className="access-card">
      <h1>Reviewer sandbox</h1>
      {error ? <><p role="alert">{error}</p>
        <button className="primary-button" onClick={() => window.location.reload()}>Start again</button>
      </> : <p role="status">Preparing your sample shipments…</p>}
    </div>
  </main>;
  return <Operations token={token} role="sandbox" signOut={leave} />;
}

function OperatorMenu({side, paused, toggle, signOut, updated, role}: {
  side?: boolean; paused: boolean; toggle: () => void; signOut: () => void; updated: string; role: AccessRole;
}) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const id = React.useId();
  useEffect(() => {
    if (!open) return;
    const outside = (event: Event) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    function escape(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        setOpen(false);
        trigger.current?.focus();
      }
    }
    document.addEventListener('pointerdown', outside);
    document.addEventListener('focusin', outside);
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('pointerdown', outside);
      document.removeEventListener('focusin', outside);
      document.removeEventListener('keydown', escape);
    };
  }, [open]);
  return <div ref={root} className={'operator-menu' + (side ? ' side-menu' : '')}>
    <button ref={trigger} className={side ? 'more' : 'avatar top-avatar'}
      aria-expanded={open} aria-controls={id} aria-label={side ? 'More workspace options' : role !== 'operator' ? 'Reviewer options' : 'Operator options'}
      onClick={() => setOpen(!open)}>{side ? '•••' : role !== 'operator' ? 'RV' : 'OP'}</button>
    {open && <div id={id} className="operator-options" role="group" aria-label="Operations session">
      <strong>{role === 'sandbox' ? 'Reviewer sandbox' : role === 'reviewer' ? 'Reviewer access' : 'Operations'}</strong>
      <span>{updated ? 'Queue updated at ' + updated : 'Waiting for queue'}</span>
      <button onClick={() => { toggle(); setOpen(false); trigger.current?.focus(); }}>
        {paused ? 'Resume auto-refresh' : 'Pause auto-refresh'}
      </button>
      <button onClick={signOut}>{role === 'sandbox' ? 'Exit sandbox' : 'Sign out'}</button>
    </div>}
  </div>;
}

function Operations({token, role, signOut}: {token: string; role: AccessRole; signOut: (expired?: boolean) => void}) {
  const readOnly = role === 'reviewer';
  const sandbox = role === 'sandbox';
  const base = sandbox ? '/api/sandbox/ops' : '/api/ops';
  const [customerId, setCustomerId] = useState('');
  const customerDialog = useRef<HTMLDialogElement>(null);
  const [metrics, setMetrics] = useState(emptyMetrics);
  const [shipments, setShipments] = useState<Shipment[]>([]);
  const [selected, setSelected] = useState<string>('');
  const [detail, setDetail] = useState<Detail | null>(null);
  const [search, setSearch] = useState('');
  const [reason, setReason] = useState('');
  const [status, setStatus] = useState('');
  const [resolution, setResolution] = useState('');
  const [voice, setVoice] = useState('');
  const [page, setPage] = useState(1);
  const [total, setTotal] = useState(0);
  const requests = useMemo(() => ({ list: 0, detail: 0 }), []);
  const [draft, setDraft] = useState('');
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [paused, setPaused] = useState(false);
  const [updated, setUpdated] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [toast, setToast] = useState<{ text: string } | null>(null);
  const [overviewOpen, setOverviewOpen] = useState(false);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [panel, setPanel] = useState<'chat' | 'details'>('chat');
  const filterCount = [reason, status, resolution, voice].filter(Boolean).length;
  const voiceCounts = metrics.voice_counts || {};
  const totalCalls = Object.values(voiceCounts).reduce((a, b) => a + b, 0);

  useEffect(() => {
    if (!toast) return;
    const timeout = window.setTimeout(() => setToast(null), 2600);
    return () => window.clearTimeout(timeout);
  }, [toast]);

  const headers = useMemo<Record<string, string>>(() => {
    const value: Record<string, string> = {};
    if (token) value.Authorization = 'Bearer ' + token;
    return value;
  }, [token]);

  async function api<T>(url: string, init: RequestInit = {}): Promise<T> {
    const requestHeaders = new Headers({ 'Content-Type': 'application/json', ...headers });
    new Headers(init.headers).forEach((value, key) => requestHeaders.set(key, value));
    const response = await fetch(url, {
      ...init,
      headers: requestHeaders,
      redirect: 'error',
    });
    if (response.status === 401) signOut(true);
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(body.error || 'The request could not be completed.');
    return body as T;
  }

  async function refreshList() {
    const request = ++requests.list;
    const params = new URLSearchParams({page: String(page)});
    if (resolution) params.set('resolution', resolution);
    if (voice) params.set('voice', voice);
    if (search) params.set('q', search);
    if (reason) params.set('reason', reason);
    if (status) params.set('status', status);
    const [dash, list] = await Promise.all([
      api<Metrics>(base + '/dashboard'),
      api<{ items: Shipment[]; total: number }>(base + '/shipments?' + params.toString()),
    ]);
    if (request !== requests.list) return false;
    setUpdated(new Date().toLocaleTimeString());
    setTotal(list.total);
    setMetrics(dash);
    setShipments(list.items);
    return true;
  }

  async function manualRefresh() {
    setRefreshing(true);
    setError('');
    setToast(null);
    try {
      if (await refreshList()) setToast({ text: 'Queue refreshed at ' + new Date().toLocaleTimeString() });
    } catch (e) {
      setError('Queue refresh failed. ' + (e as Error).message);
    } finally {
      setRefreshing(false);
    }
  }

  const menu = { paused, updated, role, signOut: () => signOut(), toggle: () => {
    setPaused(!paused);
    setToast({ text: paused ? 'Auto-refresh resumed' : 'Auto-refresh paused for this tab' });
  }};

  function closeShipment() {
    setToast(null);
    setPanel('chat');
    requests.detail++;
    setSelected('');
    setDetail(null);
    setDraft('');
  }

  function resetSelection() {
    closeShipment();
    setPage(1);
  }

  function showQueue(next: string) {
    resetSelection();
    setSearch('');
    setReason('');
    setResolution('');
    setVoice('');
    setStatus(next);
  }

  async function openShipment(awb: string) {
    const request = ++requests.detail;
    try {
      const value = await api<Detail>(base + '/shipments/' + encodeURIComponent(awb));
      if (request === requests.detail) setDetail(value);
    } catch (e) {
      setError((e as Error).message);
    }
  }

  useEffect(() => {
    let live = true;
    async function load() {
      setError('');
      try {
        await refreshList();
      } catch (e) {
        if (live) setError((e as Error).message);
      } finally {
        if (live) setLoading(false);
      }
    }
    void load();
    if (paused) return () => { live = false; };
    const timer = window.setInterval(() => { void load(); }, 20000);
    return () => { live = false; window.clearInterval(timer); };
  }, [search, reason, status, resolution, voice, page, headers, paused]);

  useEffect(() => {
    if (!selected) return;
    void openShipment(selected);
    if (paused) return () => { requests.detail++; };
    const timer = window.setInterval(() => { void openShipment(selected); }, 4000);
    return () => { requests.detail++; window.clearInterval(timer); };
  }, [selected, headers, paused]);

  async function syncTms() {
    setBusy(true);
    setError('');
    try {
      const result = await api<{ fetched: number; conversations_started: number }>(base + '/sync', { method: 'POST', body: '{}' });
      setToast({ text: sandbox ? result.conversations_started
        ? 'Added two sample shipments to the NDR inbox' : 'Sample TMS synced · No new shipments'
        : 'Synced ' + result.fetched + ' TMS records' });
      if (selected) await openShipment(selected);
      await refreshList();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function takeover() {
    if (!detail?.conversation) return;
    setBusy(true);
    try {
      await api(base + '/conversations/' + detail.conversation.id + '/takeover', { method: 'POST', body: '{}' });
      await Promise.all([openShipment(detail.shipment.awb), refreshList()]);
      setToast({ text: 'Conversation assigned to you' });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function resume() {
    if (!detail?.conversation) return;
    setBusy(true);
    try {
      const response = await api<{resolved?: boolean}>(base + '/conversations/' + detail.conversation.id + '/resume', { method: 'POST', body: '{}' });
      await Promise.all([openShipment(detail.shipment.awb), refreshList()]);
      setToast({ text: response.resolved ? 'TMS update verified. Conversation resolved.' : 'AI handling resumed' });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function sendOperatorMessage(event: FormEvent) {
    event.preventDefault();
    if (!detail?.conversation || !draft.trim()) return;
    setBusy(true);
    try {
      await api(base + '/conversations/' + detail.conversation.id + '/messages', {
        method: 'POST', body: JSON.stringify({ text: draft.trim() }),
      });
      setDraft('');
      await Promise.all([openShipment(detail.shipment.awb), refreshList()]);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className={'app-shell' + (selected ? ' has-selection' : '')}>
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark"><span>◈</span></div>
          <div><strong>dellivery</strong><small>rescue console</small></div>
        </div>
        <div className="workspace-label">WORKSPACE</div>
        <nav>
          {[['', 'NDR inbox', '▦'], ['resolved', 'Resolutions', '✓'], ['needs_action', 'Team queue', '◷']].map(([value, label, icon]) =>
            <button key={label} className={'nav-item ' + (status === value ? 'active' : 'muted')} aria-current={status === value ? 'page' : undefined} disabled={busy} onClick={() => showQueue(value)} title={label}>
              <span className="nav-icon">{icon}</span>{label}
            </button>)}
        </nav>
        <div className="sidebar-bottom">
          <div className="side-status"><span className="live-dot" /> {metrics.pending_conversations} pending</div>
          <div className="operator">
            <div className="avatar">{role === 'operator' ? 'OP' : 'RV'}</div>
            <div><strong>{role === 'operator' ? 'Operations' : 'Reviewer'}</strong><small>{sandbox ? 'Sandbox' : readOnly ? 'Read-only access' : 'Rescue desk'}</small></div>
            <OperatorMenu {...menu} side />
          </div>
        </div>
      </aside>

      <main className="main-area">
        <header className="topbar">
          <div className="breadcrumb"><span>Operations</span><b>/</b><strong>NDR rescue</strong></div>
          <div className="top-actions">
            <span className="sync-state"><span className={'live-dot' + (paused || error ? ' inactive' : '')} /> {error ? "Check connection" : loading ? "Connecting" : paused ? "Paused" : "Auto-refresh"}</span>
            <OperatorMenu {...menu} />
          </div>
        </header>
        <section className="page-content">
          <div className={'page-heading' + (sandbox ? ' sandbox-heading' : '')}>
            <div>
              <h1>{sandbox ? 'Reviewer sandbox' : 'Failed deliveries'}</h1>
              {sandbox ? <small>Sample shipments only · No real calls or deliveries</small>
                : !readOnly && <p>Resolve NDRs before they become returns to origin.</p>}
            </div>
            {readOnly && <div className="sandbox-actions"><span className="reviewer-badge">Synthetic reviewer demo · read only</span>
              <a href="/demo">Try interactive sandbox</a></div>}
            {!readOnly && <div className="sandbox-actions">
              {sandbox && <button className="outline-button" disabled={busy} onClick={() => {
                if (!window.confirm('Reset this sandbox? Your sample conversations will be cleared.')) return;
                setBusy(true);
                void api('/api/sandbox/end', {method: 'POST'}).then(() => window.location.reload())
                  .catch(e => { setBusy(false); setError(e.message); });
              }}>Reset demo</button>}
              <button className="primary-button" disabled={busy} onClick={() => void syncTms()}>
                <span className="button-icon">↻</span>{busy ? 'Working…' : sandbox ? 'Sync sample TMS' : 'Sync TMS'}
              </button>
            </div>}
          </div>

          <button className="overview-toggle" aria-expanded={overviewOpen} aria-controls="metrics" onClick={() => setOverviewOpen(!overviewOpen)}>
            <strong>Overview</strong><span>{metrics.pending_conversations} pending</span>
            <span aria-hidden="true">{overviewOpen ? '−' : '+'}</span>
          </button>
          <div id="metrics" className={'metric-grid' + (overviewOpen ? ' expanded' : '')}>
            <Metric label="NDR shipments" value={metrics.total_ndr_shipments} foot="Total shipments" icon="▦" tone="blue" />
            <Metric label="Contacted" value={metrics.customers_contacted} foot="Customers contacted" icon="◌" tone="violet" />
            <Metric label="Resolved" value={metrics.resolved_shipments} foot="TMS confirmed" icon="✓" tone="green" />
            <Metric label="Rescued rate" value={metrics.rescued_percentage.toFixed(1) + '%'} foot={(metrics.rescued_count || 0) + ' delivered' + (metrics.cost_per_rescue == null ? '' : ' · ₹' + metrics.cost_per_rescue.toFixed(2) + ' each')} icon="↗" tone="orange" />
            <Metric label="Avg. resolution" value={metrics.average_resolution_seconds == null ? '—' : formatDuration(metrics.average_resolution_seconds)} foot="Completed chats" icon="◷" tone="slate" />
            <Metric label="RTO confirmed" value={metrics.rto_count} foot="Recorded in TMS" icon="↩" tone="red" />
          </div>

          {error && <div className="error-banner" role="alert"><span>!</span>{error}<button aria-label="Dismiss error" onClick={() => setError('')}>×</button></div>}
          {toast && <div className="toast" role="status">{toast.text}<button aria-label="Dismiss notification" onClick={() => setToast(null)}>×</button></div>}

          <section className={'workbench viewing-' + panel}>
            {selected && <div className="panel-switch">
              <button className="back-button" disabled={busy} onClick={closeShipment}>← Queue</button>
              <button aria-pressed={panel === 'chat'} onClick={() => setPanel('chat')}>Chat</button>
              <button aria-pressed={panel === 'details'} onClick={() => setPanel('details')}>Details</button>
            </div>}
            <div className="list-panel">
              <div className="panel-heading">
                <div><h2>NDR queue</h2><span className="subtle" aria-live="polite">
                  {refreshing ? 'Refreshing…' : paused ? total + ' matches · Paused' : total + (total === 1 ? ' matching shipment' : ' matching shipments')}
                </span></div>
                <button className="voice-toggle" aria-pressed={!!voice} title="Show shipments with voice activity"
                  onClick={() => { resetSelection(); setVoice(voice ? '' : 'any'); }}>
                  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true"><path d="M3 4q0-1 2-1h4l2 5-3 3q2 4 6 6l3-3 5 2v4q0 2-2 2C10 21 3 14 3 4Z"/></svg>
                  Calls {totalCalls}
                </button>
                <button className="icon-button queue-refresh" aria-label="Refresh queue" aria-busy={refreshing}
                  title={updated ? 'Refresh queue · Last updated ' + updated : 'Refresh queue'}
                  disabled={refreshing || busy} onClick={() => void manualRefresh()}>
                  {refreshing ? <span className="spinner" /> : '↻'}
                </button>
              </div>
              <div className="filters">
                <label className="search-box">
                  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true"><circle cx="10" cy="10" r="7"/><path d="m15 15 6 6"/></svg>
                  <input type="search" aria-label="Search AWB or customer" value={search} disabled={readOnly} onChange={e => { resetSelection(); setSearch(e.target.value); }} placeholder={readOnly ? 'Search disabled for reviewers' : 'AWB or customer'} />
                </label>
                <button className="outline-button" aria-expanded={filtersOpen} aria-controls="filter-fields" onClick={() => setFiltersOpen(!filtersOpen)}>
                  Filters{filterCount > 0 && ' (' + filterCount + ')'} {filtersOpen ? '−' : '+'}
                </button>
              </div>
              <div id="filter-fields" className="filter-fields" hidden={!filtersOpen}>
                <select value={voice} aria-label="Filter by voice call status" onChange={e => { resetSelection(); setVoice(e.target.value); }}>
                  <option value="">All shipments</option>
                  <option value="any">Any voice activity ({totalCalls})</option>
                  {Object.entries(voiceLabels).map(([key, label]) => (
                    <option key={key} value={key}>{label} ({voiceCounts[key] || 0})</option>
                  ))}
                </select>
                <select value={reason} onChange={e => { resetSelection(); setReason(e.target.value); }} aria-label="Filter by NDR reason">
                  <option value="">All reasons</option>
                  <option value="NOT_REACHABLE">Customer unavailable</option>
                  <option value="address">Address issue</option>
                  <option value="refus">Refused</option>
                  <option value="COD_NOT_READY">Cash unavailable</option>
                  <option value="FUTURE_DELIVERY">Future delivery</option>
                </select>
                <select value={status} onChange={e => { resetSelection(); setStatus(e.target.value); }} aria-label="Filter by status">
                  <option value="">All statuses</option>
                  <option value="pending">Pending</option>
                  <option value="resolved">Resolved</option>
                  <option value="needs_action">Needs review</option>
                  <option value="closed">Closed</option>
                </select>
                <select value={resolution} aria-label="Filter by resolution" onChange={e => { resetSelection(); setResolution(e.target.value); }}>
                  <option value="">All outcomes</option>
                  <option value="reattempt_scheduled">Re-attempt scheduled</option>
                  <option value="address_updated">Address updated</option>
                  <option value="prepaid_updated">Payment link requested</option>
                  <option value="rto_confirmed">Return confirmed</option>
                  <option value="opted_out">Opted out</option>
                </select>
              </div>
              <div className="pager">
                <button disabled={page === 1 || busy} onClick={() => { resetSelection(); setPage(page - 1); }}>Previous</button>
                <span>{page} / {Math.max(1, Math.ceil(total / 50))}</span>
                <button disabled={page * 50 >= total || busy} onClick={() => { resetSelection(); setPage(page + 1); }}>Next</button>
              </div>
              <div className="shipment-list" key={page}>
                {loading ? <div className="loading-line"><span className="spinner" /> Loading shipments</div> :
                  shipments.length ? shipments.map(item => (
                    <button key={item.awb} className={'shipment-row ' + (selected === item.awb ? 'selected' : '')} disabled={busy} onClick={() => { if (selected !== item.awb) { closeShipment(); setSelected(item.awb); } }}>
                      <div className="row-top"><strong>{item.customer_name || 'Customer'}</strong><StatusPill value={item.conversation_status || item.status} /></div>
                      <div className="row-reason">{prettyReason(item.reason)}</div>
                      {item.voice_status && <div className={'voice-label ' + voiceTone(item.voice_status)}>Call · {voiceLabel(item.voice_status)}</div>}
                      <div className="row-meta"><span>AWB {item.awb}</span><span>{item.pincode || 'Pincode unavailable'}</span></div>
                    </button>
                  )) : search || reason || status || resolution || voice ? <div className="empty-state">{voice ? 'No matching voice calls' : 'No matching shipments'} <button className="outline-button" onClick={() => showQueue('')}>Clear filters</button></div> : readOnly ? <div className="empty-state"><h3>Demo unavailable</h3><p>Refresh the queue to reload the sample shipments.</p></div> : <EmptyQueue onSync={() => void syncTms()} />}
              </div>
            </div>

            <div className="conversation-panel">
              {detail ? <Conversation
                detail={detail}
                readOnly={readOnly}
                onCustomer={sandbox ? (id: string) => {
                  setCustomerId(id);
                  customerDialog.current?.showModal();
                } : undefined}
                draft={draft}
                setDraft={setDraft}
                onTakeover={() => void takeover()}
                onResume={() => void resume()}
                onSend={sendOperatorMessage}
                busy={busy}
              /> : selected ? <div className="loading-line" role="status">Loading conversation…</div> : <div className="blank-detail"><div className="blank-symbol">◌</div>
                {sandbox ? <><h3>Try both sides of a chat</h3>
                  <p>Take over a sample delivery, reply as the operator, then open customer chat to answer. Resume AI to let the agent take over.</p>
                  <button className="primary-button" onClick={() => { showQueue(''); setSelected('DEMO-1001'); }}>Open DEMO-1001</button>
                </> : <><h3>Select a shipment</h3><p>Choose an NDR from the queue to view its conversation and timeline.</p></>}
              </div>}
            </div>

            <aside className="detail-panel">
              {detail ? <ShipmentSummary detail={detail} /> : <div className="summary-placeholder">{selected ? 'Loading details…' : 'Shipment details appear here'}</div>}
            </aside>
          </section>
        </section>
      </main>
      {sandbox && <dialog ref={customerDialog} className="sandbox-dialog" aria-label="Sample customer chat" onClose={() => {
        setCustomerId('');
        if (selected) void openShipment(selected);
        void refreshList().catch(e => setError(e.message));
      }}>
        <div className="sandbox-dialog-bar"><strong>Customer view</strong>
          <button className="outline-button" onClick={() => customerDialog.current?.close()}>Back to console</button>
        </div>
        {customerId && <CustomerChat conversationId={customerId} sandboxToken={token} />}
      </dialog>}
    </div>
  );
}

function Metric({ label, value, foot, icon, tone }: { label: string; value: string | number; foot: string; icon: string; tone: string }) {
  return <div className="metric-card">
    <div className={'metric-icon ' + tone}>{icon}</div>
    <div className="metric-label">{label}</div>
    <div className="metric-value">{value}</div>
    <div className="metric-foot">{foot}</div>
  </div>;
}

function StatusPill({ value }: { value: string }) {
  const label = (value || 'NDR').replace(/_/g, ' ');
  const tone = /resolved|delivered/.test(label) ? 'success' : /needs|unknown/.test(label) ? 'warning' : /closed|rto/.test(label) ? 'danger' : 'neutral';
  return <span className={'status-pill ' + tone}><i />{label}</span>;
}

function EmptyQueue({ onSync }: { onSync: () => void }) {
  return <div className="empty-state">
    <div className="empty-art"><span>▤</span><i>✦</i></div>
    <h3>Your queue is clear</h3>
    <p>Sync the TMS to load failed deliveries and start customer conversations.</p>
    <button className="outline-button" onClick={onSync}>Sync shipments</button>
  </div>;
}

function shareOrigin(configured?: string) {
  if (!configured) return window.location.origin;
  try {
    const url = new URL(configured);
    if (url.protocol === 'https:' && !url.username && !url.password && !url.search && !url.hash
        && url.pathname === '/') return url.origin;
  } catch { /* Report invalid configuration rather than sharing the wrong origin. */ }
  return '';
}

function ChatLink({id, origin, awb}: {id: string; origin?: string; awb: string}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const field = useRef<HTMLInputElement>(null);
  const [feedback, setFeedback] = useState('');
  const path = '/chat/' + encodeURIComponent(id);
  const base = shareOrigin(origin);
  const url = base ? base + path : '';
  const local = base && /^(localhost|.*\.localhost|127\..*|0\.0\.0\.0|\[::1\])$/i.test(new URL(base).hostname);

  function selectLink() {
    field.current?.focus();
    field.current?.select();
  }
  async function copy() {
    try {
      await navigator.clipboard.writeText(url);
      setFeedback('Chat link copied');
    } catch {
      selectLink();
      setFeedback('Select Copy on your device or press Ctrl+C to copy the selected link.');
    }
  }
  async function share() {
    try {
      await navigator.share({title: 'Dellivery delivery chat', url});
      setFeedback('Link passed to your share app');
    } catch (e) {
      if ((e as Error).name !== 'AbortError') setFeedback('Sharing unavailable. Copy the link instead.');
    }
  }
  return <>
    <button className="outline-button compact" onClick={() => window.open(path, '_blank', 'noopener,noreferrer')}>Open chat</button>
    <button className="outline-button compact" aria-haspopup="dialog"
      onClick={() => { setFeedback(''); dialog.current?.showModal(); }}>Chat link</button>
    <dialog ref={dialog} className="link-dialog" aria-labelledby="link-title"
      onClick={e => { if (e.target === dialog.current) dialog.current?.close(); }}>
      <div className="link-content">
        <div className="link-header"><h2 id="link-title">Customer chat link</h2>
          <button className="icon-button" aria-label="Close link dialog" onClick={() => dialog.current?.close()}>×</button>
        </div>
        <strong>AWB {awb}</strong>
        {url ? <>
          <p>Anyone with this link can read and reply to this chat. Share it only with the intended customer.</p>
          <input ref={field} readOnly aria-label="Private chat URL" value={url} onFocus={selectLink} onClick={selectLink} />
          {local && <p className="local-warning">This link only works on this computer. Configure a public HTTPS address before sending it to a customer.</p>}
          <div className="link-actions">
            <button className="primary-button" onClick={() => void copy()}>Copy link</button>
            {!local && typeof navigator.share === 'function' &&
              <button className="outline-button" onClick={() => void share()}>Share…</button>}
          </div>
          <div role="status">{feedback}</div>
        </> : <p role="alert">Check PUBLIC_CHAT_BASE_URL. Use an HTTPS origin without a path or credentials.</p>}
      </div>
    </dialog>
  </>;
}

function Conversation({ detail, readOnly, draft, setDraft, onTakeover, onResume, onSend, busy, onCustomer }: {
  onCustomer?: (id: string) => void;
  detail: Detail; readOnly: boolean; draft: string; setDraft: (value: string) => void; onTakeover: () => void; onResume: () => void;
  onSend: (event: FormEvent) => void; busy: boolean;
}) {
  const conversation = detail.conversation;
  const messages = conversation?.messages || [];
  const chatRef = useChatScroll(messages, 'operator');
  return <div className="conversation-wrap">
    <div className="conversation-header">
      <div className="chat-person">
        <div className="avatar customer-avatar">{initials(detail.shipment.customer_name)}</div>
        <div><strong>{detail.shipment.customer_name || 'Customer'}</strong><small>AWB {detail.shipment.awb} · {conversation?.language?.toUpperCase() || 'No conversation'}</small></div>
      </div>
      {conversation && <div className="control-actions">
        <StatusPill value={conversation.status} />
        {onCustomer ? <button className="primary-button compact" disabled={busy} onClick={() => onCustomer(conversation.id)}>Customer chat</button>
          : !readOnly && <ChatLink key={conversation.id} id={conversation.id} origin={detail.chat_origin} awb={detail.shipment.awb} />}
        {!readOnly && !conversation.opted_out && !["resolved", "closed"].includes(conversation.status) && (conversation.human_owned
          ? <button className="outline-button compact" disabled={busy} onClick={onResume}>Resume AI</button>
          : <button className="outline-button compact" disabled={busy} onClick={onTakeover}>Take over</button>)}
      </div>}
    </div>
    <div className="chat-body" ref={chatRef} role="log" aria-label="Conversation">
      {messages.length ? messages.map(message => (
        <div key={message.id} className={'message-line ' + (message.role === 'customer' ? 'customer-line' : 'agent-line')}>
          {message.role !== 'customer' && <div className="mini-avatar">{message.role === 'operator' ? 'OP' : 'AI'}</div>}
          <div className={'bubble ' + (message.role === 'customer' ? 'customer-bubble' : 'agent-bubble')}>
            {message.text}<time dateTime={message.created_at}>{formatClock(message.created_at)}</time>
          </div>
          {message.role === 'customer' && <div className="mini-avatar customer-mini">CU</div>}
        </div>
      )) : <div className="empty-chat"><div>◌</div><h3>No conversation yet</h3><p>Start from the evaluation endpoint or sync an NDR from the TMS.</p></div>}
    </div>
    {!readOnly && conversation?.human_owned && !conversation.opted_out && <form className="composer" onSubmit={onSend}>
      <input value={draft} onChange={e => setDraft(e.target.value)} aria-label="Reply to customer" placeholder="Write a reply…" />
      <button className="send-button" disabled={busy || !draft.trim()} aria-label="Send message">➤</button>
      <span className="composer-hint">You have control · AI paused</span>
    </form>}
    {onCustomer && conversation && <div className="sandbox-tip">
      {conversation.opted_out ? 'Customer opted out. Reset the demo to start over.' :
        conversation.status === 'resolved' ? 'Sample outcome recorded. Check the timeline or sync to refresh delivery status.' :
        conversation.status === 'closed' ? 'Chat closed. Try another shipment or reset the demo.' :
        conversation.human_owned ? 'Open Customer chat to see your reply, then resume AI to automate the next turn.' :
        'Open Customer chat to try the agent, or take over to send a manual reply.'}
    </div>}
    <details className="timeline">
      <summary>Shipment timeline <span>({detail.timeline.length})</span></summary>
      <div className="timeline-list">
        {detail.timeline.length ? [...detail.timeline].reverse().map(event => (
          <div className="timeline-item" key={event.id}>
            <span className={'timeline-dot ' + eventTone(event.kind)} />
            <div><strong>{eventTitle(event.kind)}</strong>
              {typeof event.details.due_at === 'string' && <small>Scheduled for {new Date(event.details.due_at).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', dateStyle: 'medium', timeStyle: 'short' })} IST</small>}
              {event.kind.startsWith('voice_call_') ? <small>{voiceEventText(event)}</small> :
                <small>{[event.details.intent, event.details.source, event.details.action, event.details.resolution, event.details.date, event.details.slot, event.details.code, event.details.status].filter(Boolean).map(String).join(' · ')}</small>}
              <small>{formatClock(event.created_at)}</small></div>
          </div>
        )) : <p className="timeline-empty">No events recorded yet.</p>}
      </div>
    </details>
  </div>;
}

function CustomerChat({ conversationId, sandboxToken }: { conversationId: string; sandboxToken?: string }) {
  const url = (sandboxToken ? '/api/sandbox/chat/' : '/api/chat/') + 'conversations/' + encodeURIComponent(conversationId);
  const auth: Record<string,string> = sandboxToken ? {Authorization: 'Bearer ' + sandboxToken} : {};
  const saturday = sandboxToken && new Intl.DateTimeFormat('en-US', {
    timeZone: 'Asia/Kolkata', weekday: 'short',
  }).format(new Date()) === 'Sat';
  const [conversation, setConversation] = useState<PublicConversation | null>(null);
  const [draft, setDraft] = useState('');
  const [loading, setLoading] = useState(true);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState('');

  const chatRef = useChatScroll(conversation?.messages || [], 'customer');

  async function load() {
    try {
      const response = await fetch(url, {headers: auth, redirect: 'error'});
      const body = await response.json();
      if (!response.ok) throw new Error(body.error || 'Conversation not available.');
      setConversation(body as PublicConversation);
      setError('');
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }
  useEffect(() => {
    void load();
    const timer = window.setInterval(() => { void load(); }, 4000);
    return () => window.clearInterval(timer);
  }, [conversationId]);

  async function send(event: FormEvent) {
    event.preventDefault();
    if (!draft.trim() || sending) return;
    setSending(true);
    try {
      const response = await fetch(url + '/messages', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...auth },
        redirect: 'error',
        body: JSON.stringify({ text: draft.trim() }),
      });
      const body = await response.json();
      if (!response.ok) throw new Error(body.error || 'Message could not be sent.');
      setDraft('');
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSending(false);
    }
  }

  return <div className="customer-page">
    <header className="customer-top">
      <div className="brand-mark"><span>◈</span></div>
      <div><strong>dellivery</strong><small>delivery support</small></div>
      <span className="secure-label">● Delivery chat</span>
    </header>
    <main className="customer-card">
      <div className="customer-chat-title">
        <div className="chat-support-icon">◈</div>
        <div><h1>Delivery support</h1><p>We’re here to help resolve your delivery.</p></div>
      </div>
      {conversation && <div className="customer-order">Shipment <strong>{conversation.shipment.awb}</strong><span>{prettyReason(conversation.shipment.ndr_reason)}</span></div>}
      <div className="customer-chat-messages" ref={chatRef} role="log" aria-label="Delivery messages">
        {loading ? <div className="loading-line"><span className="spinner" /> Opening your conversation</div> :
          conversation?.messages.map(message => <div key={message.id} className={'customer-message ' + (message.role === 'customer' ? 'from-customer' : 'from-support')}>
            <div>{message.text}</div><time dateTime={message.created_at}>{formatClock(message.created_at)}</time>
          </div>)}
        {!loading && conversation?.human_owned && <div className="human-note">A delivery specialist is replying. Automated messages are paused.</div>}
        {!loading && conversation?.status === 'closed' && <div className="human-note">{sandboxToken
          ? 'Conversation closed. Return to the console to try another case.'
          : 'This conversation is closed. Reply STOP at any time to opt out.'}</div>}
        {sandboxToken && conversation?.status === 'resolved' && <div className="human-note">Sample outcome recorded. Return to the console to see the timeline.</div>}
      </div>
      {error && <div className="customer-error" role="alert">{error}</div>}
      {sandboxToken && conversation && !['closed','resolved'].includes(conversation.status) &&
        <div className="sample-prompts" aria-label="Sample replies">
          {(conversation.human_owned ? ['Can you help me?', 'Thanks for checking'] :
            conversation.shipment.ndr_reason === 'ADDRESS_ISSUE' ? ['12 Sample Road, near City Park, Bengaluru, 560001'] :
            conversation.shipment.ndr_reason === 'COD_NOT_READY' ? ['Yes', 'No'] :
            [saturday ? 'Please deliver day after tomorrow evening' : 'Please deliver tomorrow evening', 'Switch to prepaid']).concat('STOP').map(text =>
              <button key={text} disabled={sending} onClick={() => setDraft(text)}>{text}</button>)}
        </div>}
      {(!sandboxToken || (conversation && !['closed', 'resolved'].includes(conversation.status))) && <form className="customer-composer" onSubmit={send}>
        <input value={draft} onChange={e => setDraft(e.target.value)} placeholder="Type a message…" maxLength={4000} aria-label="Message" />
        <button disabled={sending || !draft.trim()} aria-label="Send message">{sending ? '…' : '➤'}</button>
      </form>}
      <div className="customer-help">{sandboxToken ? 'Sample data only. Use fictional details.' : 'Please don’t share payment passwords or one-time codes here.'}</div>
    </main>
    <footer className="customer-footer">Powered by Dellivery · Send <strong>STOP</strong> to opt out</footer>
  </div>;
}

const voiceLabels: Record<string, string> = {
  scheduled: 'Scheduled', dispatching: 'Submitting', queued: 'Queued', initiated: 'Dialing',
  ringing: 'Ringing', 'in-progress': 'In progress', completed: 'Completed', busy: 'Busy',
  'no-answer': 'No answer', failed: 'Failed', canceled: 'Canceled', rejected: 'Rejected',
  expired: 'Expired', suppressed: 'Cooldown', number_changed: 'Number changed',
  tms_unavailable: 'Shipment check failed', script_unavailable: 'Script unavailable', unknown: 'Needs review',
};
const voiceNotes: Record<string, string> = {
  completed: 'Call ended. Check the chat for a delivery confirmation.',
  unknown: 'Check Twilio for the final outcome before any follow-up.',
  suppressed: 'A call was already attempted for this number within 24 hours.',
  number_changed: 'The shipment phone number changed. No call was placed.',
  expired: 'The scheduled time passed outside the allowed window.',
  script_unavailable: 'The hosted message could not be verified. No call was placed.',
  tms_unavailable: 'The shipment could not be verified. No call was placed.',
};
function voiceLabel(status: string) { return voiceLabels[status] || 'Needs review'; }
function voiceTone(status: string) {
  if (status === 'completed') return 'success';
  if (['failed', 'rejected', 'unknown', 'script_unavailable', 'tms_unavailable'].includes(status)) return 'danger';
  if (['busy', 'no-answer', 'expired', 'suppressed', 'number_changed'].includes(status)) return 'warning';
  return 'neutral';
}
function voiceEventText(event: TimelineEvent) {
  const {status, http_status, code, reason, language} = event.details;
  return [status && voiceLabel(String(status)), language && String(language).toUpperCase(), reason,
    http_status && 'HTTP ' + http_status, code && 'Twilio ' + code].filter(Boolean).join(' · ');
}
function voiceTime(value: string) {
  return new Date(value).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', dateStyle: 'medium', timeStyle: 'short' }) + ' IST';
}
function VoiceSummary({detail}: {detail: Detail}) {
  const calls = detail.timeline.filter(e => e.conversation_id === detail.conversation?.id && e.kind.startsWith('voice_call_'));
  if (!calls.length) return null;
  const last = calls[calls.length - 1];
  const status = String(last.details.status || (last.kind === 'voice_call_scheduled' ? 'scheduled' : 'dispatching'));
  const schedule = calls.find(e => e.kind === 'voice_call_scheduled');
  const attempt = calls.find(e => e.kind === 'voice_call_attempted');
  const language = schedule?.details.language;
  return <section className="detail-block voice-summary" aria-label="Voice reminder">
    <div className="block-label">VOICE REMINDER</div>
    <span className={'voice-label ' + voiceTone(status)} role="status">{voiceLabel(status)}</span>
    {typeof language === 'string' && <Info label="Language" value={languageName(language)} />}
    {typeof schedule?.details.due_at === 'string' && <Info label="Scheduled" value={voiceTime(schedule.details.due_at)} />}
    {attempt && <Info label="Attempted" value={voiceTime(attempt.created_at)} />}
    {last.kind === 'voice_call_finished' && <Info label="Outcome at" value={voiceTime(last.created_at)} />}
    {status === 'rejected' && <p>{voiceEventText(last)}</p>}
    {voiceNotes[status] && <p>{voiceNotes[status]}</p>}
  </section>;
}
function languageName(language?: string) {
  return ({en: 'English', hi: 'Hindi', ta: 'Tamil', hinglish: 'Hinglish'} as Record<string, string>)[language || ''] || '—';
}

function ShipmentSummary({ detail }: { detail: Detail }) {
  const s = detail.shipment;
  const c = detail.conversation;
  return <div className="summary-wrap">
    <div className="summary-title"><div><div className="eyebrow">SHIPMENT</div><h2>Delivery details</h2></div></div>
    <div className="summary-status"><span className="summary-truck">▰</span><div><strong>{prettyReason(s.reason)}</strong><small>Reported NDR reason</small></div></div>
    <VoiceSummary detail={detail} />
    <div className="detail-block">
      <div className="block-label">SHIPMENT INFORMATION</div>
      <Info label="AWB number" value={s.awb} copy />
      <Info label="TMS status" value={prettyReason(s.status)} />
      <Info label="Customer" value={s.customer_name || 'Not provided'} />
      <Info label="Phone" value={maskPhone(s.phone)} />
      <Info label="Pincode" value={s.pincode || 'Not provided'} />
    </div>
    <div className="detail-block">
      <div className="block-label">DELIVERY ADDRESS</div>
      <p className="address-text">{s.address || 'Address not available from TMS'}</p>
      {s.landmark && <p className="address-text">Near {s.landmark}</p>}
      {s.city && <p className="address-text">{s.city}</p>}
      {s.pincode && <span className="address-chip">⌖ {s.pincode}</span>}
    </div>
    <div className="detail-block">
      <div className="block-label">AI CONVERSATION</div>
      <Info label="Language" value={languageName(c?.language)} />
      <Info label="Current state" value={c?.state?.replace(/_/g, ' ') || 'Not started'} />
      <Info label="Resolution" value={c?.opted_out ? 'Customer opted out' : c?.status === 'resolved' ? c.resolution.replace(/_/g, ' ') : 'Pending'} />
    </div>
    <div className="privacy-note"><span>♢</span><p>Keep customer details private. Share this view only with authorized operations staff.</p></div>
  </div>;
}

function Info({ label, value, copy }: { label: string; value: string; copy?: boolean }) {
  return <div className="info-row"><span>{label}</span><strong>{value}</strong>{copy && <button onClick={() => void navigator.clipboard?.writeText(value)} aria-label="Copy AWB">▢</button>}</div>;
}

function prettyReason(reason: string) {
  if (!reason || reason === 'unknown') return 'Delivery attempt failed';
  return reason.toLowerCase().replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase());
}
function initials(name: string) { return name ? name.split(/\s+/).slice(0, 2).map(part => part[0]).join('').toUpperCase() : 'CU'; }
function maskPhone(phone: string) { return phone ? phone.replace(/\d(?=\d{4})/g, '•') : 'Not provided'; }
function formatClock(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
}
function formatDuration(seconds: number) {
  if (seconds < 60) return Math.round(seconds) + ' sec';
  const minutes = Math.round(seconds / 60);
  return minutes < 60 ? minutes + ' min' : Math.floor(minutes / 60) + 'h ' + (minutes % 60) + 'm';
}
function eventTone(kind: string) {
  if (kind.includes('confirmed') || kind.includes('resolved')) return 'green-dot';
  if (kind.includes('failed') || kind.includes('unknown')) return 'red-dot';
  if (kind.includes('human')) return 'amber-dot';
  return '';
}
function eventTitle(kind: string) {
  if (kind === 'voice_call_progress') return 'Call status updated';
  if (kind === 'voice_call_finished') return 'Voice call outcome';
  if (kind === 'voice_call_accepted') return 'Voice provider accepted call';
  return kind.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase());
}

const chatMatch = window.location.pathname.match(/^\/chat\/([^/]+)$/);
const demo = /^\/demo\/?$/.test(window.location.pathname);
createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    {chatMatch ? <CustomerChat conversationId={decodeURIComponent(chatMatch[1])} />
      : demo ? <ReviewerSandbox />
      : <App />}
  </React.StrictMode>,
);
