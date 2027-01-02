import {useEffect, useRef, useState} from 'react';
import {ApiError, messageFor, openSource, sourceTypes} from './api';
import type {Citation, Locator, SourceDocument} from './api';
import {workspaceText} from './workspaceText';

const locatorKeys = ['section_reference', 'anchor', 'page', 'start_line', 'heading'] as const;

export function sectionLabel(locator: Locator): string {
  if (locator.heading?.startsWith('fact_')) {
    const label = locator.heading.split(':')[1]?.trim().replaceAll('_', ' ');
    if (label) return label[0]!.toUpperCase() + label.slice(1);
  }
  if (locator.heading) return workspaceText(locator.heading);
  if (locator.section_reference) return locator.section_reference;
  if (locator.page) return `Page ${locator.page}`;
  if (locator.start_line) return `Line ${locator.start_line}`;
  return 'Source text';
}

function matchingSection(locator: Locator, candidate: Locator) {
  const fields = locatorKeys.filter((key) => locator[key] != null);
  return fields.length > 0 && fields.every((key) => candidate[key] === locator[key]);
}

function cleanSection(text: string, heading?: string) {
  const lines = text.split('\n');
  if (heading && lines[0]?.replace(/^#{1,6}\s+/, '') === heading) lines.shift();
  return lines.join('\n').trim().replace(/^>\s?/gm, '');
}

function publicUrl(url: string | null) {
  if (!url) return null;
  try {
    const parsed = new URL(url);
    return ['http:', 'https:'].includes(parsed.protocol) ? parsed.href : null;
  } catch {
    return null;
  }
}

interface Props {
  citation: Citation;
  asOf: string;
  onClose: () => void;
  onExpired: () => void;
}

export default function SourceViewer({citation, asOf, onClose, onExpired}: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const highlighted = useRef<HTMLElement>(null);
  const [source, setSource] = useState<SourceDocument>();
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    openSource(citation, asOf, controller.signal).then((data) => {
      if (!controller.signal.aborted) setSource(data);
    }).catch((failure: unknown) => {
      if (controller.signal.aborted) return;
      if (failure instanceof ApiError && failure.status === 401) onExpired();
      else setError(messageFor(failure));
    });
    return () => controller.abort();
  }, [citation, asOf, onExpired, revision]);

  useEffect(() => {
    if (source) highlighted.current?.scrollIntoView({block: 'start'});
  }, [source]);

  const selectedIndex = source?.sections.findIndex((section) => matchingSection(citation.locator, section));
  const original = publicUrl(citation.source_url);

  return (
    <dialog
      ref={dialog}
      className="source-dialog"
      aria-labelledby="source-title"
      onCancel={(event) => {event.preventDefault(); onClose();}}
      onClick={(event) => {if (event.target === event.currentTarget) onClose();}}
    >
      <div className="source-panel">
        <header className="source-top">
          <div className="source-topline">
            <span className="eyebrow">Citation</span>
            <button type="button" className="plain-button close-button" onClick={onClose} aria-label="Close source">×</button>
          </div>
          <h2 id="source-title">{citation.is_synthetic ? workspaceText(citation.title) : citation.title}</h2>
          <p className="source-description">
            {sourceTypes[citation.knowledge_type]}
            {citation.is_synthetic ? ' · Meridian document' : ' · External source'}
            {citation.edition_status === 'historical' ? ' · Historical edition' : ''}
          </p>
          <dl className="source-details">
            <div><dt>Cited section</dt><dd>{sectionLabel(citation.locator)}</dd></div>
            <div><dt>Version ID</dt><dd className="version-id">{citation.version_id}</dd></div>
          </dl>
          {original && <a className="source-link" href={original} target="_blank" rel="noreferrer">Open original publication ↗</a>}
        </header>
        <div className="source-body">
          {!source && !error && <p role="status">Opening the cited version…</p>}
          {error && <div className="notice" role="alert">
            <p>{error}</p>
            <button className="plain-button" type="button" onClick={() => {
              setError('');
              setRevision((value) => value + 1);
            }}>Retry</button>
          </div>}
          {source?.sections.map((section, index) => {
            const text = cleanSection(section.text, section.heading);
            const content = citation.is_synthetic ? workspaceText(text) : text;
            if (!content) return null;
            const selected = index === selectedIndex;
            return <section key={index} ref={selected ? highlighted : null}
                            className={selected ? 'document-section highlighted' : 'document-section'}>
              <h3>{sectionLabel(section)}{selected && <span className="section-note">Cited</span>}</h3>
              <div className="document-text">{content}</div>
            </section>;
          })}
        </div>
      </div>
    </dialog>
  );
}
