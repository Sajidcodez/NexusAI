import {useCallback, useEffect, useRef, useState} from 'react';
import type {FormEvent} from 'react';
import {createRoot} from 'react-dom/client';
import {ApiError, login, logout, messageFor, retrieve, session, sourceTypes} from './api';
import type {Citation, Employee, Mode, SearchResult, SourceType} from './api';
import SourceViewer, {sectionLabel} from './SourceViewer';
import {workspaceText} from './workspaceText';
import './styles.css';

const examples: Array<{label: string; question: string; source: SourceType}> = [
  {label: 'Clients', question: 'Who are all the clients?', source: 'internal_reference'},
  {label: 'Projects', question: 'What are all of our projects?', source: 'internal_reference'},
  {label: 'Paid leave', question: 'How many paid leave days do full-time employees get?', source: 'internal_policy'},
  {label: 'AI upload approvals', question: 'What approvals are required before uploading confidential data to external AI?', source: 'internal_policy'},
  {label: 'HIPAA safeguards', question: 'Where are HIPAA administrative safeguards?', source: 'regulation'},
];

function Brand() {
  return <div className="brand"><span className="brand-mark" aria-hidden="true"><i/><i/></span>NexusAI</div>;
}

function SignIn({onSignedIn, expired}: {onSignedIn: (employee: Employee) => void; expired: boolean}) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      onSignedIn(await login(username.trim(), password));
    } catch (failure) {
      setError(messageFor(failure));
      setPassword('');
    } finally {
      setBusy(false);
    }
  }

  return <main className="login-layout">
    <aside className="login-cover">
      <Brand/>
      <div className="cover-wording">
        <p className="eyebrow">Employee workspace</p>
        <h1>Meridian knowledge<br/>workspace</h1>
        <p>Find internal policies and external references, then open the source behind each result.</p>
      </div>
      <p className="cover-footer"><span className="status-dot"/> Local workspace</p>
    </aside>
    <section className="login-form-area" aria-labelledby="sign-in-title">
      <div className="login-form-inner">
        <h2 id="sign-in-title">Sign in</h2>
        <p>Use the account you created for NexusAI.</p>
        {expired && <p className="notice" role="status">Your session expired. Sign in again to continue.</p>}
        {error && <p className="notice error" role="alert">{error}</p>}
        <form onSubmit={submit} className="login-form">
          <label htmlFor="username">Username</label>
          <input id="username" name="username" autoComplete="username" required value={username}
                 onChange={(event) => setUsername(event.target.value)} placeholder="Your username" maxLength={64}/>
          <label htmlFor="password">Password</label>
          <input id="password" name="password" type="password" autoComplete="current-password" required
                 minLength={4} maxLength={256} value={password} onChange={(event) => setPassword(event.target.value)}/>
          <button className="primary-button" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}{!busy && <span aria-hidden="true">→</span>}</button>
        </form>
      </div>
    </section>
  </main>;
}

function Workspace({employee, onSignOut, onExpired}: {
  employee: Employee; onSignOut: () => void; onExpired: () => void;
}) {
  const [question, setQuestion] = useState('');
  const [sourceType, setSourceType] = useState<SourceType | ''>('');
  const [asOf, setAsOf] = useState('');
  const [mode, setMode] = useState<Mode>('search');
  const [busy, setBusy] = useState(false);
  const [signingOut, setSigningOut] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<{question: string; data: SearchResult; asOf: string}>();
  const [citation, setCitation] = useState<Citation>();
  const pending = useRef<AbortController | null>(null);
  const questionInput = useRef<HTMLTextAreaElement>(null);

  useEffect(() => () => pending.current?.abort(), []);

  async function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const original = question.trim();
    if (!original || busy || signingOut) return;
    const controller = new AbortController();
    pending.current?.abort();
    pending.current = controller;
    setBusy(true);
    setError('');
    setCitation(undefined);
    setResult(undefined);
    try {
      const data = await retrieve(mode, {
        question: original, source_type: sourceType || undefined, as_of: asOf || undefined, limit: 3,
      }, controller.signal);
      if (!controller.signal.aborted) setResult({question: original, data, asOf});
    } catch (failure) {
      if (controller.signal.aborted) return;
      if (failure instanceof ApiError && failure.status === 401) onExpired();
      else setError(messageFor(failure));
    } finally {
      if (pending.current === controller) {
        pending.current = null;
        if (!controller.signal.aborted) setBusy(false);
      }
    }
  }

  async function endSession() {
    pending.current?.abort();
    pending.current = null;
    setBusy(false);
    setCitation(undefined);
    setSigningOut(true);
    setError('');
    try {
      await logout();
      onSignOut();
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 401) onSignOut();
      else {
        setError(messageFor(failure));
        setSigningOut(false);
      }
    }
  }

  const found = result?.data.sources ?? [];
  return <div className="workspace">
    <aside className="rail">
      <Brand/>
      <nav aria-label="Workspace">
        <div className="rail-label">Workspace</div>
        <a className="nav-current" aria-current="page" href="#search"><span className="search-symbol" aria-hidden="true"/> Search</a>
      </nav>
      <div className="account">
        <div className="account-mark" aria-hidden="true">M</div>
        <div><strong>{employee.employee_id}</strong><div>Meridian employee</div></div>
        <button type="button" className="sign-out" disabled={signingOut} onClick={endSession}>
          {signingOut ? 'Signing out…' : 'Sign out'}
        </button>
      </div>
    </aside>
    <main className="main-content" id="search">
      <header className="page-head">
        <p className="eyebrow">Meridian Technologies</p>
        <h1>Search Meridian</h1>
        <p>Find company policies, project records, and official references you can access.</p>
      </header>
      <section aria-label="Ask a question" className="composer">
        <form onSubmit={search}>
          <label htmlFor="question">What would you like to find?</label>
          <textarea id="question" ref={questionInput} placeholder="Ask about a policy, record, or regulation…"
                    rows={2} maxLength={1500} required value={question}
                    onChange={(event) => setQuestion(event.target.value)}/>
          <div className="composer-controls">
            <label>Source type
              <select value={sourceType} onChange={(event) => setSourceType(event.target.value as SourceType | '')}>
                <option value="">All sources</option>
                {Object.entries(sourceTypes).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
            </label>
            <label>As of <span className="optional">(optional)</span>
              <input type="date" value={asOf} onChange={(event) => setAsOf(event.target.value)}/>
            </label>
            <label>Result type
              <select value={mode} onChange={(event) => setMode(event.target.value as Mode)}>
                <option value="search">Source excerpts</option>
                <option value="answers">Generated answer</option>
              </select>
            </label>
            <button className="primary-button run-search" disabled={busy || signingOut || !question.trim()}>
              {busy ? 'Searching…' : mode === 'answers' ? 'Generate answer' : 'Search'}
              {!busy && <span aria-hidden="true">→</span>}
            </button>
          </div>
        </form>
      </section>
      {!result && !busy && <div className="examples" aria-label="Example questions">
        <span>Try a question</span>
        {examples.map((example) => <button key={example.label} type="button" onClick={() => {
          setQuestion(example.question);
          setSourceType(example.source);
          questionInput.current?.focus();
        }}>{example.label} <span aria-hidden="true">↗</span></button>)}
      </div>}
      {error && <p className="notice error" role="alert">{error}</p>}
      {busy && <p role="status" className="search-status">Searching sources you can access…</p>}
      {result && <section className="results" aria-label="Search results" aria-live="polite">
        <div className="results-heading">
          <div><h2>{result.data.status === 'answered' ? 'Answer' : 'Search results'}</h2><p>{result.question}</p></div>
          {found.length > 0 && <span className="result-count">{found.length} {found.length === 1 ? 'source' : 'sources'}</span>}
        </div>
        {result.asOf && <p className="search-date">As of {result.asOf}</p>}
        {(result.data.status !== 'evidence_found' || result.data.direct_answer) &&
          <div className="answer-box">{workspaceText(result.data.answer)}</div>}
        {result.data.status === 'insufficient_evidence' && (sourceType || asOf) &&
          <button className="plain-button" type="button" onClick={() => {
            setSourceType('');
            setAsOf('');
            questionInput.current?.focus();
          }}>Clear search filters</button>}
        {!!result.data.unmatched_section_references?.length && <p className="notice">
          Sections unavailable: {result.data.unmatched_section_references.join(', ')}
        </p>}
        <div className="result-list">
          {found.map(({citation: source, excerpt, id}, index) => <article className="result-card"
                key={`${source.version_id}-${index}`}>
            <div className="result-top">
              <div className="result-title">
                <span className="result-no" aria-hidden="true">{id ?? index + 1}</span>
                <div><h3>{source.is_synthetic ? workspaceText(source.title) : source.title}</h3>
                  <p>{sourceTypes[source.knowledge_type]} · {sectionLabel(source.locator)}</p></div>
              </div>
              <button className="plain-button open-source" type="button" onClick={() => setCitation(source)}>Open source <span aria-hidden="true">↗</span></button>
            </div>
            {excerpt && !result.data.direct_answer && <blockquote>{source.is_synthetic
              ? workspaceText(excerpt.replace(/^>\s*/, '')) : excerpt.replace(/^>\s*/, '')}</blockquote>}
          </article>)}
        </div>
      </section>}
    </main>
    {citation && result && <SourceViewer citation={citation} asOf={result.asOf}
      onClose={() => setCitation(undefined)} onExpired={onExpired}/>}
  </div>;
}

function App() {
  const [employee, setEmployee] = useState<Employee | null>(null);
  const [sessionState, setSessionState] = useState<'checking' | 'done' | 'error'>('checking');
  const [sessionRevision, setSessionRevision] = useState(0);
  const [expired, setExpired] = useState(false);
  const onExpired = useCallback(() => {setExpired(true); setEmployee(null);}, []);
  const onSignOut = useCallback(() => {setExpired(false); setEmployee(null);}, []);

  useEffect(() => {
    const controller = new AbortController();
    session(controller.signal).then((identity) => {
      if (!controller.signal.aborted) {setEmployee(identity); setSessionState('done');}
    }).catch((error: unknown) => {
      if (controller.signal.aborted) return;
      setSessionState(error instanceof ApiError && error.status === 401 ? 'done' : 'error');
    });
    return () => controller.abort();
  }, [sessionRevision]);

  if (sessionState === 'checking') return <main className="connect-panel"><Brand/><p role="status">Checking your session…</p></main>;
  if (sessionState === 'error') return <main className="connect-panel"><Brand/>
    <p role="alert">Can’t reach NexusAI. Check that the local API is running.</p>
    <button className="primary-button" onClick={() => {setSessionState('checking'); setSessionRevision((n) => n + 1);}}>Try again</button>
  </main>;
  if (!employee) return <SignIn onSignedIn={setEmployee} expired={expired}/>;
  return <Workspace employee={employee} onSignOut={onSignOut} onExpired={onExpired}/>;
}

createRoot(document.getElementById('root')!).render(<App/>);
